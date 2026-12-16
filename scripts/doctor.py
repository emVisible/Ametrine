#!/usr/bin/env python
"""部署前/部署后的**只读**体检：一条命令回答「这套东西在这台机器上装得起来吗」。

为什么需要它：这一轮实测里最贵的教训不是某个 bug，而是**能力缺口只在用户上传的那一刻才暴露**。
`.pdf`/`.doc`/`.epub` 在这台机器上是 501；`uv.lock` 里没有 `unstructured` 的 extras（于是
一次全新 `uv sync` 会把已经能用的解析能力再削掉一半）；启动链脚本有六个还没进版本库
（新克隆的机器 `dev.sh` 直接跑不动）—— 这些全都能在启动之前一次查清，而不是等用户撞到。

它什么都不改：不装包、不写库、不建集合。所有破坏性动作只**报告**。

用法：
    apps/backend/.venv/bin/python scripts/doctor.py            # 常规体检（快）
    apps/backend/.venv/bin/python scripts/doctor.py --live      # 再加推理活性探测（慢 5-60s）
    apps/backend/.venv/bin/python scripts/doctor.py --json -v  # 机器可读、含 OK 行

退出码：0 = 没有 FAIL（WARN 不影响结论）；1 = 至少一条 FAIL。
"""

from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "apps" / "backend"
sys.path.insert(0, str(BACKEND))

# 本机 127.0.0.1 上的服务绝不能走代理：这台机器一旦有 HTTP_PROXY，
# httpx/requests 会连 localhost 一起交给代理，代理替它回一个 502 的 HTML，
# 于是「服务明明是好的」被读成「服务挂了」。这一轮已经栽过一次。
os.environ["NO_PROXY"] = os.environ.get("NO_PROXY", "") + ",localhost,127.0.0.1"


class Row:
    def __init__(self, area: str, label: str, level: str, detail: str = "", fix: str = ""):
        self.area, self.label, self.level = area, label, level
        self.detail, self.fix = detail, fix or ""

    def as_dict(self) -> dict:
        return {"area": self.area, "label": self.label, "level": self.level,
                "detail": self.detail, "fix": self.fix}


ROWS: list[Row] = []


def add(area: str, label: str, ok: bool | None, detail: str = "", fix: str = "") -> None:
    """ok=True 通过 / False 拦路（FAIL）/ None 提醒（WARN）。"""
    level = "OK" if ok is True else ("FAIL" if ok is False else "WARN")
    ROWS.append(Row(area, label, level, str(detail), fix))


def guard(area: str, label: str, fn) -> None:
    """任何一条检查炸了都变成一行 FAIL，而不是把整份报告带倒。"""
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        add(area, label, False, f"{type(exc).__name__}: {str(exc).splitlines()[0][:160]}")


def alembic_head() -> str:
    """从迁移脚本读当前 head，不再在 doctor / init_db 里硬编码某次快照。"""
    from src.migration import alembic_head as current_head

    return current_head(BACKEND)


# ══════════════════════════════════════════════════════════════
# 1. 配置
# ══════════════════════════════════════════════════════════════
def check_config(settings) -> None:
    area = "配置"
    add(area, "Settings 已加载（含 SECRET_KEY 强度闸门）", True,
        f"{len(type(settings).model_fields)} 个字段")
    add(area, "DOC_ADDR 绝对且可写",
        os.path.isabs(settings.doc_addr) and os.access(settings.doc_addr, os.W_OK | os.X_OK),
        settings.doc_addr, "改成这个进程可写的绝对路径")
    add(area, "CORS_ORIGINS 非空", bool(settings.cors_origins), settings.cors_origins,
        "把前端实际来源加进 CORS_ORIGINS（默认只有 vite 的 8000）")
    ok_dsn = "://" in settings.postgre_addr and "asyncpg" in settings.postgre_addr
    add(area, "POSTGRE_ADDR 是 asyncpg DSN", ok_dsn,
        settings.postgre_addr.split("@")[-1] if ok_dsn else settings.postgre_addr,
        "形如 postgresql+asyncpg://user:pw@host:5432/dbname")
    add(area, "Redis 走配置而不是写死", True,
        f"{settings.redis_host}:{settings.redis_port} db={settings.redis_db} "
        f"password={'已设' if settings.redis_password else '未设'}")
    if not settings.redis_password:
        add(area, "Redis 没有口令", None, f"{settings.redis_host}:{settings.redis_port}",
            "compose 起的 Redis 默认无密码且监听 0.0.0.0：非本机部署要加 requirepass 并填 REDIS_PASSWORD")
    tok = settings.tokenizer_addr
    # 「像不像路径」不能只看有没有斜杠：`Qwen/Qwen2.5-3B-Instruct` 也是 hub id（本机就是这一个）。
    # 真正的判据是它以 / ~ / ./ 开头，或者本来就是存在的目录。
    looks_like_path = tok.startswith(("/", "./", "../", "~/")) or Path(tok).is_dir()
    if looks_like_path:
        p = Path(tok).expanduser()
        add(area, "TOKENIZER_ADDR 指向的目录存在", p.is_dir(), str(p),
            "填了绝对路径但目录不存在时，HuggingFace 只抛一句不提这个键的 HFValidationError")
    else:
        add(area, "TOKENIZER_ADDR 是 hub id（首次要联网）", None, tok,
            "离线机器：提前把 tokenizer 目录放到本地，并把 TOKENIZER_ADDR 改成那个绝对路径")
    add(area, "SEMANTIC_SPLITTER", None, str(settings.semantic_splitter),
        "开着时每个句子都要过一次 embedding：整本书记得住的文档会变成 501/超时以外的第三种失败"
        "（实测一本 .epub 在这条路上 >900s 未入库）。批量入库的书建议先关")


