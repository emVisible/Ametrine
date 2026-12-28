"""推理管理面（全部只允许管理员）。

为什么整面收管理员：这里能加载/卸载模型、能改「系统用哪个模型答题」，
也能看到服务器地址、显存与凭据状态 —— 这些都不是普通用户该有也没有意义的能力。
闸门用现成的 `get_admin_user` 挂在 router 的 dependencies 上，
所以**新加路由不会漏判**（漏判是之前 `/user/permission/**` 那类洞的成因）。

同步的 httpx 调用一律 `to_thread`：路由是 async 的，直接在事件循环里等外部 HTTP
会把整个 worker 卡住（这台机器在分词器上就是这么把每个请求拖成 69 秒的）。
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional

import anyio
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.client import get_relation_db
from src.config import embedding_dimension
from src.middleware.logger import config_logger
from src.models import Document, InferenceProvider
from src.user.auth.service import get_admin_user

from . import auth, bindings, liveness, providers, service, usage
from .costs import InferenceCostService
from .dto import (
    MODEL_TYPES,
    AutostartBody,
    BindingBody,
    BuildCatalogIn,
    CostSettingsIn,
    InferenceModeBody,
    LaunchBody,
    PriceIn,
    ProviderBody,
    ProviderPatchBody,
)

route_inference = APIRouter(
    prefix="/inference",
    tags=["Inference"],
    dependencies=[Depends(get_admin_user)],
)


async def _call(fn, *args, **kwargs) -> Any:
    return await anyio.to_thread.run_sync(lambda: fn(*args, **kwargs))


# ── 读 ────────────────────────────────────────────────────────────────────


async def _reset_idle_build_runtimes(reason: str) -> int:
    """build 绑定或模型元数据变了：空闲 runtime 静默重启，下次提示用新 overlay。"""
    try:
        from src.build.dsh import get_supervisor  # noqa: PLC0415

        count = await get_supervisor().reset_idle_runtimes()
        if count:
            config_logger.info("build idle runtimes reset (%s): %s", reason, count)
        return count
    except Exception as exc:  # noqa: BLE001
        config_logger.warning("reset idle build runtimes failed (%s): %s", reason, exc)
        return 0


async def _fresh_bindings(db: AsyncSession) -> Dict[str, Any]:
    """快照过期就去库里重灌一次。

    这一句是给**多 worker** 准备的：改绑定的那个进程会立刻失效自己的缓存，
    但别的 worker 不知道。没有这层 TTL 的话，就是「界面显示已换、一部分请求还在用旧模型」
    —— 和昨晚那条 `crossBase` 漏依赖是同一类缺陷，只是换了个尺度。
    """
    if bindings.stale():
        await bindings.refresh(db)
    return bindings.snapshot()


@route_inference.get("/overview", summary="推理面板总览：运行中模型、显存、autostart、绑定与凭据")
async def overview(db: AsyncSession = Depends(get_relation_db)) -> Dict[str, Any]:
    snap = await _fresh_bindings(db)
    return await _call(service.overview, snap)


@route_inference.get("/bindings", summary="三个角色当前绑定的模型")
async def get_bindings(db: AsyncSession = Depends(get_relation_db)) -> Dict[str, Any]:
    return await _fresh_bindings(db)


@route_inference.post(
    "/liveness",
    summary="活性探测：按当前绑定真的打一次 llm / embedding / rerank",
    responses={200: {"description": "永远 200 —— 探测失败是**要报告的结果**，不是这次请求的失败"}},
)
async def run_liveness(db: AsyncSession = Depends(get_relation_db)) -> Dict[str, Any]:
    """这条路由存在的理由：**注册表可读 ≠ 模型可用**。

    本机事故记录：worker 进入 CUDA sticky 状态后 48/57 次请求全回空回答，
    而 `/v1/models`、`/inference/overview`、`/health` 三处都显示模型在跑。
    所有既有的就绪判断都只证明了「它登记着」，没有人证明「它出得来字」。

    刻意不并进 `/health`：那条是启动脚本和容器每隔几秒打一次的，
    而一次真生成要花几秒到几十秒、还会占共享算力 —— 就绪探针不该变成负载源。
    也刻意不用非 2xx 表达失败：三个角色里有一个不可用是「这个系统的当前状态」，
    把它写成 HTTP 错误会让调用方以为探测本身没跑起来。
    """
    await _fresh_bindings(db)
    specs = {role: bindings.current_spec(role) for role in bindings.ROLES}
    # 函数名不能叫 `liveness`：那会在这个模块的命名空间里盖掉 `from . import liveness`，
    # 于是下一行变成「function object has no attribute run」（实测就是这么炸的）。
    probes = await _call(liveness.run, specs)
    return {"probes": probes, "all_ok": bool(probes) and all(p["ok"] for p in probes)}


@route_inference.get("/catalog", summary="某个型号能用什么引擎、有哪些版本（含维度）")
async def catalog(
    model_type: str = Query(..., min_length=1),
    model_name: str = Query(..., min_length=1),
) -> Dict[str, Any]:
    engines, versions = await asyncio.gather(
        _call(service.engines_for, model_type, model_name),
        _call(service.versions_for, model_type, model_name),
    )
    return {"engines": engines, "versions": versions}


@route_inference.get("/registrations", summary="某个类型下服务器认识的型号名（目录的第一层）")
async def registrations(model_type: str = Query(..., min_length=1)) -> Dict[str, Any]:
    """先列名字，再按选中的名字去查引擎与版本。

    类型必须是服务器认识的那几个：拼错的话 xinference 那边是 404/500，
    而我们这里能直接说清该填什么，所以先挡住。
    """
    if model_type not in MODEL_TYPES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"model_type 只接受 {'/'.join(MODEL_TYPES)} 之一，收到 {model_type!r}",
        )
    rows = await _call(service.model_registrations, model_type)
    return {"model_type": model_type, "models": rows}


@route_inference.get(
    "/families",
    summary="模型家族清单（按**能力**分组：chat/tools/vision/…，不是按 model_type）",
)
async def families() -> Dict[str, List[str]]:
    """留着它是因为概览页会显示「这台服务器认识多少种对话模型」。

    ⚠ 别拿它当目录的第一层：实测它的键是 `chat`/`tools`/`vision` 这种能力名，
    而且**完全不含 embedding 与 rerank**（`bge-m3` 不在任何一项里）。
    「这个类型下有哪些型号」要用 `/registrations?model_type=`。
    """
    return await _call(service.model_families)


@route_inference.get("/models/{model_uid}/progress", summary="加载进度")
async def progress(model_uid: str) -> Dict[str, Any]:
    return await _call(service.model_progress, model_uid)


# ── 写 ────────────────────────────────────────────────────────────────────


@route_inference.post(
    "/models",
    status_code=status.HTTP_202_ACCEPTED,
    summary="加载模型（提交后台任务，立刻返回；进度用 /models/{uid}/progress 轮）",
)
async def launch(body: LaunchBody) -> Dict[str, Any]:
    payload = body.to_launch_payload()
    uid = payload["model_uid"]
    if body.autostart:
        # 先登记再加载：登记失败（参数不合服务器要求）时就该在这里报错，
        # 而不是「模型加载了但下次重启不会自己回来」这种要人自己发现的事。
        await _call(service.set_autostart, body.autostart_entry())
    service.start_launch(payload)
    return {"model_uid": uid, "accepted": True, "autostart": body.autostart}


@route_inference.delete("/models/{model_uid}", summary="卸载模型（释放显存）")
async def terminate(model_uid: str) -> Dict[str, Any]:
    bound = {r["model_uid"] for r in bindings.snapshot()["roles"]}
    if model_uid in bound:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"「{model_uid}」是当前某个角色的绑定模型，先把绑定换走再卸载。",
        )
    # 直接透传 service 的结果：里面带着「是按运行清单判定成功的」这类说明，
    # 在这里重新拼一遍就把那句真话丢了。
    return await _call(service.terminate, model_uid)


@route_inference.put("/models/{model_uid}/autostart", summary="登记/更新自启动")
async def set_autostart(model_uid: str, body: AutostartBody) -> Dict[str, Any]:
    """用 launch_history 里那次真实参数登记，不猜。

    没有历史记录就明确 409：自己拼一个 launch payload 去登记，
    等于让服务器下次启动时按**我们编的参数**加载模型（引擎、量化、长度都可能不对）。
    """
    history = await _call(_launch_history, model_uid)
    if not history:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"「{model_uid}」没有 launch 历史记录，无法登记自启动。"
                "请从管理页的「加载模型」走一次（那里带的是服务器目录里的真实参数）。"
            ),
        )
    entry: Dict[str, Any] = {"enabled": body.enabled, "launch": history}
    for key in ("priority", "max_retries", "retry_interval_seconds"):
        value = getattr(body, key)
        if value is not None:
            entry[key] = value
    await _call(service.set_autostart, entry)
    return {"model_uid": model_uid, "enabled": body.enabled}


def _launch_history(model_uid: str) -> Optional[Dict[str, Any]]:
    rows = service.get("/v1/launch_history") or []
    if isinstance(rows, dict):
        rows = rows.get("data") or rows.get("items") or []
    best = None
    for row in rows:
        if row.get("model_uid") == model_uid or row.get("model_name") == model_uid:
            best = row  # 取最后一条 = 最近一次用的参数
    return (best or {}).get("data") if best else None


@route_inference.delete("/models/{model_uid}/autostart", summary="取消自启动")
async def clear_autostart(model_uid: str) -> Dict[str, Any]:
    await _call(service.clear_autostart, model_uid)
    return {"model_uid": model_uid, "enabled": False}


@route_inference.get("/mode", summary="当前推理模式（local / remote）")
async def get_inference_mode(db: AsyncSession = Depends(get_relation_db)) -> Dict[str, Any]:
    return {"mode": bindings.current_mode(), "snapshot": await _fresh_bindings(db)}


@route_inference.put("/mode", summary="切换推理模式：local 本地优先 / remote 远端 Provider")
async def put_inference_mode(
    body: InferenceModeBody,
    db: AsyncSession = Depends(get_relation_db),
    current_user=Depends(get_admin_user),
) -> Dict[str, Any]:
    snap = await bindings.set_mode(db, body.mode, user_id=current_user.id)
    config_logger.info(
        "inference mode changed mode=%s by=%s", body.mode, current_user.id
    )
    await _reset_idle_build_runtimes(f"mode={body.mode}")
    return snap


@route_inference.put("/bindings/{role}", summary="把某个角色绑到指定模型上")
async def put_binding(
    role: str,
    body: BindingBody,
    db: AsyncSession = Depends(get_relation_db),
    current_user=Depends(get_admin_user),
) -> Dict[str, Any]:
    if role not in bindings.ROLES:
        raise HTTPException(status_code=422, detail=f"未知的推理角色：{role}")

    model = body.model or body.model_uid or ""
    params: Dict[str, Any] = dict(body.params or {})
    mode = bindings.current_mode()
    if body.provider_id is not None:
        provider = await providers.get_provider_row(db, body.provider_id)
        if provider is None:
            raise HTTPException(status_code=404, detail="Provider 不存在")
    elif mode == "local":
        provider = await _default_xinference_provider(db)
    else:
        raise HTTPException(
            status_code=422,
            detail="远端模式下请选择 Provider 和模型（不能只给 model_uid）。",
        )
    if mode == "local" and provider.kind != "xinference":
        raise HTTPException(
            status_code=422,
            detail="本地模式只能绑定本地 Xinference；要使用远端 Provider 请先切到远端模式。",
        )
    if mode == "remote" and provider.kind == "xinference":
        raise HTTPException(
            status_code=422,
            detail="远端模式只能绑定 OpenAI 兼容的远端 Provider；本地 Xinference 请在本地模式下使用。",
        )

    if role == "build" and providers.is_opencode_go_target(
        provider.kind, provider.base_url or ""
    ):
        if not body.acknowledge_degraded:
            raise HTTPException(
                status_code=422,
                detail=(
                    "OpenCode Go 会把工具调用历史压平成文本，Build 工具循环会降级，"
                    "不能静默作为主力模型。若确认要以 degraded 模式使用，"
                    "请传 acknowledge_degraded=true。"
                ),
            )

    if role == "embedding":
        candidate = bindings.BindingSpec(
            role="embedding",
            model=model,
            provider_id=int(provider.id),
            provider_kind=provider.kind,
            extra=dict(provider.extra or {}),
            params=params,
        )
        new_identity = bindings.embedding_identity(candidate)
        conflict = await _embedding_guard(db, new_identity)
        if conflict:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=conflict)
        # 远程嵌入：记下真实维度（集合 schema 建集合时要用），探测失败不阻止保存
        if provider.kind != "xinference" and not params.get("dimensions"):
            dims = await _probe_embedding_dimension(db, provider, model, params)
            if dims:
                params["dimensions"] = dims

    # 记下是谁改的：换模型会让所有回答的口径变掉，出问题时第一个要问的就是这个
    await bindings.set_binding(
        db,
        role,
        model,
        body.model_name or model,
        user_id=current_user.id,
        provider_id=int(provider.id),
        params=params,
    )
    config_logger.info(
        "inference binding changed mode=%s role=%s provider_id=%s provider_kind=%s model=%s by=%s",
        mode, role, provider.id, provider.kind, model, current_user.id,
    )
    if role == "build":
        await _reset_idle_build_runtimes(f"build binding={model}")
    # 换完立刻把新值回给界面：省一次往返，也让「界面显示的就是库里的」这件事可断言
    return bindings.snapshot()


@route_inference.get("/build-models", summary="Build 可用模型、默认模型与变体")
async def get_build_models(
    db: AsyncSession = Depends(get_relation_db),
) -> Dict[str, Any]:
    await _fresh_bindings(db)
    from src.build import build_models  # noqa: PLC0415

    return await build_models.list_build_models(db)


@route_inference.put("/build-models", summary="保存 Build 可用模型、默认模型与变体")
async def put_build_models(
    body: BuildCatalogIn,
    db: AsyncSession = Depends(get_relation_db),
    current_user=Depends(get_admin_user),
) -> Dict[str, Any]:
    from src.build import build_models  # noqa: PLC0415

    await _fresh_bindings(db)
    mode = bindings.current_mode()
    try:
        normalized = build_models.normalize_catalog_models(
            [item.model_dump() for item in body.models]
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    default_model = (body.default_model or "").strip()
    if default_model not in {item["model"] for item in normalized}:
        raise HTTPException(status_code=422, detail="默认模型必须在可用模型列表中")

    resolved_entries: List[Dict[str, Any]] = []
    default_provider = None
    for entry in normalized:
        pid = entry.get("provider_id")
        if pid is None:
            if mode == "local":
                provider = await _default_xinference_provider(db)
            else:
                raise HTTPException(
                    status_code=422,
                    detail=f"模型「{entry['model']}」需要指定 Provider",
                )
        else:
            provider = await providers.get_provider_row(db, int(pid))
            if provider is None:
                raise HTTPException(status_code=404, detail=f"Provider {pid} 不存在")
        if not bool(getattr(provider, "enabled", True)):
            raise HTTPException(
                status_code=422,
                detail=f"Provider「{provider.name}」已停用，不能加入 Build 可用模型",
            )
        if mode == "local" and provider.kind != "xinference":
            raise HTTPException(
                status_code=422,
                detail="本地模式只能选择本地 Xinference 模型；要使用远端 Provider 请先切到远端模式。",
            )
        if mode == "remote" and provider.kind == "xinference":
            raise HTTPException(
                status_code=422,
                detail="远端模式只能选择远端 Provider 模型；本地 Xinference 请在本地模式下使用。",
            )
        stored = {**entry, "provider_id": int(provider.id)}
        resolved_entries.append(stored)
        if entry["model"] == default_model:
            default_provider = provider
    if default_provider is None:
        raise HTTPException(status_code=422, detail="默认模型不在可用模型列表中")

    old_spec = bindings.current_spec("build")
    was_degraded = bool(
        old_spec is not None
        and providers.is_opencode_go_target(old_spec.provider_kind, old_spec.base_url or "")
    )
    if (
        providers.is_opencode_go_target(
            default_provider.kind, default_provider.base_url or ""
        )
        and not was_degraded
        and not body.acknowledge_degraded
    ):
        raise HTTPException(
            status_code=422,
            detail=(
                "OpenCode Go 会把工具调用历史压平成文本，Build 工具循环会降级，"
                "不能静默作为默认模型。若确认使用，请传 acknowledge_degraded=true。"
            ),
        )

    old_params = dict(old_spec.params or {}) if old_spec is not None else {}
    same_default = (
        old_spec is not None
        and old_spec.model == default_model
        and old_spec.provider_id == int(default_provider.id)
    )
    preserved = (
        {
            key: value
            for key, value in old_params.items()
            if key not in build_models._CATALOG_KEYS
        }
        if same_default
        else {}
    )
    default_entry = next(
        item for item in resolved_entries if item["model"] == default_model
    )
    params = {**preserved, "models": resolved_entries}
    await bindings.set_binding(
        db,
        "build",
        default_entry["model"],
        default_entry.get("name") or default_entry["model"],
        user_id=current_user.id,
        provider_id=int(default_provider.id),
        params=params,
    )
    config_logger.info(
        "build model catalog updated default=%s count=%s by=%s",
        default_model,
        len(resolved_entries),
        current_user.id,
    )
    await _reset_idle_build_runtimes(f"build catalog={default_model}")
    return await build_models.list_build_models(db)


async def _default_xinference_provider(db: AsyncSession):
    row = (
        await db.execute(
            select(InferenceProvider)
            .where(InferenceProvider.kind == "xinference")
            .order_by(InferenceProvider.id)
            .limit(1)
        )
    ).scalar_one_or_none()
    if row is None:
        await bindings.bootstrap(db)
        row = (
            await db.execute(
                select(InferenceProvider)
                .where(InferenceProvider.kind == "xinference")
                .order_by(InferenceProvider.id)
                .limit(1)
            )
        ).scalar_one()
    return row


async def _embedding_guard(db: AsyncSession, new_identity: str) -> Optional[str]:
    """换 embedding 模型 = 已索引集合全部作废。不同模型的向量空间不可比（即使维度相同）。

    这里只看「库里已有哪些向量空间标识」：为空（还没入库任何文档）放行；
    全部就是新标识（比如就是当前绑定）放行；否则拒绝并列出冲突，让人先重建索引或换回原模型。
    """
    rows = (
        await db.execute(
            select(Document.meta["embedding_model"].as_string().label("model")).distinct()
        )
    ).scalars().all()
    existing = sorted({str(m) for m in rows if m})
    if not existing:
        return None
    if existing == [new_identity]:
        return None
    return (
        "知识库里已有用 " + "、".join(existing) + " 生成的向量，而这次要换的绑定会写成 "
        f"{new_identity}。不同 embedding 模型的向量空间不可比（维度相同也一样），"
        "换过去之后旧向量全部失效。先重建索引（或把相关文档重新入库），再回来换绑定。"
    )


async def _probe_embedding_dimension(
    db: AsyncSession, provider, model: str, params: Dict[str, Any]
) -> Optional[int]:
    """向远程 provider 真发一次最小嵌入，量出真实维度。失败返回 None（不阻止保存）。"""
    from .backends.openai_compat import OpenAICompatBackend

    spec = bindings.BindingSpec(
        role="embedding",
        model=model,
        provider_id=int(provider.id),
        provider_kind=provider.kind,
        provider_enabled=True,
        base_url=provider.base_url or "",
        extra=dict(provider.extra or {}),
        params=dict(params or {}),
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

    def _probe() -> Optional[int]:
        try:
            with usage.suppress():
                vec = OpenAICompatBackend(spec).embed_query("维度探测")
            return len(vec) if vec else None
        except Exception:  # noqa: BLE001 探测失败不阻止保存，真正入库时还会校验
            return None

    return await _call(_probe)


# ── Provider 管理 ─────────────────────────────────────────────────────────


@route_inference.get("/providers", summary="Provider 列表（不含密钥明文）")
async def list_providers(db: AsyncSession = Depends(get_relation_db)) -> Dict[str, Any]:
    snap = await _fresh_bindings(db)
    return {"providers": await providers.list_providers(db, snap)}


@route_inference.post("/providers", summary="新增 Provider")
async def create_provider(
    body: ProviderBody,
    db: AsyncSession = Depends(get_relation_db),
    current_user=Depends(get_admin_user),
) -> Dict[str, Any]:
    try:
        data = await providers.create_provider(
            db,
            name=body.name,
            kind=body.kind,
            base_url=body.base_url,
            api_key=body.api_key,
            extra=body.extra,
            enabled=body.enabled,
            user_id=current_user.id,
        )
    except providers.ProviderError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc))
    config_logger.info(
        "inference provider created id=%s name=%s kind=%s has_key=%s",
        data.get("id"), data.get("name"), data.get("kind"), data.get("has_key"),
    )
    await bindings.refresh(db)
    bindings.notify_changed()
    return data


@route_inference.patch("/providers/{provider_id}", summary="修改 Provider（api_key 非空即轮换）")
async def patch_provider(
    provider_id: int,
    body: ProviderPatchBody,
    db: AsyncSession = Depends(get_relation_db),
) -> Dict[str, Any]:
    try:
        data = await providers.update_provider(
            db,
            provider_id,
            name=body.name,
            base_url=body.base_url,
            api_key=body.api_key,
            extra=body.extra,
            enabled=body.enabled,
        )
    except providers.ProviderError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc))
    config_logger.info(
        "inference provider updated id=%s name=%s enabled=%s cred_rev=%s key_rotated=%s",
        data.get("id"), data.get("name"), data.get("enabled"),
        data.get("credential_key_version"), bool(body.api_key and body.api_key.strip()),
    )
    await bindings.refresh(db)
    bindings.notify_changed()
    return data


@route_inference.delete("/providers/{provider_id}", summary="删除 Provider（被绑定时 409）")
async def delete_provider(
    provider_id: int,
    db: AsyncSession = Depends(get_relation_db),
) -> Dict[str, Any]:
    try:
        await providers.delete_provider(db, provider_id)
    except providers.ProviderError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc))
    config_logger.info("inference provider deleted id=%s", provider_id)
    await bindings.refresh(db)
    bindings.notify_changed()
    return {"id": provider_id, "deleted": True}


@route_inference.post("/providers/{provider_id}/test", summary="测试连接（只读，不产生推理费用）")
async def test_provider(
    provider_id: int,
    db: AsyncSession = Depends(get_relation_db),
) -> Dict[str, Any]:
    row = await providers.get_provider_row(db, provider_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Provider 不存在")
    return await _call(providers.test_connection, row)


@route_inference.get("/providers/{provider_id}/models", summary="发现 Provider 提供的模型")
async def provider_models(
    provider_id: int,
    db: AsyncSession = Depends(get_relation_db),
) -> Dict[str, Any]:
    row = await providers.get_provider_row(db, provider_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Provider 不存在")
    return await _call(providers.discover_models, row)


@route_inference.post(
    "/providers/{provider_id}/sync-models",
    summary="测试连接并拉取模型清单、保存到 Provider（失败不报错，按结果返回）",
)
async def sync_provider_models(
    provider_id: int,
    db: AsyncSession = Depends(get_relation_db),
) -> Dict[str, Any]:
    row = await providers.get_provider_row(db, provider_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Provider 不存在")
    result = await _call(providers.test_connection, row)
    if result.get("ok") and row.kind != "xinference":
        models = list(result.get("models") or [])
        merged = dict(row.extra or {})
        merged["models"] = models
        discovered_info = result.get("model_info")
        if isinstance(discovered_info, dict) and discovered_info:
            existing_info = dict(merged.get("model_info") or {})
            # 同步是模型目录的新事实源：移除上游已下线的模型元数据，避免继续
            # 给旧模型保留误导性的上下文/能力信息。
            existing_info = {
                key: value for key, value in existing_info.items() if key in models
            }
            for model_id, meta in discovered_info.items():
                if isinstance(meta, dict):
                    key = str(model_id)
                    existing_info[key] = {**existing_info.get(key, {}), **meta}
            merged["model_info"] = existing_info
        defaults = dict(merged.get("defaults") or {})
        defaults = {k: v for k, v in defaults.items() if v in models}
        merged["defaults"] = defaults
        row.extra = merged
        await db.commit()
        await db.refresh(row)
        await bindings.refresh(db)
        bindings.notify_changed()
        config_logger.info(
            "inference provider models synced id=%s count=%s", provider_id, len(models)
        )
        build_spec = bindings.current_spec("build")
        if build_spec is not None and build_spec.provider_id == int(row.id):
            await _reset_idle_build_runtimes("build provider models synced")
    return {"provider": providers.provider_to_dict(row), "result": result}


@route_inference.get(
    "/providers/{provider_id}/opencode-go/usage",
    summary="OpenCode Go 订阅额度（rolling/weekly/monthly）",
)
async def opencode_go_usage(
    provider_id: int,
    db: AsyncSession = Depends(get_relation_db),
) -> Dict[str, Any]:
    row = await providers.get_provider_row(db, provider_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Provider 不存在")
    if row.kind != providers.OPENCODE_GO:
        raise HTTPException(
            status_code=422, detail="只有 OpenCode Go 类型的 Provider 支持查询 Go 订阅额度"
        )
    return await _call(providers.opencode_go_usage, row)


@route_inference.get("/usage/summary", summary="近 N 天推理用量汇总（附估算成本，不含正文）")
async def usage_summary(
    days: int = Query(default=7, ge=1, le=90),
    mode: Optional[str] = Query(default=None),
    db: AsyncSession = Depends(get_relation_db),
) -> Dict[str, Any]:
    if mode is not None and mode not in ("local", "remote"):
        raise HTTPException(status_code=422, detail="mode 只接受 local 或 remote")
    summary = await usage.summary(db, days=days, mode=mode)
    return await InferenceCostService(db).enrich_usage_summary(summary)


@route_inference.get("/costs", summary="推理成本设置、月度预算状态与模型单价表")
async def get_costs(db: AsyncSession = Depends(get_relation_db)) -> Dict[str, Any]:
    return await InferenceCostService(db).config()


@route_inference.put("/costs/settings", summary="保存币种与月度预算（留空预算表示关闭护栏）")
async def put_cost_settings(
    body: CostSettingsIn,
    db: AsyncSession = Depends(get_relation_db),
    current_user=Depends(get_admin_user),
) -> Dict[str, Any]:
    return await InferenceCostService(db).update_settings(
        current_user, currency=body.currency, monthly_budget=body.monthly_budget
    )


@route_inference.put("/costs/prices", summary="新增/更新远端模型单价（每百万 token）")
async def put_cost_price(
    body: PriceIn,
    db: AsyncSession = Depends(get_relation_db),
    current_user=Depends(get_admin_user),
) -> Dict[str, Any]:
    return await InferenceCostService(db).upsert_price(
        current_user,
        provider_id=body.provider_id,
        model=body.model,
        input_price=body.input_price,
        output_price=body.output_price,
        cache_read_price=body.cache_read_price,
    )


@route_inference.delete("/costs/prices/{price_id}", summary="删除模型单价")
async def delete_cost_price(
    price_id: int,
    db: AsyncSession = Depends(get_relation_db),
    current_user=Depends(get_admin_user),
) -> Dict[str, Any]:
    return await InferenceCostService(db).delete_price(current_user, price_id)


@route_inference.post(
    "/auth/refresh",
    summary="重签 xinference 凭据（服务器重置口令之后用）。改 .env 里的地址/账号/口令要重启后端",
)
async def relogin() -> Dict[str, Any]:
    # 「改完 .env 就用」这句以前写在 summary 里，而它做不到：`auth.py` 在 import 时
    # 就把 xinference_addr / 用户 / 口令绑成了模块级常量，重签用的还是旧值。
    # 现在把这句话改成它实际做的事 —— 界面承诺做不到的事，比不承诺更坏。
    auth.reset()
    await _call(auth.bearer, True)
    return auth.state()
