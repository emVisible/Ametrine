from os import path, getenv, environ
from contextlib import asynccontextmanager

import asyncio
import socket
import anyio
from dotenv import load_dotenv
from fastapi import FastAPI, APIRouter, Depends
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import (
    get_redoc_html,
    get_swagger_ui_html,
    get_swagger_ui_oauth2_redirect_html,
)
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from torch.cuda import empty_cache, ipc_collect, is_available
from redis import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from src.a2a.controller import route_a2a, route_a2a_well_known
from src.activity.controller import route_activity
from src.agent.controller import route_agent
from src.build.controller import route_build
from src.build.control import get_control
from src.build.dsh import get_supervisor
from src.build.gateway import route_gateway
from src.build.service import reconcile_orphaned_build_state
from src.build.plugin_controller import route_plugins
from src.kernel.controller import route_kernel
from src.kernel.service import get_kernel as get_dsh_kernel
from src.chat.controller import route_chat
from src.client import (
    async_session,
    engine,
    get_relation_db,
    TokenizerUnavailable,
)
from src.config import (
    ENV_FILE,
    cors_origins,
    milvus_host,
    milvus_port,
    redis_db,
    redis_host,
    redis_password,
    redis_port,
)
from src.version import APP_VERSION, build_info
from src.conversation.controller import route_conversation
from src.inference import auth as inference_auth
from src.inference import bindings as inference_bindings
from src.inference.controller import route_inference
from src.inference.errors import ModelUnavailable, XinferenceRejected, XinferenceUnavailable
from src.inference.backends.base import ProviderError
from src.inference import usage as inference_usage
from src.llm.controller import route_llm
from src.middleware.exceptions import (
    custom_http_exception_handler,
    milvus_unavailable_handler,
    model_unavailable_handler,
    provider_error_handler,
    tokenizer_unavailable_handler,
    unhandled_exception_handler,
    validation_exception_handler,
    xinference_rejected_handler,
    xinference_unavailable_handler,
)
from src.middleware.logger import config_logger, log_config
from src.mobile import push as mobile_push
from src.mobile.controller import route_mobile
from src.offline.controller import route_offline
from src.personal.controller import route_personal
from src.personal.memory_controller import route_memory
from src.personal.worker import memory_worker_loop
from src.relation.documents.ingest_jobs import kb_ingest_worker_loop
from src.jobs.registry import WorkerRegistry, set_worker_registry
from src.pa.controller import route_pa
from src.paos.controller import route_paos
from src.pa.effects_worker import effect_worker_loop
from src.pa.proactive import source_poll_loop
from src.pa.project_sync import project_sync_loop
from src.production import (
    acquire_single_worker_lock,
    production_mode,
    serve_frontend,
)
from src.middleware.response import IResponse
from src.rls import RLSContextMiddleware
from src.models import Base
from src.vector.errors import MilvusServiceUnavailable
from src.relation.controller import route_relation
from src.share.controller import route_share
from src.system.arbor import route_arbor
from src.system.controller import route_system
from src.capability.controller import route_agents, route_capability, route_device
from src.user.auth.controller import route_auth
from src.user.controller import route_base
from src.user.permissions.authz_controller import route_authz
from src.user.permissions.controller import route_user_permission
from src.vector.controller import route_vector_milvus


async def bootstrap_inference():
    """启动时把「角色 → 模型」读进内存，并顺手试一次 xinference 登录。

    两件事都必须在这里做而不是等第一个请求：
      * 绑定不预读，同步 getter 就得在每条请求里查库（而它是同步函数，查不了）；
      * 登录失败要**在启动日志里就看得见**。这台机器真实的教训是：服务全部健康、
        界面就是答不上来，真相是后端每次调用 xinference 都 401 —— 而当时没有任何地方
        说得出这件事。
    """
    try:
        async with async_session() as session:
            snap = await inference_bindings.bootstrap(session)
        if inference_bindings.current_mode() == "remote":
            config_logger.critical(
                "inference bindings loaded: mode=remote, roles=%s（远端模式没有 .env 回落）",
                snap or "(未绑定)",
            )
        else:
            config_logger.critical(
                "inference bindings loaded: mode=local, roles=%s", snap or "(空，回落 .env)"
            )
    except Exception as exc:  # noqa: BLE001 读不到绑定不该阻止应用起来
        config_logger.error("读取推理绑定失败（仅本地模式回落 .env 模型 id）：%s", exc)

    try:
        await anyio.to_thread.run_sync(inference_auth.bearer)
        config_logger.critical("xinference 凭据就绪（%s）", inference_auth.base_url())
    except Exception as exc:  # noqa: BLE001
        config_logger.warning("拿不到 xinference 凭据，推理相关接口会回 503：%s", exc)