# ══════════════════════════════════════════════════════════════
# 2. 解析能力（逐扩展名）
# ══════════════════════════════════════════════════════════════
# import 名 → 发布名（声明与 lock 检查要用发布名）
DIST = {
    "bs4": "beautifulsoup4",
    "docx": "python-docx",
    "msoffcrypto": "msoffcrypto-tool",
    "odf": "odfpy",
    "pptx": "python-pptx",
    "pypandoc": "pypandoc",
    "unstructured_inference": "unstructured-inference",
}
# 每一项都对应这一轮**实测到**的失败点，不是猜的：
# .doc/.ppt 要 LibreOffice；.epub/.odt 要 pandoc；.pdf 要 unstructured-inference>=1.6.10
# （锁在 1.1.1 时缺 inference.pdf_image 模块，实测 501）。
PARSERS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    ".txt": ((), ()),
    ".md": ((), ()),
    ".markdown": ((), ()),
    ".csv": (("unstructured.partition.csv",), ()),
    ".html": (("unstructured.partition.html", "bs4", "lxml"), ()),
    ".eml": (("unstructured.partition.email",), ()),
    ".docx": (("unstructured.partition.docx", "docx"), ()),
    ".pptx": (("unstructured.partition.pptx", "pptx"), ()),
    ".xlsx": (("unstructured.partition.xlsx", "openpyxl", "msoffcrypto"), ()),
    ".odt": (("unstructured.partition.odt", "odf", "pypandoc"), ("pandoc",)),
    ".epub": (("unstructured.partition.epub", "ebooklib", "pypandoc"), ("pandoc",)),
    ".pdf": (("unstructured.partition.pdf", "unstructured_inference.inference.pdf_image",
              "layoutparser", "onnxruntime"), ()),
    ".doc": (("unstructured.partition.doc",), ("soffice",)),
    ".ppt": (("unstructured.partition.ppt",), ("soffice",)),
}


def can_import(mod: str) -> bool:
    try:
        importlib.import_module(mod)
        return True
    except Exception:  # noqa: BLE001 —— ImportError/OSError/子模块导入期任意异常都算不可用
        return False


def _lock_unstructured_extras(lock: str) -> set[str]:
    """逐行取 lock 里 unstructured 那条依赖声明上的 extras。

    不用跨行正则：`.*?extras = [` 在 re.S 下能一路匹到几百行之后别人的 extras，
    于是把「lock 里根本没有」读成「lock 里有」—— 这种假绿比没查更糟。
    """
    found: set[str] = set()
    for line in lock.splitlines():
        if 'name = "unstructured"' in line:
            m = re.search(r'extras = \[([^\]]*)\]', line)
            if m:
                found |= set(re.findall(r'"([a-z]+)"', m.group(1)))
    return found


def display_for(mod: str) -> str:
    """import 名 → 部署者该敲进 requirements 的发布名。

    `unstructured.partition.pdf` 的失败其实意味着 `unstructured[pdf]` 这条链不完整
    （它会把 unstructured-inference/layoutparser/onnxruntime 一起带进来），
    报成「缺 unstructured」是把人往错的方向推。
    """
    if mod.startswith("unstructured.partition."):
        return f"unstructured[{mod.rsplit('.', 1)[-1]}]"
    if mod.startswith("unstructured_inference"):
        return "unstructured-inference>=1.6.10"
    return DIST.get(mod.split(".")[0], mod.split(".")[0])


def check_parsers() -> None:
    area = "解析能力"
    from src.vector.documents.loader import LOADER_MAPPING

    pp = (BACKEND / "pyproject.toml").read_text(encoding="utf8")
    lock_path = BACKEND / "uv.lock"
    lock = lock_path.read_text(encoding="utf8") if lock_path.is_file() else ""

    declared_extras: set[str] = set()
    for spec in re.findall(r'unstructured\[([^\]]*)\]', pp):
        declared_extras |= set(re.findall(r"[a-z]+", spec))
    add(area, "pyproject 声明了 unstructured extras", bool(declared_extras),
        ",".join(sorted(declared_extras)) or "（没声明）",
        "unstructured 裸包只带纯文本，各格式的实现全在 extras 里")

    locked = _lock_unstructured_extras(lock)
    if not lock:
        add(area, "uv.lock 存在", False, "没有 uv.lock", "锁定版本：uv lock")
    elif declared_extras and not locked:
        add(area, "uv.lock 记录了同一组 extras", False,
            "lock 里的 unstructured 不带任何 extras ⇒ 一次全新 `uv sync` 就装不出解析依赖",
            "补 lock（uv lock，要联网）；或在部署机上显式装下面逐条点名的包")
    else:
        add(area, "uv.lock 记录了同一组 extras", not declared_extras or declared_extras <= locked,
            ",".join(sorted(locked)) or "（lock 里没有 extras）")

    for ext in sorted(LOADER_MAPPING):
        mods, exes = PARSERS.get(ext, ((), ()))
        missing = [display_for(m) for m in mods if not can_import(m)]
        lack_exe = [e for e in exes if not shutil.which(e)]
        if not missing and not lack_exe:
            add(area, f"{ext} 可解析", True)
            continue
        # 可执行文件不是 Python 依赖，不该混进「pyproject 有没有声明」的判断里
        not_declared = [m for m in missing if f'"{m.split("[")[0]}' not in pp]
        fix = "这种文件上传会得到 501。装：" + " ".join(missing + [f"{e}（apt/brew 级依赖）" for e in lack_exe])
        if not_declared:
            fix += f"（其中 {', '.join(not_declared)} 在 pyproject 里没直接声明；若是某个 extra 的传递依赖则属正常）"
        if "soffice" in lack_exe:
            fix += "｜旧版 Office 的另一条路：先用 LibreOffice 转成 .docx/.pptx 再传"
        elif "pandoc" in lack_exe:
            fix += "｜pandoc 装不上时的另一条路：把 .odt/.epub 先导出成 .md/.txt 再传"
        add(area, f"{ext} 可解析", False,
            "缺 " + "、".join(missing + [f"{e}（可执行文件）" for e in lack_exe]), fix)

    if can_import("spacy"):
        try:
            from spacy.util import is_package  # type: ignore

            have = bool(is_package("en_core_web_sm"))
            add(area, "spaCy en_core_web_sm 已就位", True if have else None,
                "已安装" if have else "未安装",
                "" if have else "unstructured 的部分分区会在解析时**联网下载**这个模型；"
                "离线机器提前 `python -m spacy download en_core_web_sm`")
        except Exception as exc:  # noqa: BLE001
            add(area, "spaCy 模型状态", None, f"查不了：{type(exc).__name__}")


