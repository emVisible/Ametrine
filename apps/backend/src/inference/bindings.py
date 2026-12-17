"""角色 → 模型 的绑定。

这是本系统唯一真正新增的推理配置数据。设计约束（见
`docs/DESIGN-2026-09-30-inference-model-management.md` 与
`docs/plans/2026-12-14-remote-llm-blueprint.md`）：

* 只存**指向关系**。模型清单、运行状态、显存、launch 参数、向量维度全部由 provider
  的 API 现算（xinference 的 `/v1/models`、`/status` 等；远程按需调用），抄一份进库就是
  第二个事实源 —— `user.*_token_used` 那三个死列（有人读、没人写）就是这么来的。
* **同步路径只读内存**。`get_llm_model()` 这类 getter 是同步的、每条请求都要走，
  不能在那里等数据库；所以真值在 `refresh()` 时灌进 `_snapshot` / `_specs`，同步侧零 IO。
* 改绑定必须让句柄缓存失效。失效函数由 `src/client.py` 注册进来（`register_invalidator`），
  而不是让每个调用点自己记得清 —— 那会变成「谁记得谁负责」。

远程接入（2026-12）：角色除了 `model_uid`，还指向 `inference_provider` 的一行
（kind / base_url / extra / 加密凭据）。`BindingSpec` 是同步侧读到的完整描述；
`_snapshot` 仍保留 `role -> model_uid` 的旧形状，兼容既有调用方与自检。
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import (
    embedding_dimension,
    xinference_embedding_model_id,
    xinference_llm_model_id,
    xinference_rerank_model_id,
)


def _model():
    """ORM 类延迟导入（避免 `src.client → 本模块 → src.models → src.client` 导入环）。"""
    from src.models import InferenceRoleBinding  # noqa: PLC0415

    return InferenceRoleBinding


def _provider_model():
    from src.models import InferenceProvider  # noqa: PLC0415

    return InferenceProvider


def _setting_model():
    from src.models import InferenceSetting  # noqa: PLC0415

    return InferenceSetting


ROLES: tuple[str, ...] = ("llm", "embedding", "rerank", "build")
# build 没有 .env 兜底：未绑定时 Build 必须明确 503，不能悄悄回退到 llm。
_SEED_ROLES: tuple[str, ...] = ("llm", "embedding", "rerank")
MODES: tuple[str, ...] = ("local", "remote")

# 快照多久算旧。
#
# 为什么需要：快照是**进程内**的，而改绑定只会让**自己这个进程**失效。
# 多 worker 部署（uvicorn --workers N）下，A 进程写了新绑定，B 进程的快照还是旧的 ——
# 那就是「界面显示已换、部分请求仍走旧模型」，和 crossBase 那条同一类。
# 读侧带一个很短的 TTL，超过就去库里重新灌一次；同步 getter 依然零 IO。
STALE_AFTER_SECONDS = 30.0

# 表里还没数据时的兜底。刻意保留：老部署只改了 .env 也能跑起来，
# 但一旦管理台写过绑定，这里就再也不参与（见 _fallback_for 的调用条件）。
_SETTINGS_FALLBACK: Dict[str, str] = {
    "llm": xinference_llm_model_id,
    "embedding": xinference_embedding_model_id,
    "rerank": xinference_rerank_model_id,
}

XINFERENCE_PROVIDER_NAME = "本地 Xinference"


@dataclass(frozen=True)
class BindingSpec:
    """同步侧看到的「这个角色当前绑到哪」。不包含明文凭据（密文可以带，解密在使用点）。"""

    role: str
    model: str
    model_name: str = ""
    provider_id: Optional[int] = None
    provider_name: str = XINFERENCE_PROVIDER_NAME
    provider_kind: str = "xinference"
    provider_enabled: bool = True
    base_url: str = ""
    extra: dict = field(default_factory=dict)
    params: dict = field(default_factory=dict)
    cred_rev: int = 1
    credential_ciphertext: Optional[bytes] = None
    credential_nonce: Optional[bytes] = None

    def cache_key(self, role: str) -> str:
        return f"{role}:{self.provider_id}:{self.provider_kind}:{self.model}:{self.cred_rev}:{int(self.provider_enabled)}"


_lock = threading.Lock()
_snapshot: Dict[str, str] = {}          # role -> model_uid（旧的同步形状，兼容）
_names: Dict[str, str] = {}             # role -> model_name（只为显示）
_specs: Dict[str, BindingSpec] = {}     # role -> 完整描述
_sigs: Dict[str, str] = {}              # role -> 变更签名（provider/凭据/模型）
_seeded = False                          # 本轮进程里是否已经确认过表非空
_mode = "local"                          # 当前生效的推理模式：local（本地优先）/ remote
_loaded_at = 0.0                         # 上次灌快照的单调时刻，给 stale() 用
_invalidators: List[Callable[[], None]] = []


def register_invalidator(fn: Callable[[], None]) -> None:
    """让 `src/client.py` 把自己的缓存清理挂上来（避免模块级循环 import）。"""
    with _lock:
        if fn not in _invalidators:
            _invalidators.append(fn)


def _fire_invalidators() -> None:
    with _lock:
        fns = list(_invalidators)
    for fn in fns:
        fn()


def _fallback_spec(role: str) -> Optional[BindingSpec]:
    uid = _SETTINGS_FALLBACK.get(role)
    if not uid:
        return None
    return BindingSpec(
        role=role,
        model=uid,
        model_name=uid,
        provider_id=None,
        provider_name=XINFERENCE_PROVIDER_NAME,
        provider_kind="xinference",
        provider_enabled=True,
        base_url="",
        extra={},
        params={},
        cred_rev=1,
    )


def current_mode() -> str:
    with _lock:
        return _mode


def degraded_info(
    role: str, spec: "BindingSpec | None"
) -> tuple[bool, str]:
    """Build 若绑定到 OpenCode Go，必须显式标记 degraded（工具历史会被压平）。"""
    if role != "build" or spec is None:
        return False, ""
    from . import providers  # noqa: PLC0415

    if providers.is_opencode_go_target(spec.provider_kind, spec.base_url or ""):
        return (
            True,
            "OpenCode Go 对原生工具历史的兼容性不稳定：网关会先按原生工具调用"
            "请求，上游拒绝（HTTP 400）时自动把工具历史压平成文本重试，复杂任务"
            "可能丢失工具参数或步骤；建议改绑原生工具调用模型。",
        )
    return False, ""


def current(role: str) -> str:
    """同步读当前模式、当前角色绑定的 model id。

    本地模式没 refresh 过时回落到 .env 的值 —— 兼容路径，不是第二事实源。
    远端模式下没有 env 兜底：未绑定就是未绑定。build 也永远没有 env 兜底。
    """
    with _lock:
        uid = _snapshot.get(role)
        mode = _mode
    if uid:
        return uid
    if mode == "local" and role in _SETTINGS_FALLBACK:
        return _SETTINGS_FALLBACK[role]
    if role in ROLES:
        raise KeyError(f"角色 {role} 尚未绑定模型")
    raise KeyError(f"未知的推理角色：{role}")


def current_spec(role: str) -> Optional[BindingSpec]:
    """同步读当前模式、当前角色绑定的完整描述（provider + model + params）。"""
    with _lock:
        spec = _specs.get(role)
        mode = _mode
    if spec is not None:
        return spec
    if mode == "remote":
        return None
    return _fallback_spec(role)


def snapshot() -> Dict[str, Any]:
    """给界面/就绪面板看的完整视图，并说明每个值是从哪来的。"""
    with _lock:
        rows = dict(_snapshot)
        names = dict(_names)
        specs = dict(_specs)
        mode = _mode
    roles = []
    for role in ROLES:
        spec = specs.get(role)
        if spec is None and mode == "local":
            spec = _fallback_spec(role)
        uid = rows.get(role) or (spec.model if spec else "")
        has_env_fallback = role in _SETTINGS_FALLBACK
        degraded, degraded_reason = degraded_info(role, spec)
        roles.append(
            {
                "role": role,
                "model_uid": uid,
                # 显示名可能为空（表里只存了 uid）；界面自己按 uid 去运行清单里找名字。
                "model_name": names.get(role, ""),
                # from_settings 是**诚实标记**：老 .env 兜底时界面要能显示「来自 .env」，
                # 而不是让人以为已经在管理台配过了。远端模式/ build 角色没有 env 兜底。
                "from_settings": (role not in rows) and mode == "local" and has_env_fallback,
                "provider_id": spec.provider_id if spec else None,
                "provider_name": spec.provider_name if spec else (
                    XINFERENCE_PROVIDER_NAME if mode == "local" and has_env_fallback else ""
                ),
                "provider_kind": spec.provider_kind if spec else (
                    "xinference" if mode == "local" and has_env_fallback else ""
                ),
                "base_url": spec.base_url if spec else "",
                "params": dict(spec.params) if spec else {},
                "degraded": degraded,
                "degraded_reason": degraded_reason,
            }
        )
    return {"mode": mode, "roles": roles}


async def _ensure_xinference_provider(session: AsyncSession) -> int:
    Provider = _provider_model()
    row = (
        await session.execute(
            select(Provider).where(Provider.kind == "xinference").order_by(Provider.id).limit(1)
        )
    ).scalar_one_or_none()
    if row is not None:
        return int(row.id)
    row = Provider(name=XINFERENCE_PROVIDER_NAME, kind="xinference", base_url="", enabled=True)
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return int(row.id)


async def refresh(session: AsyncSession) -> Dict[str, str]:
    """把表读进内存快照。调用方负责在启动时和每次改绑定后调它。

    ⚠ `global` 一个都不能少：第一版这里只声明了 `_seeded, _loaded_at`，
    于是 `_snapshot = {...}` 写的是**局部变量**，模块级快照永远是空的，
    `current()` 静默回落到 .env —— 表现就是「管理台改了绑定、当次进程完全不生效」，
    而且因为回落看起来是好的，没有任何一条报错。是自检第 2 条把它抓出来的
    （`set_binding` 返回了 `{}`，而 DB 行确实已经改了）。
    """
    global _snapshot, _names, _specs, _sigs, _seeded, _loaded_at, _mode
    Binding = _model()
    Provider = _provider_model()
    mode = "local"
    try:
        setting = await session.get(_setting_model(), 1)
        if setting is not None and setting.mode in MODES:
            mode = setting.mode
    except Exception:  # noqa: BLE001 读不到设置就按本地优先
        mode = "local"
    rows = (
        await session.execute(
            select(Binding, Provider)
            .outerjoin(Provider, Binding.provider_id == Provider.id)
            .where(Binding.mode == mode)
        )
    ).all()
    snap: Dict[str, str] = {}
    names: Dict[str, str] = {}
    specs: Dict[str, BindingSpec] = {}
    sigs: Dict[str, str] = {}
    for binding, provider in rows:
        snap[binding.role] = binding.model_uid
        names[binding.role] = binding.model_name or ""
        if provider is None:
            spec = BindingSpec(
                role=binding.role,
                model=binding.model_uid,
                model_name=binding.model_name or "",
                provider_id=None,
                provider_kind="xinference",
                base_url="",
                params=dict(binding.params or {}),
            )
        else:
            spec = BindingSpec(
                role=binding.role,
                model=binding.model_uid,
                model_name=binding.model_name or "",
                provider_id=int(provider.id),
                provider_name=provider.name or "",
                provider_kind=provider.kind or "xinference",
                provider_enabled=bool(provider.enabled),
                base_url=provider.base_url or "",
                extra=dict(provider.extra or {}),
                params=dict(binding.params or {}),
                cred_rev=int(provider.credential_key_version or 1),
                credential_ciphertext=(
                    bytes(provider.credential_ciphertext)
                    if provider.credential_ciphertext is not None
                    else None
                ),
                credential_nonce=(
                    bytes(provider.credential_nonce)
                    if provider.credential_nonce is not None
                    else None
                ),
            )
        specs[binding.role] = spec
        sigs[binding.role] = (
            f"{spec.provider_id}:{spec.provider_kind}:{spec.model}:{spec.cred_rev}:"
            f"{int(spec.provider_enabled)}:{spec.base_url}:"
            + hashlib.sha256(
                json.dumps(
                    {"extra": spec.extra, "params": spec.params},
                    sort_keys=True,
                    ensure_ascii=False,
                    default=str,
                ).encode("utf-8")
            ).hexdigest()[:16]
        )
    with _lock:
        _snapshot = snap
        _names = names
        _specs = specs
        _sigs = sigs
        _mode = mode
        _seeded = bool(rows)
        _loaded_at = time.monotonic()
    return dict(_snapshot)


def stale() -> bool:
    """快照是否该重读了。从没读过（`_loaded_at == 0`）也算旧。"""
    with _lock:
        if not _loaded_at:
            return True
        return (time.monotonic() - _loaded_at) > STALE_AFTER_SECONDS


async def bootstrap(session: AsyncSession) -> Dict[str, Any]:
    """表为空时用 .env 的三个 id 播种，让管理台第一次打开就有东西可看。

    播种而不是「虚拟显示」：不写进去的话，第一次 `PUT /bindings/{role}` 之前
    表是空的，界面就得靠猜；而猜出来的行正是「看起来有、其实没有」那类缺陷的温床。
    """
    provider_id = await _ensure_xinference_provider(session)
    Setting = _setting_model()
    if await session.get(Setting, 1) is None:
        session.add(Setting(id=1, mode="local"))
        await session.commit()
    model = _model()
    existing_rows = (
        await session.execute(select(model).where(model.mode == "local"))
    ).scalars().all()
    existing = {r.role for r in existing_rows}
    if not existing >= set(_SEED_ROLES):
        for role in _SEED_ROLES:
            uid = _SETTINGS_FALLBACK.get(role) or ""
            if role in existing or not uid:
                continue
            session.add(
                model(
                    role=role,
                    mode="local",
                    model_uid=uid,
                    model_name=uid,
                    provider_id=provider_id,
                )
            )
        await session.commit()
    else:
        # 老库升级：还没有 provider 的本地绑定指到默认 xinference provider
        rows = [r for r in existing_rows if r.provider_id is None]
        if rows:
            for row in rows:
                row.provider_id = provider_id
            await session.commit()
    return await refresh(session)


async def set_binding(
    session: AsyncSession,
    role: str,
    model_uid: str,
    model_name: str = "",
    user_id: Optional[int] = None,
    provider_id: Optional[int] = None,
    params: Optional[Dict[str, Any]] = None,
    mode: Optional[str] = None,
) -> Dict[str, str]:
    """写一条绑定（默认写当前生效的模式），并**在这里**把缓存失效掉。

    失效放在写函数内部而不是路由里，是因为漏掉它的后果（界面显示新模型、
    实际还在用旧句柄）比多调一次的成本大得多。
    """
    if role not in ROLES:
        raise ValueError(f"未知的推理角色：{role}")
    if mode is None:
        mode = current_mode()
    if mode not in MODES:
        raise ValueError(f"未知的推理模式：{mode}")
    if provider_id is None:
        provider_id = await _ensure_xinference_provider(session)
    model = _model()
    row = await session.get(model, (role, mode))
    if row is None:
        session.add(
            model(
                role=role,
                mode=mode,
                model_uid=model_uid,
                model_name=model_name,
                updated_by=user_id,
                provider_id=provider_id,
                params=dict(params or {}),
            )
        )
    else:
        row.model_uid = model_uid
        row.model_name = model_name
        row.updated_by = user_id
        row.provider_id = provider_id
        row.params = dict(params or {})
    await session.commit()
    await refresh(session)
    _fire_invalidators()
    return dict(_snapshot)


async def set_mode(session: AsyncSession, mode: str, user_id: Optional[int] = None) -> Dict[str, Any]:
    """切换全局推理模式。两套绑定各自保留，切回来原样生效。"""
    if mode not in MODES:
        raise ValueError(f"未知的推理模式：{mode}")
    Setting = _setting_model()
    row = await session.get(Setting, 1)
    if row is None:
        row = Setting(id=1, mode=mode, updated_by=user_id)
        session.add(row)
    else:
        row.mode = mode
        row.updated_by = user_id
    await session.commit()
    await refresh(session)
    _fire_invalidators()
    return snapshot()


async def refresh_if_changed(session: AsyncSession) -> Dict[str, str]:
    """快照旧了就重读一次；**只有真的变了**才失效句柄缓存。返回变化项（空 = 没变）。

    为什么变化判定和失效放在一起：和 `set_binding` 同一个理由 —— 漏掉失效的后果
    （界面显示新模型、请求还在用旧句柄，而且 `get_splitter()` 的 lru_cache 里还藏着
    上一个 embedding 模型）比多调一次的成本大得多，所以不能让每个调用方自己记得。

    这个函数存在的另一个理由是兑现上面那段注释：`STALE_AFTER_SECONDS` 写好了，
    可此前只有两个管理端 GET 在问 `stale()`，同步读的 `current()` 从来不看它 ——
    多 worker 下第二个 worker 的快照实际上永远不过期。定期调用它的是
    `main.py` 的后台任务（同步 getter 仍然零 IO）。
    """
    if not stale():
        return {}
    with _lock:
        before = dict(_snapshot)
        before_sigs = dict(_sigs)
        before_mode = _mode
    await refresh(session)
    with _lock:
        after = dict(_snapshot)
        after_sigs = dict(_sigs)
        after_mode = _mode
    changed = {role: uid for role, uid in after.items() if before.get(role) != uid}
    changed.update({role: "(已解绑)" for role in before if role not in after})
    if before_mode != after_mode:
        changed["mode"] = after_mode
    for role, sig in after_sigs.items():
        if before_sigs.get(role) != sig and role not in changed:
            # provider / 凭据 / 启用状态变了但 model 没变：也要让句柄与缓存失效
            changed[role] = after.get(role, "")
    if changed:
        _fire_invalidators()
    return changed


def seeded() -> bool:
    with _lock:
        return _seeded


def notify_changed() -> None:
    """Provider/凭据变更后由管理面调用：让所有依赖句柄缓存的调用方失效。"""
    _fire_invalidators()


def _missing_remote_embedding(action: str) -> Exception:
    from .backends.base import ProviderUnavailable  # noqa: PLC0415

    return ProviderUnavailable(
        f"当前是远端推理模式，但角色「embedding」还没有绑定可用模型，无法{action}。"
        "到管理台「模型推理」→ 远端模式 选择 Provider 并绑定 embedding 模型。"
    )


def embedding_identity(spec: Optional[BindingSpec] = None) -> str:
    """当前 embedding 绑定的向量空间标识。

    本地 Xinference 沿用历史写法（直接是 model_uid，与库中已有文档的
    `embedding_model` 字段一致，避免把老数据判成「不匹配」）；
    远程 provider 写成 `<provider_kind>:<provider_id>:<model>`，与本地模型天然区分。
    远端模式未绑定 embedding 时**不回落到本地 .env**：那会让身份守卫拿错模型比对。
    """
    if spec is None:
        spec = current_spec("embedding")
        if spec is None:
            if current_mode() == "remote":
                raise _missing_remote_embedding("判断向量空间")
            return xinference_embedding_model_id
    if spec.provider_kind == "xinference":
        return spec.model
    return f"{spec.provider_kind}:{spec.provider_id}:{spec.model}"


def embedding_dimension_current(spec: Optional[BindingSpec] = None) -> int:
    """当前 embedding 绑定的向量维度。绑定参数 > provider extra > .env 兜底。

    远端模式要求绑定里已经记下探测到的真实维度；没有就明确失败，绝不拿本地
    EMBEDDING_DIMENSION 建一个维度不对的集合（之后写入会报 Milvus 维度不符）。
    """
    if spec is None:
        spec = current_spec("embedding")
        if spec is None:
            if current_mode() == "remote":
                raise _missing_remote_embedding("确定向量维度")
            return int(embedding_dimension)
    if spec is not None:
        for source in (spec.params or {}, spec.extra or {}):
            dim = source.get("dimensions")
            if isinstance(dim, int) and dim > 0:
                return dim
    if current_mode() == "remote":
        from .backends.base import ProviderUnavailable  # noqa: PLC0415

        raise ProviderUnavailable(
            f"远端 embedding「{spec.model if spec else ''}」还没有探测到向量维度，"
            "无法创建/校验集合。到管理台重新绑定该 embedding 模型以触发维度探测。"
        )
    return int(embedding_dimension)