async def keep_bindings_fresh():
    """绑定快照的**唯一**定期重读者。

    快照是进程内的，而 `bindings.stale()` 以前只有两个管理端 GET 在问；多 worker 部署
    （`bindings.py` 里 `STALE_AFTER_SECONDS` 就是为它写的）下，A 进程改了绑定，
    B 进程永远不去读 ⇒ 「界面显示已换、一部分请求一直走旧模型」。同步 getter 不能查库
    （每条请求都要走它），所以重读放在这里：读侧仍然零 IO，而那条 TTL 第一次真的生效。
    """
    while True:
        await anyio.sleep(inference_bindings.STALE_AFTER_SECONDS)
        try:
            async with async_session() as session:
                changed = await inference_bindings.refresh_if_changed(session)
            if changed:
                config_logger.critical("推理绑定快照已更新（可能是别的 worker 改的）：%s", changed)
                if "build" in changed:
                    try:
                        reset = await get_supervisor().reset_idle_runtimes()
                        if reset:
                            config_logger.info("build idle runtimes reset after binding change: %s", reset)
                    except Exception as exc:  # noqa: BLE001
                        config_logger.warning("reset idle build runtimes failed: %s", exc)
        except anyio.get_cancelled_exc_class():
            raise
        except Exception as exc:  # noqa: BLE001 定期任务不许把应用带崩
            config_logger.warning("定期重读推理绑定失败：%s", exc)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # 单 worker 保护：同一台机器上 dev 与 launchd 生产服务共用一把锁；重复实例在
    # 接管 DB/dsh runtime 之前就失败退出，而不是互相踩运行态。
    worker_lock = acquire_single_worker_lock()
    try:
        if is_available():
            config_logger.critical("CUDA is available. Initializing...")
        else:
            config_logger.critical("CUDA not available. Proceeding without GPU.")
        config_logger.critical("Ametrine mode=%s worker=single", "production" if production_mode() else "development")
        await create_all()
        # Amy 的系统级 SOUL 来自 DB 不可变版本：空库用仓库种子播种 1.0.0；
        # 已有版本不覆盖。无 active 版本时运行时明确失败，不静默回退到仓库文件。
        from src.amy.soul_service import AmySoulService  # noqa: PLC0415

        async with async_session() as session:
            soul = await AmySoulService(session).ensure_seed()
        config_logger.info("Amy SOUL active: v%s (%s)", soul.version, soul.sha256[:12])
        # 上一进程留下的 running/waiting 构建会话没有活 runtime 了；先收尾再对外服务，
        # 否则界面会永久停在「运行中」，输入框也一直不可用。
        try:
            from src.rls import rls_bypass  # noqa: PLC0415

            with rls_bypass():
                fixed = await reconcile_orphaned_build_state(
                    "Ametrine 服务重启，构建运行已中断；可以重新发送任务"
                )
            if fixed:
                config_logger.warning("reconciled %s interrupted build session(s)", fixed)
        except Exception as exc:  # noqa: BLE001
            config_logger.warning("build state reconciliation failed: %s", exc)
        await bootstrap_inference()

        async def warm_build_engine():
            # dsh profile 初始化会跑一次 pnpm；放到后台，别让 /health 等它。
            try:
                await get_supervisor().ensure_profiles()
                config_logger.critical("dsh build profiles ready")
            except Exception as exc:  # noqa: BLE001
                config_logger.warning("dsh build profiles not ready: %s", exc)

        dsh_kernel = get_dsh_kernel()

        async def refresh_profiles_after_kernel_switch(version: str) -> None:
            supervisor = get_supervisor()
            supervisor.invalidate_profiles()
            try:
                await supervisor.ensure_profiles()
                config_logger.critical("dsh kernel switched to %s; profiles refreshed", version)
            except Exception as exc:  # noqa: BLE001 切换已提交，profile 刷新失败留给状态页暴露
                config_logger.warning(
                    "dsh kernel switched to %s but profiles refresh failed: %s", version, exc
                )

        dsh_kernel.add_switch_listener(refresh_profiles_after_kernel_switch)
        registry = WorkerRegistry()
        registry.register("bindings", keep_bindings_fresh)
        registry.register("usage_flush", inference_usage.flush_loop)
        registry.register("pa_source_poll", source_poll_loop)
        registry.register("pa_project_sync", project_sync_loop)
        registry.register("pa_effects", effect_worker_loop)
        registry.register("memory_worker", memory_worker_loop)
        registry.register("kb_ingest", kb_ingest_worker_loop)
        registry.register("mobile_push", mobile_push.mobile_push_loop)
        registry.register("kernel_update", dsh_kernel.auto_update_loop)
        registry.register("build_warmer", warm_build_engine, kind="task")
        set_worker_registry(registry)
        await registry.start_all()
        try:
            yield
        finally:
            # 先停 worker（带超时取消 + 等待），再收 dsh runtime 与控制桥，最后关数据库/GPU。
            await registry.stop_all(timeout=5.0)
            set_worker_registry(None)
            # 先收掉 dsh runtime 与控制桥，再关数据库/GPU 资源；它们是子进程，不能随 uvicorn 一起失控。
            try:
                await get_supervisor().close()
            except Exception:  # noqa: BLE001
                pass
            try:
                await get_control().stop()
            except Exception:  # noqa: BLE001
                pass
            # 停机前把队列里剩的用量落一次库：不 await 的话最后 ≤1s 的请求会无声消失
            try:
                await inference_usage.flush_once()
            except Exception:  # noqa: BLE001 收尾失败不阻止关停
                pass
            # 关连接池不该看 CUDA 的脸色：engine 是无条件建出来的，原来它写在
            # `if is_available()` 里面 —— 没有 GPU 的部署每次关停都漏一个连接池。
            await engine.dispose()
            if is_available():
                empty_cache()
                ipc_collect()
    finally:
        worker_lock.release()