# ══════════════════════════════════════════════════════════════
# 3. 外部服务
# ══════════════════════════════════════════════════════════════
async def _relation_db_facts() -> tuple[str, int, list[str], str | None, int]:
    """版本串、表数、角色名、alembic 版本、admin 账号数。一个事件循环里跑完。

    分几次 asyncio.run() 是实测炸过的：asyncpg 连接绑定在建立它的循环上，
    第二次循环复用池里的连接会得到「got Future attached to a different loop」。
    """
    from sqlalchemy import inspect, text

    from src.client import engine

    try:
        async with engine.connect() as c:
            version = str((await c.execute(text("select version()"))).scalar_one())
            names = await c.run_sync(lambda x: inspect(x).get_table_names())
            roles = []
            if "role" in names:
                roles = [r[0] for r in (await c.execute(text('select name from "role" order by id'))).all()]
            alembic = None
            if "alembic_version" in names:
                alembic = (await c.execute(text("select version_num from alembic_version"))).scalar()
            admins = 0
            if "user" in names:
                admins = (await c.execute(
                    text('select count(*) from "user" where role_id = 3')
                )).scalar_one()
            return version, len(names), roles, alembic, admins
    finally:
        await engine.dispose()


def check_services() -> None:
    area = "外部服务"
    try:
        version, ntables, roles, alembic, admins = asyncio.run(_relation_db_facts())
    except Exception as exc:  # noqa: BLE001
        add(area, "PostgreSQL 可连", False,
            f"{type(exc).__name__}: {str(exc).splitlines()[0][:140]}",
            "核对 POSTGRE_ADDR；库不存在就跑 scripts/init_db.py --create-database")
        return
    add(area, "PostgreSQL 可连", True, version.split(",")[0])
    add(area, "关系库表结构齐备", ntables >= 10, f"{ntables} 张表",
        "空库或表不齐：apps/backend/.venv/bin/python scripts/init_db.py")
    add(area, "role 表已播种（user/manager/admin）",
        {"user", "manager", "admin"} <= set(roles), ",".join(roles) or "（空）",
        "空 role 会让第一次注册撞外键违反（报错不提 role 表）：跑 scripts/init_db.py")
    head = alembic_head()
    add(area, "alembic_version 在 head", alembic == head, str(alembic),
        "缺 alembic_version → init_db.py 会 stamp；停在旧版本 → cd apps/backend && alembic upgrade head"
        f"（当前 head={head}）")
    add(area, "至少有一个 admin 账号", admins > 0, f"admin 数={admins}",
        "自助注册拿不到 admin（role_id 写死 1），/admin/* 会永远 403："
        "apps/backend/.venv/bin/python scripts/create_admin.py --name <你>")

    def redis() -> None:
        from src.client import get_redis

        try:
            add(area, "Redis 可连", get_redis().ping() is True)
        except Exception as exc:  # noqa: BLE001
            add(area, "Redis 可连", False, str(exc).splitlines()[0][:150],
                "docker compose -f apps/database/docker-compose.yml up -d redis；"
                "加了 requirepass 就填 REDIS_PASSWORD")

    def milvus() -> None:
        from src.config import milvus_host, milvus_port

        try:
            from pymilvus import MilvusClient

            names = MilvusClient(host=milvus_host, port=milvus_port, timeout=8).list_collections()
            add(area, "Milvus 可连", True, f"{milvus_host}:{milvus_port}，{len(names)} 个集合")
        except Exception as exc:  # noqa: BLE001
            add(area, "Milvus 可连", False, f"{type(exc).__name__}: {str(exc).splitlines()[0][:140]}",
                "docker compose -f apps/database/docker-compose.yml up -d milvus etcd minio")

    guard(area, "Redis", redis)
    guard(area, "Milvus", milvus)


# ══════════════════════════════════════════════════════════════
# 4. 推理面
# ══════════════════════════════════════════════════════════════
def check_providers() -> None:
    """远程 Provider 接入面的只读检查（不依赖 xinference 可达）。"""
    area = "模型接入"
    from src.config import settings

    enc_ok = False
    try:
        from src.inference import crypto

        enc_ok = crypto.available()
    except Exception:  # noqa: BLE001
        enc_ok = False
    add(area, "Provider 加密密钥（PROVIDER_KEY_ENCRYPTION_KEY）",
        enc_ok or bool(not getattr(settings, "provider_key_encryption_key", "")),
        "已配置" if enc_ok else "未配置（远程 Provider 保存/解密会被禁用，本地 Xinference 不受影响）",
        "生成一个：python -c \"import os,base64;print(base64.urlsafe_b64encode(os.urandom(32)).decode())\""
        "，写进 apps/backend/.env，然后重启后端")

    async def load() -> tuple[list[dict], dict]:
        from sqlalchemy import select

        from src.client import async_session, engine
        from src.inference import bindings
        from src.models import InferenceProvider

        try:
            async with async_session() as s:
                await bindings.refresh(s)
                rows = (await s.execute(select(InferenceProvider))).scalars().all()
                bound = {}
                for role in bindings.ROLES:
                    spec = bindings.current_spec(role)
                    bound[role] = spec.model if spec else ""
                return [
                    {"name": r.name, "kind": r.kind, "enabled": bool(r.enabled), "has_key": r.credential_ciphertext is not None}
                    for r in rows
                ], bound
        finally:
            await engine.dispose()

    try:
        provider_rows, bound = asyncio.run(load())
    except Exception as exc:  # noqa: BLE001
        add(area, "Provider / 绑定表可读", False,
            f"{type(exc).__name__}: {str(exc).splitlines()[0][:120]}",
            "关系库连不上时绑定表也读不到 —— 先修 Postgres，并确认迁移已跑到 head")
        return
    kinds = {}
    for row in provider_rows:
        kinds[row["kind"]] = kinds.get(row["kind"], 0) + 1
    add(area, "Provider 表可读", True,
        f"{len(provider_rows)} 个（{', '.join(f'{k}:{v}' for k, v in sorted(kinds.items())) or '空'}）")
    remote = [r for r in provider_rows if r["kind"] != "xinference"]
    if remote and not enc_ok:
        add(area, "有远程 Provider 但加密密钥不可用", False,
            f"{len(remote)} 个远程 Provider", "把 PROVIDER_KEY_ENCRYPTION_KEY 配好并重启后端")
    for role, model in sorted(bound.items()):
        add(area, f"绑定 {role} 有模型", bool(model), model or "(空)",
            "到管理台「模型推理」页设置角色绑定")


def check_inference(live: bool) -> None:
    area = "推理面"
    from src.config import settings
    from src.inference import auth, bindings

    st, body = auth.request("GET", "/v1/models", timeout=12)
    # xinference 3.x 把列表包在信封里：{'object':'list','data':[...]}（实测 3.5.0）。
    # 只认裸 list 的话，一条 200 会被读成「凭据不可用」—— 那是假红灯。
    models: list[str] = []
    if st == 200:
        items = body.get("data") if isinstance(body, dict) else body
    else:
        items = None
    if st == 200 and isinstance(items, list):
        models = [str(m.get("id") or m.get("model_name") or "?") for m in items]
        add(area, "xinference 可达且凭据可用", True, f"{auth.base_url()}，注册表里 {len(models)} 个模型")
    else:
        add(area, "xinference 可达且凭据可用", False, f"HTTP {st} {str(body)[:130]}",
            "填 XINFERENCE_ADMIN_USER / XINFERENCE_ADMIN_PASSWORD，或在管理台点「重连凭据」")
        return

    # 绑定要先从**表**里读进内存：bindings.snapshot() 读的是进程内快照，
    # 独立脚本里没人调过 refresh()，直接 snapshot() 会得到「全部来自 .env」的假答案
    # （而 .env 那三个 id 早就降级成第一次的种子了）。
    async def load_bindings() -> None:
        from src.client import async_session, engine

        try:
            async with async_session() as s:
                await bindings.refresh(s)
        finally:
            await engine.dispose()

    try:
        asyncio.run(load_bindings())
        bound = {role: bindings.current(role) for role in bindings.ROLES}
    except Exception as exc:  # noqa: BLE001
        add(area, "推理绑定可读", False, f"{type(exc).__name__}: {str(exc).splitlines()[0][:120]}",
            "关系库连不上时绑定表也读不到 —— 先修 Postgres")
        return
    for role, uid in sorted(bound.items()):
        add(area, f"绑定的 {role} 在注册表里", uid in models, str(uid),
            f"到管理台「模型推理」页加载 {uid}，或把绑定换成已在跑的模型")

    if not live:
        add(area, "推理活性探测", None, "未跑（加 --live 才真的打一次 embedding / rerank / 生成）",
            "注册表可读 ≠ 模型可用：这一轮撞到过 CUDA sticky device-side assert，"
            "48/57 次请求全回空回答，而 /v1/models 与 overview 都显示它在跑；"
            "而 bge-reranker-base 在注册表里躺着、加载时直接抛 CrossEncoder 构造错误")
        return

    import httpx

    token = auth.bearer()
    headers = {"Authorization": f"Bearer {token}"} if token else {}

    def post(path_: str, payload: dict, timeout: float):
        return httpx.post(f"{auth.base_url()}{path_}", json=payload, headers=headers, timeout=timeout)

    emb = bound.get("embedding")
    if emb:
        try:
            r = post("/v1/embeddings", {"model": emb, "input": ["体检"]}, 60)
            vec = (r.json().get("data") or [{}])[0].get("embedding") or []
            dim_ok = len(vec) == settings.embedding_dimension
            add(area, "embedding 可用且维度与 EMBEDDING_DIMENSION 一致",
                r.status_code == 200 and bool(vec) and dim_ok,
                f"HTTP {r.status_code}，维度 {len(vec)} vs 配置 {settings.embedding_dimension}",
                "" if dim_ok else "维度不一致会在写 Milvus 时才炸（insert 报字段维度不符）："
                "改成模型的真实输出维度，或换模型")
        except Exception as exc:  # noqa: BLE001
            add(area, "embedding 可用", False, f"{type(exc).__name__}: {str(exc).splitlines()[0][:120]}")

    rk = bound.get("rerank")
    if rk:
        try:
            r = post("/v1/rerank", {"model": rk, "query": "体检", "documents": ["体检"], "top_n": 1}, 60)
            ok = r.status_code == 200 and bool((r.json() or {}).get("results"))
            add(area, "rerank 可用", ok or None, f"HTTP {r.status_code} {str(r.text)[:100]}" if not ok else "1 条结果",
                "重排不可用不影响「能不能部署」，但开着 MIN_RELEVANCE_SCORE 的入侧就会把依据筛没："
                f"要么换 uid，要么在管理台把 rerank 绑定指到一个真能加载的模型")
        except Exception as exc:  # noqa: BLE001
            add(area, "rerank 可用", None, f"{type(exc).__name__}: {str(exc).splitlines()[0][:120]}",
                "同上：这一条记为提醒而不是拦路 —— 系统不靠重排也能跑")

    llm = bound.get("llm")
    if not llm:
        add(area, "生成探测", False, "没有绑定 llm")
        return
    try:
        r = post(
            "/v1/chat/completions",
            {"model": llm, "messages": [{"role": "user", "content": "只回两个字：就绪"}],
             "max_tokens": 16, "stream": False},
            90,
        )
        try:
            out = (r.json()["choices"][0]["message"]["content"] or "").strip()
        except Exception:  # noqa: BLE001
            out = ""
        add(area, "生成探测（最小请求真的有内容）", r.status_code == 200 and bool(out),
            f"HTTP {r.status_code}，回了 {len(out)} 字",
            "" if out else "空回答：worker 很可能已进 CUDA sticky 状态，"
            "管理台 terminate 再 launch 这个模型才能恢复")
    except Exception as exc:  # noqa: BLE001
        add(area, "生成探测", False, f"{type(exc).__name__}: {str(exc).splitlines()[0][:130]}")