load_dotenv(ENV_FILE)
for key in ("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY"):
    value = getenv(key)
    if value:
        environ[key] = value

log_config()
app = FastAPI(
    title="Ametrine",
    version=APP_VERSION,
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url="/openapi.json",
    swagger_ui_oauth2_redirect_url="/oauth2-redirect",
    default_response_class=IResponse,
)
app.add_exception_handler(StarletteHTTPException, custom_http_exception_handler)
app.add_exception_handler(RequestValidationError, validation_exception_handler)
# 依赖解析阶段抛的异常不会经过路由里的 try/except，所以「分词器不可用」这类
# 部署级故障必须由应用层统一翻译成 503，否则它们永远是裸 500。
app.add_exception_handler(TokenizerUnavailable, tokenizer_unavailable_handler)
# xinference 连不上/凭据不可用同样是部署级故障（且常在依赖阶段抛出）→ 503 + Retry-After
app.add_exception_handler(XinferenceUnavailable, xinference_unavailable_handler)
# 绑定的模型没加载 → 503 并说出该去哪儿加载。以前这条是裸 500 + 追踪码，
# 而系统其实明确知道缺哪个模型 —— 那是「把已知的事说成未知」。
app.add_exception_handler(ModelUnavailable, model_unavailable_handler)
# Milvus 未起/不可达是部署级故障 → 503 并给出启动指引，而不是依赖解析阶段 500
app.add_exception_handler(MilvusServiceUnavailable, milvus_unavailable_handler)
# 服务器明确拒绝的动作（400/404/409）要原样说出去，不能退化成「服务内部错误 + 追踪码」
app.add_exception_handler(XinferenceRejected, xinference_rejected_handler)
# 远程 Provider 的 401/429/5xx/超时 → 429/400/503 + Retry-After（错误消息不含 key）
app.add_exception_handler(ProviderError, provider_error_handler)
# 兜底必须是**最后一个**注册的 Exception 处理器：它保证任何漏网异常也回到统一信封，
# 而不是 Starlette 的纯文本 `Internal Server Error`（前端解析不到 message 就只剩转圈）。
app.add_exception_handler(Exception, unhandled_exception_handler)
route_prefix = "/api"
# 来源列表由 CORS_ORIGINS 给（逗号分隔），默认只放本机 vite 的地址。
# 这里原来还挂着 "*"，而 allow_credentials=True —— 通配来源 + 允许带凭据
# 等于「任何网站都能拿用户浏览器里已有的凭证打这台机器」，虽然实际浏览器会拒绝
# 通配与凭证并存，但配置本身是错的，而且 "*" 让「加新前端」变成一件不用思考的事。
white_list = [origin.strip() for origin in cors_origins.split(",") if origin.strip()]
app.include_router(route_base, prefix=route_prefix)
app.include_router(route_auth, prefix=route_prefix)
app.include_router(route_relation, prefix=route_prefix)
app.include_router(route_vector_milvus, prefix=route_prefix)
app.include_router(route_chat, prefix=route_prefix)
app.include_router(route_agent, prefix=route_prefix)
app.include_router(route_activity, prefix=route_prefix)
app.include_router(route_build, prefix=route_prefix)
app.include_router(route_plugins, prefix=route_prefix)
app.include_router(route_kernel, prefix=route_prefix)
app.include_router(route_gateway, prefix=route_prefix)
app.include_router(route_llm, prefix=route_prefix)
app.include_router(route_conversation, prefix=route_prefix)
app.include_router(route_personal, prefix=route_prefix)
app.include_router(route_memory, prefix=route_prefix)
app.include_router(route_pa, prefix=route_prefix)
app.include_router(route_paos, prefix=route_prefix)
app.include_router(route_mobile, prefix=route_prefix)
app.include_router(route_offline, prefix=route_prefix)
app.include_router(route_share, prefix=route_prefix)
app.include_router(route_user_permission, prefix="/api")
app.include_router(route_authz, prefix="/api")
app.include_router(route_device, prefix=route_prefix)
app.include_router(route_capability, prefix=route_prefix)
app.include_router(route_agents, prefix=route_prefix)
app.include_router(route_a2a, prefix=route_prefix)
app.include_router(route_a2a_well_known)
app.include_router(route_system, prefix=route_prefix)
# 推理管理面：整面只允许管理员（闸门挂在 router 的 dependencies 上，新加路由不会漏判）
app.include_router(route_inference, prefix=route_prefix)
# 中控台（Arborist）状态契约：不鉴权、裸 JSON，形状要求见 src/system/arbor.py
app.include_router(route_arbor, prefix=route_prefix)