# ══════════════════════════════════════════════════════════════
# 5. 仓库完整性与前端
# ══════════════════════════════════════════════════════════════
# dev.sh / wait_for_models.sh 会 exec 这些文件。它们要是没进版本库，
# 「clone 下来就能跑」这句话就是假的 —— 症状是 tmux 窗口里一句 No such file or directory。
LAUNCHER_FILES = [
    "scripts/inference_env.sh",
    "scripts/start_inference.sh",
    "scripts/wait_for_models.sh",
    "scripts/wait_for_service.sh",
    "scripts/bound_models.py",
    "scripts/load_models.sh",
    "scripts/setup_inference_env.sh",
    "scripts/selfcheck_inference.py",
    "scripts/selfcheck_knowledge_base.py",
    "scripts/selfcheck_upload_cancel.py",
    "scripts/gate_inference_http.py",
    "scripts/init_db.py",
    "scripts/create_admin.py",
    "scripts/doctor.py",
    "scripts/production_runner.py",
    "scripts/launchd_ametrine.sh",
    "scripts/backup_ametrine.py",
    "scripts/selfcheck_production.py",
]


def check_repo() -> None:
    area = "仓库与前端"

    def git(args: list[str]) -> str:
        p = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True)
        return p.stdout

    try:
        tracked = set(git(["ls-files"]).splitlines())
    except Exception as exc:  # noqa: BLE001
        add(area, "git 可用", False, str(exc)[:120], "不在 git 工作区里时这一节没有意义")
        return
    if not tracked:
        add(area, "git 可用", None, "git ls-files 没返回东西（不是仓库？）")
        return

    missing = [f for f in LAUNCHER_FILES if f not in tracked]
    add(area, "启动链与 bootstrap 脚本都已入库", not missing,
        "、".join(missing) or "全部已跟踪",
        "新克隆的机器跑不起来：git add 这些文件（这一步我不替你提交）" if missing else "")
    untracked = [l for l in git(["status", "--porcelain"]).splitlines() if l.startswith("??")]
    add(area, "工作区没有成堆未跟踪文件", not untracked or None, f"{len(untracked)} 项未跟踪",
        "部署要用的东西如果在这些里面，它就不在别人的克隆里" if untracked else "")

    fe = ROOT / "apps" / "frontend"
    add(area, "前端依赖已安装", (fe / "node_modules").is_dir() or None,
        "node_modules 存在" if (fe / "node_modules").is_dir() else "还没 pnpm install",
        "cd apps/frontend && pnpm i")
    pkg = json.loads((fe / "package.json").read_text(encoding="utf8"))
    scripts = pkg.get("scripts") or {}
    add(area, "前端有生产构建脚本", "build" in scripts, str(scripts.get("build")))
    add(area, "自带 nginx 站点配置", (fe / "deploy" / "nginx.conf").is_file(),
        str(fe / "deploy" / "nginx.conf"), "没有的话前端只能跑 vite dev server")


def check_version_meta() -> None:
    """版本号必须只有一个答案。

    v0.2.0 那次发布后这里是四处三值：OpenAPI 写 1.0.0、`/health` 写 0.1.0、
    pyproject 写 0.1.0、package.json 写 0.0.0，而 tag 是 v0.2.0。
    「部署的是哪一版」问不出来，回滚就无从谈起。
    """
    area = "版本与 meta"
    import json as _json
    import re as _re

    from src.version import APP_VERSION

    pyproject = (BACKEND / "pyproject.toml").read_text(encoding="utf8")
    pp = _re.search(r'^version = "([^"]+)"', pyproject, _re.M)
    lock = (BACKEND / "uv.lock").read_text(encoding="utf8")
    lk = _re.search(r'name = "backend"\nversion = "([^"]+)"', lock)
    pkg = _json.loads((ROOT / "apps" / "frontend" / "package.json").read_text(encoding="utf8"))
    values = {
        "src/version.py": APP_VERSION,
        "pyproject.toml": pp.group(1) if pp else None,
        "uv.lock(backend)": lk.group(1) if lk else None,
        "package.json": pkg.get("version"),
    }
    same = len(set(values.values())) == 1 and APP_VERSION not in (None, "")
    add(area, "四处版本号一致", same or None,
        " / ".join(f"{k}={v}" for k, v in values.items()),
        "" if same else "按 src/version.py 顶部的清单一次改齐（改 lock 只动那一行 version，"
        "不要顺手 uv lock —— 那要联网重解析）")
    try:
        tags = subprocess.run(["git", "-C", str(ROOT), "tag", "--sort=-v:refname"],
                              capture_output=True, text=True).stdout.split()
    except Exception:  # noqa: BLE001
        tags = []
    latest = tags[0] if tags else None
    add(area, "最新的 tag 对得上当前版本", latest == f"v{APP_VERSION}" or None,
        f"tag={latest} 代码={APP_VERSION}",
        "发布要走：commit → git tag -a v<版本> → push --follow-tags" if latest != f"v{APP_VERSION}" else "")


def check_build() -> None:
    """Build 主力化关键配置：build 原生模型绑定、项目根/代理/凭据、生产化前置。"""
    area = "Build 主力化"
    from src.build import lock as build_lock

    roots = build_lock.project_roots()
    missing_roots = [str(r) for r in roots if not r.is_dir()]
    add(area, "Build 项目根白名单可读", bool(roots) and not missing_roots,
        "、".join(str(r) for r in roots) or "（空）",
        "检查 AMETRINE_BUILD_PROJECT_ROOTS（系统路径分隔符分隔）指向存在的目录；"
        "默认允许 ~/.ametrine/build/projects 与 ~/Self")

    allow_local = os.environ.get("AMETRINE_BUILD_PROXY_ALLOW_LOCAL") == "1"
    add(area, "Build 出网代理默认拒绝环回/私网", not allow_local,
        "AMETRINE_BUILD_PROXY_ALLOW_LOCAL=1（仅测试用）" if allow_local
        else "allowlist + DNS 解析后私网/元数据拒绝",
        "取消 AMETRINE_BUILD_PROXY_ALLOW_LOCAL；生产代理不允许放行环回地址")

    from src.inference import crypto
    enc_ok = crypto.available()
    add(area, "Build Git 凭据加密密钥可用", enc_ok,
        "PROVIDER_KEY_ENCRYPTION_KEY 已配置" if enc_ok else "未配置或不可用",
        "在 apps/backend/.env 配置 PROVIDER_KEY_ENCRYPTION_KEY"
        "（python -c \"import os,base64;print(base64.urlsafe_b64encode(os.urandom(32)).decode())\"）"
        "并重启后端；加密存 GitHub PAT 依赖它")

    async def load() -> dict:
        from sqlalchemy import select

        from src.build import build_models
        from src.client import async_session, engine
        from src.inference import bindings
        from src.models import BuildGitCredential, BuildWorkspace

        try:
            async with async_session() as s:
                await bindings.refresh(s)
                spec = bindings.current_spec("build")
                info = None
                if spec is not None:
                    target = build_models.primary_target(spec)
                    info = {
                        "model": spec.model,
                        "provider_kind": spec.provider_kind,
                        "provider_name": spec.provider_name,
                        "provider_enabled": bool(spec.provider_enabled),
                        "degraded": bool(target.degraded),
                        "degraded_reason": target.degraded_reason,
                        "native_tools": bool(target.metadata.get("native_tools")),
                        "context_window": target.metadata.get("context_window"),
                        "max_tokens": target.metadata.get("max_tokens"),
                    }
                workspaces = (await s.execute(select(BuildWorkspace))).scalars().all()
                ignored = [w for w in workspaces if (w.meta or {}).get("worktree_of")]
                visible = [w for w in workspaces if w not in ignored]
                creds = (
                    await s.execute(select(BuildGitCredential))
                ).scalars().all()
                return {
                    "build": info,
                    "workspaces": [
                        {
                            "name": w.name,
                            "root": str(w.root_path or w.path or ""),
                            "caps": w.capabilities or {},
                        }
                        for w in visible
                    ],
                    "credentials": len(creds),
                }
        finally:
            await engine.dispose()

    try:
        data = asyncio.run(load())
    except Exception as exc:  # noqa: BLE001
        add(area, "Build 配置表可读（迁移已跑到 head）", False,
            f"{type(exc).__name__}: {str(exc).splitlines()[0][:120]}",
            "cd apps/backend && .venv/bin/alembic upgrade head")
        return

    info = data["build"]
    if info is None:
        add(area, "build 角色绑定原生模型", False, "未绑定",
            "到管理台「模型推理」手动绑定 build 角色，选择原生工具调用 provider"
            "（不会自动回退 llm；OpenCode Go 仅显式 degraded 备选）")
    elif not info["provider_enabled"]:
        add(area, "build 角色绑定原生模型", False,
            f"{info['model']} 的 provider {info['provider_name']} 已被禁用",
            "在管理台启用该 Provider 或改绑可用 provider")
    elif info["degraded"]:
        add(area, "build 角色绑定原生模型", False,
            f"{info['model']}（{info['provider_name']}）：{info['degraded_reason']}",
            "到管理台「模型推理」把 build 角色改绑原生工具调用 provider（不要选 OpenCode Go）")
    elif not info["native_tools"]:
        add(area, "build 角色绑定原生模型", False,
            f"{info['model']}（{info['provider_kind']}）metadata.native_tools=false",
            "换支持原生 tool_calls 的 provider/model，或在模型配置里开启 native_tools")
    else:
        add(area, "build 角色绑定原生模型", True,
            f"{info['model']}（{info['provider_name'] or info['provider_kind']}；"
            f"context={info['context_window']} max={info['max_tokens']}）")

    workspaces = data["workspaces"]
    if not workspaces:
        add(area, "Build 项目绑定", None, "还没有 Build 项目",
            "到构建页新建/绑定一个真实仓库（必须在项目根白名单内）")
    else:
        missing_paths: list[str] = []
        outside_paths: list[str] = []
        empty_allowlist: list[str] = []
        allowed = [p.resolve() for p in roots]
        for item in workspaces:
            root = Path(os.path.expanduser(item["root"])).resolve(strict=False)
            if not root.is_dir():
                missing_paths.append(f"{item['name']}（{root}）")
                continue
            if not any(root != base and root.is_relative_to(base) for base in allowed):
                outside_paths.append(f"{item['name']}（{root}）")
            net = item["caps"].get("network") if isinstance(item["caps"], dict) else {}
            if isinstance(net, dict) and net.get("mode") == "allowlist" and not net.get("hosts"):
                empty_allowlist.append(item["name"])
        if missing_paths:
            add(area, "Build 项目根目录存在", False, "；".join(missing_paths),
                "恢复目录，或到构建页重新绑定/删除失效项目")
        else:
            add(area, "Build 项目根目录存在", True, f"{len(workspaces)} 个项目")
        if outside_paths:
            add(area, "Build 项目在白名单内", None, "；".join(outside_paths),
                "到构建页新建白名单根内的项目；旧默认工作区只用于兼容，不是真实项目")
        elif workspaces:
            add(area, "Build 项目在白名单内", True, f"{len(workspaces)} 个项目")
        if empty_allowlist:
            add(area, "Build 网络 allowlist 有 hosts", None, "、".join(empty_allowlist),
                "network.mode=allowlist 但 hosts 为空会拒绝全部出网；到项目设置里加域名或关闭网络")

    creds = data["credentials"]
    if creds:
        add(area, "Build Git 凭据已保存", True, f"{creds} 条（仅密文，不显示 token）")
    else:
        add(area, "Build Git 凭据已保存", None, "尚未保存 GitHub PAT",
            "需要私有仓库 https git fetch/push 时，到构建页配置 Git 凭据（加密保存）")