app.add_middleware(RLSContextMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=white_list,
    expose_headers=["X-Session-ID"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


async def create_all():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


static_dir = path.dirname(path.abspath(__file__))
app.mount("/static", StaticFiles(directory=f"{static_dir}/static"), name="static")


@app.get("/docs", include_in_schema=False)
async def custom_swagger_ui_html():
    return get_swagger_ui_html(
        openapi_url=app.openapi_url,
        title=app.title,
        oauth2_redirect_url=app.swagger_ui_oauth2_redirect_url,
        swagger_js_url="/static/swagger/swagger-ui-bundle.js",
        swagger_css_url="/static/swagger/swagger-ui.css",
    )


@app.get(app.swagger_ui_oauth2_redirect_url, include_in_schema=False)
async def swagger_ui_redirect():
    return get_swagger_ui_oauth2_redirect_html()


@app.get("/redoc", include_in_schema=False)
async def redoc_html():
    return get_redoc_html(
        openapi_url=app.openapi_url,
        title=app.title + " - ReDoc",
        redoc_js_url="/static/redoc/redoc.standalone.js",
    )


@app.get("/health")
async def health(
    db: AsyncSession = Depends(get_relation_db),
):
    """外部探针用的存活检查：只回答 ok / 哪个组件不行。

    这里不通过 Depends(get_milvus_service) 建 MilvusClient：Milvus 没起来时 pymilvus
    会阻塞重试几十秒，探针读成「服务挂了」；也不在依赖阶段 ping Redis（失败直接 500）。
    改成各自带短超时的独立探测，任何依赖挂掉都快速返回 HTTP 200 + status=degraded。

    原来这里把 str(e) 原样返回，而它是匿名可达的 —— psycopg / redis 的连接错误里
    通常带主机名与端口。带上下文的诊断信息挪到了登录后的 /api/system/overview。
    """
    status = {
        "status": "ok",
        # 读 src/version.py：这里以前自己写死一个字符串，于是 `/health`、OpenAPI 与
        # pyproject 三个地方可以各说一套（v0.2.0 那次就是这样）。
        "version": APP_VERSION,
        "build": build_info(),
        "mode": "production" if production_mode() else "development",
        "worker": "single",
        "services": {},
    }

    def fail(key: str, err: Exception | str):
        status["services"][key] = f"error:{err if isinstance(err, str) else type(err).__name__}"
        status["status"] = "degraded"

    try:
        await asyncio.wait_for(db.execute(text("SELECT 1")), timeout=2.0)
        status["services"]["postgres"] = "ok"
    except Exception as e:  # noqa: BLE001
        fail("postgres", e)
    try:
        client = Redis(
            host=redis_host,
            port=redis_port,
            db=redis_db,
            password=redis_password or None,
            socket_connect_timeout=1,
            socket_timeout=1,
        )
        client.ping()
        client.close()
        status["services"]["redis"] = "ok"
    except Exception as e:  # noqa: BLE001
        fail("redis", e)
    try:
        with socket.create_connection((milvus_host, int(milvus_port)), timeout=1.0):
            pass
        status["services"]["milvus"] = "ok"
    except Exception as e:  # noqa: BLE001
        fail("milvus", e)

    return status


# 必须最后注册：显式路由（/api、/health、/docs、/redoc、/static）先匹配，未匹配路径
# 才交给生产静态托管 / SPA 回退 / 开发模式根跳转。
@app.get("/{full_path:path}", include_in_schema=False)
async def frontend_or_root(full_path: str):
    """生产托管前端构建产物与 SPA 回退；开发模式 `/` 仍跳 `/docs`。"""
    return serve_frontend(full_path)