def _launchd_info(plist: Path) -> dict:
    data = plistlib.loads(plist.read_bytes())
    args = [str(a) for a in (data.get("ProgramArguments") or [])]
    envs = {str(k): str(v) for k, v in (data.get("EnvironmentVariables") or {}).items()}
    port = "3000"
    host = "127.0.0.1"
    for flag in ("--port", "--host"):
        if flag in args:
            idx = args.index(flag)
            if idx + 1 < len(args):
                if flag == "--port":
                    port = args[idx + 1]
                else:
                    host = args[idx + 1]
    return {
        "data": data,
        "args": args,
        "envs": envs,
        "port": port,
        "host": host,
        "has_reload": "--reload" in args,
        "has_workers": any(a == "--workers" or a.startswith("--workers=") for a in args),
        "has_runner": any(a.endswith("production_runner.py") for a in args),
        "keep_alive": bool(data.get("KeepAlive")),
        "run_at_load": bool(data.get("RunAtLoad")),
    }


def check_production() -> None:
    """生产模式：launchd plist、单 worker/无 reload、前端产物、/health 与页面。"""
    area = "生产服务"
    label = os.environ.get("AMETRINE_LAUNCHD_LABEL") or "com.ametrine.backend"
    la_dir = Path(os.path.expanduser(os.environ.get("AMETRINE_LAUNCHD_DIR") or "~/Library/LaunchAgents"))
    plist = la_dir / f"{label}.plist"
    dist = Path(os.path.expanduser(
        os.environ.get("AMETRINE_FRONTEND_DIST") or str(ROOT / "apps" / "frontend" / "dist")
    ))
    index = dist / "index.html"
    installed = plist.is_file()
    prod_env = (os.environ.get("AMETRINE_ENV") or "").lower() == "production" or (
        os.environ.get("AMETRINE_SERVE_FRONTEND") or ""
    ).lower() in ("1", "true", "yes")

    if index.is_file():
        add(area, "前端生产构建产物", True, str(index))
    elif installed or prod_env:
        add(area, "前端生产构建产物", False, f"缺少 {index}",
            "cd apps/frontend && pnpm build，或 bash scripts/launchd_ametrine.sh install --build")
    else:
        add(area, "前端生产构建产物", None, f"尚未构建（{index} 不存在）",
            "生产前先 cd apps/frontend && pnpm build")

    if not installed:
        add(area, "launchd 生产服务", None, f"未安装（{plist}）",
            "bash scripts/launchd_ametrine.sh install --build（开发环境仍用 ./dev.sh；"
            "生产服务无 --reload、单 worker、托管前端构建产物）")
        if prod_env:
            add(area, "生产模式配置", None, "当前进程是 production 但没有找到 launchd plist",
                "用正式入口启动：bash scripts/launchd_ametrine.sh install --build")
        return

    try:
        info = _launchd_info(plist)
    except Exception as exc:  # noqa: BLE001
        add(area, "launchd plist 可读", False, f"{type(exc).__name__}: {str(exc)[:120]}",
            f"删除并重新安装：rm -f '{plist}' && bash scripts/launchd_ametrine.sh install --build")
        return

    problems: list[str] = []
    if info["has_reload"]:
        problems.append("ProgramArguments 含 --reload")
    if info["has_workers"]:
        problems.append("ProgramArguments 含 --workers（单 worker 保护要求不显式开多 worker）")
    if not info["has_runner"]:
        problems.append("未通过 scripts/production_runner.py 启动（缺日志轮转/优雅关停）")
    if info["envs"].get("AMETRINE_ENV") != "production":
        problems.append("EnvironmentVariables 缺 AMETRINE_ENV=production")
    if info["envs"].get("AMETRINE_SERVE_FRONTEND") != "1":
        problems.append("EnvironmentVariables 缺 AMETRINE_SERVE_FRONTEND=1")
    if not info["keep_alive"]:
        problems.append("KeepAlive 未开启（进程退出不会自动恢复）")
    if not info["run_at_load"]:
        problems.append("RunAtLoad 未开启（重启/登录后不会自动启动）")
    add(area, "launchd 配置为单 worker 无 reload", not problems,
        "；".join(problems) or f"{label}：production_runner.py，KeepAlive+RunAtLoad，日志轮转",
        "重新安装：bash scripts/launchd_ametrine.sh install --build")

    base = f"http://{info['host']}:{info['port']}"
    health_ok = False
    try:
        with urllib.request.urlopen(f"{base}/health", timeout=4) as resp:
            raw = resp.read().decode("utf-8", "replace")
            health_ok = resp.status == 200
        detail = raw[:180]
        add(area, "生产 /health 200", health_ok, detail,
            "bash scripts/launchd_ametrine.sh status；看日志 bash scripts/launchd_ametrine.sh logs；"
            "必要时 bash scripts/launchd_ametrine.sh restart")
    except Exception as exc:  # noqa: BLE001
        add(area, "生产 /health 200", False, f"{type(exc).__name__}: {str(exc)[:120]}",
            "bash scripts/launchd_ametrine.sh status；看日志 bash scripts/launchd_ametrine.sh logs；"
            "必要时 bash scripts/launchd_ametrine.sh restart")
    if health_ok:
        try:
            with urllib.request.urlopen(f"{base}/", timeout=4) as resp:
                html = resp.read().decode("utf-8", "replace")
                ok_page = resp.status == 200 and ('id="root"' in html or "<div id='root'" in html)
            add(area, "生产页面可打开", ok_page, f"{base}/ HTTP 200",
                "确认 apps/frontend/dist/index.html 存在并重新运行 install --build")
        except Exception as exc:  # noqa: BLE001
            add(area, "生产页面可打开", False, f"{type(exc).__name__}: {str(exc)[:120]}",
                "确认 apps/frontend/dist 存在且服务已设置 AMETRINE_SERVE_FRONTEND=1")


def check_pa() -> None:
    """PA 控制面：迁移表、build 角色绑定、outbox 死信（只读）。"""
    area = "PA 控制面"

    async def load() -> dict:
        from sqlalchemy import func, select

        from src.client import async_session, engine
        from src.models import (
            InferenceRoleBinding,
            PaEffect,
            PaTask,
        )

        try:
            async with async_session() as session:
                task_counts = dict(
                    (stage, int(count))
                    for stage, count in (
                        await session.execute(
                            select(PaTask.stage, func.count()).group_by(PaTask.stage)
                        )
                    ).all()
                )
                dead = int(
                    (
                        await session.execute(
                            select(func.count())
                            .select_from(PaEffect)
                            .where(PaEffect.status.in_(("dead", "failed")))
                        )
                    ).scalar_one()
                    or 0
                )
                pending_retry = int(
                    (
                        await session.execute(
                            select(func.count())
                            .select_from(PaEffect)
                            .where(PaEffect.status == "pending", PaEffect.attempts > 0)
                        )
                    ).scalar_one()
                    or 0
                )
                build_bound = (
                    await session.execute(
                        select(InferenceRoleBinding).where(
                            InferenceRoleBinding.role == "build"
                        )
                    )
                ).scalar_one_or_none()
                return {
                    "task_counts": task_counts,
                    "dead": dead,
                    "pending_retry": pending_retry,
                    "build_bound": build_bound is not None,
                }
        finally:
            await engine.dispose()

    try:
        data = asyncio.run(load())
    except Exception as exc:  # noqa: BLE001
        add(area, "PA 表可读（迁移已跑到 head）", False,
            f"{type(exc).__name__}: {str(exc).splitlines()[0][:120]}",
            "cd apps/backend && .venv/bin/alembic upgrade head")
        return
    counts = data["task_counts"]
    summary = "、".join(f"{k}:{v}" for k, v in sorted(counts.items())) or "空"
    add(area, "PA 任务表可读", True, f"{summary}（queued/working/needs_you 等）")
    add(area, "build 角色已手动绑定", data["build_bound"],
        "已绑定" if data["build_bound"] else "未绑定",
        "到管理台「模型推理」绑定 build 角色（不会自动回落 llm）")
    add(area, "PA effect outbox 无死信", data["dead"] == 0,
        f"dead/failed={data['dead']}，退避中={data['pending_retry']}",
        "查看 GET /api/pa/effects 的 last_error 后重试/重新派发；瞬态 408/429/5xx 会自动退避 3 次")
    if data["pending_retry"]:
        add(area, "PA effect 退避重试中", None,
            f"{data['pending_retry']} 个 pending 等待下次重试",
            "通常会自动恢复；持续失败会进入 dead 并报 FAIL")


def main() -> int:
    ap = argparse.ArgumentParser(description="部署体检（只读，什么都不改）")
    ap.add_argument("--live", action="store_true",
                    help="真的调用一次 embedding / rerank / 生成（慢 5-90s，但这是唯一能证明模型可用的检查）")
    ap.add_argument("--json", action="store_true", help="输出 JSON 而不是人读格式")
    ap.add_argument("-v", "--verbose", action="store_true", help="连 OK 行一起打")
    args = ap.parse_args()

    if not args.json:
        print(f"体检目标：{ROOT}")
        print(f"Python：{sys.version.split()[0]}  驱动：{Path(sys.executable).parent}")
    try:
        from src.config import settings
    except Exception as exc:  # noqa: BLE001
        # 配置读不出来，后面的每一条检查都没有意义 —— 直接把这条说清楚
        print(f"✗ [配置] .env 加载失败：{str(exc).splitlines()[0]}")
        print("    ↳ 这是拦路的：cp apps/backend/.env.example apps/backend/.env 再填值")
        return 1

    check_config(settings)
    guard("解析能力", "解析能力检查", check_parsers)
    guard("外部服务", "外部服务检查", check_services)
    guard("模型接入", "模型接入检查", check_providers)
    guard("推理面", "推理面检查", lambda: check_inference(args.live))
    guard("Build 主力化", "Build 配置检查", check_build)
    guard("生产服务", "生产服务检查", check_production)
    guard("PA 控制面", "PA 控制面检查", check_pa)
    guard("仓库与前端", "仓库检查", check_repo)
    guard("版本与 meta", "版本检查", check_version_meta)

    fails = [r for r in ROWS if r.level == "FAIL"]
    warns = [r for r in ROWS if r.level == "WARN"]

    if args.json:
        print(json.dumps({"fail": len(fails), "warn": len(warns),
                          "rows": [r.as_dict() for r in ROWS]}, ensure_ascii=False, indent=2))
        return 1 if fails else 0

    order = {"FAIL": 0, "WARN": 1, "OK": 2}
    # 按检查发生的顺序分区（配置 → 解析 → 服务 → 推理 → 仓库），
    # 而不是按分区名的字面排序 —— 中文标题排出来的顺序没有意义，还会把「配置」放最后。
    seen: list[str] = []
    for r in ROWS:
        if r.area not in seen:
            seen.append(r.area)
    printed: set[str] = set()
    for row in sorted(ROWS, key=lambda r: (seen.index(r.area), order[r.level])):
        if row.area not in printed:
            printed.add(row.area)
            print(f"\n── {row.area} " + "─" * max(0, 40 - len(row.area)))
        if row.level == "OK" and not args.verbose:
            continue
        mark = {"OK": "✓", "WARN": "!", "FAIL": "✗"}[row.level]
        print(f"{mark} {row.label}" + (f" — {row.detail}" if row.detail else ""))
        if row.level != "OK" and row.fix:
            print(f"    ↳ {row.fix}")

    print(f"\n通过 {sum(1 for r in ROWS if r.level == 'OK')} 项，"
          f"警告 {len(warns)} 项，失败 {len(fails)} 项。")
    print("结论：" + ("还有拦路的问题，按上面 ✗ 的 ↳ 逐条修。" if fails else
                     "没有拦路问题；! 是会让某个功能降级、但不挡部署的缺口。"))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
