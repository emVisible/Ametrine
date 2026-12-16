import inspect
import logging
import os
import re
import stat
from datetime import datetime, timezone
from functools import wraps
from logging import (DEBUG, FileHandler, Filter, Formatter, INFO, StreamHandler,
                     basicConfig, getLogger)

from colorlog import ColoredFormatter
from pydantic import BaseModel

from .tags import LoggerTag
from ..config import LOG_FILE, ENV_FILE, settings


def _secure_file(path: str) -> None:
    """密钥文件与日志只允许属主读写。

    FileHandler 按 umask 创建文件（实测 644），而 ametrine.log 会记录启动配置与
    异常上下文；.env 里则是数据库口令与主密钥。两者都不该对同机其他账号可读。
    """
    try:
        if os.path.exists(path):
            os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        pass


# 连接串里的口令 / 显式密钥赋值。日志里出现这两种是最常见的两类泄露：
# 启动异常会带出 POSTGRE_ADDR，调试打印会带出 SECRET_KEY=...。
_REDACT_PATTERNS = (
    # 整段 userinfo 都遮掉：历史日志里出现过 `://****@postgres:preview@host`
    # 这种「旧脱敏把星号插在 scheme 后、真口令仍在」的形状，只遮 `user:pass`
    # 会漏掉它。greedy 的 `[^/\s]+` 会一直吃到最后一个 `@`。
    (
        re.compile(
            r"(\b(?:postgres(?:ql)?(?:\+\w+)?|redis|rediss|mysql|mongodb(?:\+srv)?)://)"
            r"[^/\s]+@"
        ),
        r"\1****@",
    ),
    (
        re.compile(r"(?i)(\bSECRET_KEY\s*[=:]\s*)([^\s,;]+)"),
        r"\1****",
    ),
    (
        # 带前缀的变量名也必须命中：`DB_PASSWORD`、`XINFERENCE_ADMIN_PASSWORD`、
        # `PROVIDER_KEY_ENCRYPTION_KEY`。原先只匹配裸 `password=`，`\b` 在 `_` 前不成立，
        # 于是这些最常见的真实变量名一条都遮不住。
        re.compile(
            r"(?i)(\b[A-Za-z0-9_]*(?:password|passwd|api[_-]?key|access[_-]?token"
            r"|secret|token|encryption_key)\s*[=:]\s*)([^\s,;]+)"
        ),
        r"\1****",
    ),
)


def redact_text(text: str) -> str:
    for pattern, replacement in _REDACT_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


class _RedactFilter(Filter):
    def filter(self, record) -> bool:  # noqa: A003 - logging API
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001
            return True
        redacted = redact_text(message)
        if redacted != message:
            record.msg = redacted
            record.args = ()
        return True


_REDACT_FILTER = _RedactFilter()
_secure_file(ENV_FILE)


def _redacting_record_factory(*args, **kwargs):
    """在 LogRecord 创建时就脱敏，而不是只给“import 时已存在”的 handler 挂 filter。

    之后由框架（uvicorn / basicConfig / 测试）追加的 handler 会自动继承脱敏结果，
    不再依赖某一刻的 handler 列表快照。
    """
    record = _ORIGINAL_RECORD_FACTORY(*args, **kwargs)
    try:
        message = record.getMessage()
    except Exception:  # noqa: BLE001
        return record
    redacted = redact_text(message)
    if redacted != message:
        record.msg = redacted
        record.args = ()
    return record


_ORIGINAL_RECORD_FACTORY = logging.getLogRecordFactory()
logging.setLogRecordFactory(_redacting_record_factory)


def _install_redaction_filters() -> None:
    """给当前所有 handler 再挂一层 filter（双保险）。"""
    for handler in (*config_logger.handlers, *getLogger().handlers):
        if _REDACT_FILTER not in handler.filters:
            handler.addFilter(_REDACT_FILTER)

# ─── 日志格式 ───
formatter = ColoredFormatter(
    "%(log_color)s%(levelname)-8s%(reset)s %(blue)s%(message)s",
    log_colors={
        "DEBUG": "cyan",
        "INFO": "green",
        "WARNING": "yellow",
        "ERROR": "red",
        "CRITICAL": "bold_red",
    },
)

config_logger = getLogger("fastapi")
config_logger.handlers.clear()
console_handler = StreamHandler()
console_handler.setFormatter(formatter)
config_logger.setLevel(DEBUG)
config_logger.addHandler(console_handler)
# propagate=False 本身是对的（否则同一条会经 root 再打一遍），但配上下面的
# basicConfig(filename=...) 之后，ametrine.log 只挂在 root 上，
# 这个 logger 的日志就永远进不了文件 —— 出问题时没有任何事后可言。
# 所以显式再挂一个文件 handler，控制台与文件两边都留痕。
config_logger.propagate = False

basicConfig(
    filename=LOG_FILE,
    level=INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
)

_file_handler = FileHandler(LOG_FILE, encoding="utf-8")
_file_handler.setLevel(INFO)
_file_handler.setFormatter(
    Formatter("%(asctime)s - %(levelname)-8s - %(message)s")
)
config_logger.addHandler(_file_handler)
_secure_file(LOG_FILE)
_install_redaction_filters()


# ─── 配置项 → 标签映射 ───
# 每个 LoggerTag 对应的配置 alias 列表
_TAG_CONFIG_MAP = {
    LoggerTag.project: [
        "ENV_PATH",
    ],
    LoggerTag.auth: [
        "ALGORITHM",
        "SECRET_KEY",
        "ACCESS_TOKEN_EXPIRE_MINUTES",
    ],
    LoggerTag.model: [
        "XINFERENCE_MAIN_ADDR",
        "XINFERENCE_LLM_MODEL_ID",
        "XINFERENCE_EMBEDDING_MODEL_ID",
        "EMBEDDING_DIMENSION",
        "XINFERENCE_RERANK_MODEL_ID",
        "TOKENIZER_ADDR",
    ],
    LoggerTag.vector: [
        "MILVUS_HOST",
        "MILVUS_PORT",
        "MILVUS_METRIC_TYPE",
        "MILVUS_INDEX_TYPE",
        "MILVUS_INDEX_NLIST",
        "REDIS_HOST",
        "REDIS_PORT",
        "REDIS_DB",
        "REDIS_PASSWORD",
        "DOC_ADDR",
        "K",
        "P",
        "MIN_RELEVANCE_SCORE",
        "CHUNK_SIZE",
        "CHUNK_OVERLAP",
        "MAX_MODEL_LEN",
    ],
    LoggerTag.relation: [
        "POSTGRE_ADDR",
        "POSTGRE_LOG",
    ],
    LoggerTag.preprocess: [
        "SEMANTIC_SPLITTER",
        "OCR_AGENT",
    ],
    LoggerTag.agent: [
        "AGENT_SHELL_ENABLED",
    ],
    LoggerTag.performance: [
        "SEMAPHORE",
    ],
    LoggerTag.network: [
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "NO_PROXY",
    ],
}


# ─── 请求日志装饰器 ───
# DTO 字段名里出现这些词就打成 ****：pydantic 模型不该决定日志的泄密面。
_SENSITIVE_ARG_KEYS = {
    "password",
    "passwd",
    "secret",
    "secret_key",
    "token",
    "access_token",
    "api_key",
    "authorization",
    "postgre_addr",
}
# 单个参数的上限。正文长是合理的，无限长不是 —— 一条 40 万字的 prompt 会把日志文件吃掉。
_LOG_ARG_MAX = 1500


def log(text: str, log_args: bool = True):
    def decorator(f):
        is_async = inspect.iscoroutinefunction(f)

        def format_arg_value(arg) -> str:
            """参数只打「请求 DTO」，其余一律只留类型名。

            原来这里对任何带 `__dict__` 的参数都做 `vars()` 展开，而路由的参数里
            除了 DTO 还有 **ORM 行、Redis 客户端、AsyncSession、模型句柄**。
            实测后果写在 `ametrine.log` 里：**4 条真实的 bcrypt 口令哈希**（`$2b$12$…`）
            和 63 处 Redis `ConnectionPool` 内部结构 —— 只要任何一次请求失败，
            `@log` 就会把当前用户的整行 ORM 一起打出来。口令哈希进了日志文件，
            和明文写进去只差一次离线破解。
            """
            if arg is None:
                return "None"
            if isinstance(arg, BaseModel):
                data = {
                    k: "****" if str(k).lower() in _SENSITIVE_ARG_KEYS else v
                    for k, v in arg.model_dump().items()
                }
                return f"{type(arg).__name__}({data})"[:_LOG_ARG_MAX]
            if isinstance(arg, (str, int, float, bool)):
                return repr(arg)[:_LOG_ARG_MAX]
            return f"<{type(arg).__name__}>"

        def format_args(args: tuple, kwargs: dict) -> str:
            try:
                arg_names = inspect.getfullargspec(f).args
            except Exception:
                arg_names = []

            args_info = []
            for i, arg in enumerate(args):
                name = arg_names[i] if i < len(arg_names) else f"arg{i}"
                args_info.append(f"    {name}: {format_arg_value(arg)}")
            for k, v in kwargs.items():
                args_info.append(f"    {k}: {format_arg_value(v)}")

            return "\n" + "\n".join(args_info) if args_info else "No params"

        def log_execution(
            start: datetime,
            success: bool = True,
            error: Exception = None,
            args: tuple = (),
            kwargs: dict = {},
        ):
            duration = (datetime.now(timezone.utc) - start).total_seconds()
            base_msg = f"{text}\n ⏳Time: {duration:.3f}s"

            if log_args:
                args_info = f"\n Params: {format_args(args, kwargs)}"
                base_msg += args_info

            if success:
                config_logger.debug(f"{base_msg}")
            else:
                config_logger.error(
                    f"💥 {base_msg}\n ❗Error: {type(error).__name__}: {str(error)}",
                    exc_info=bool(error),
                )

        @wraps(f)
        async def async_wrapper(*args, **kwargs):
            start = datetime.now(timezone.utc)
            try:
                result = await f(*args, **kwargs)
                log_execution(start, args=args, kwargs=kwargs)
                return result
            except Exception as e:
                log_execution(start, success=False, error=e, args=args, kwargs=kwargs)
                raise

        @wraps(f)
        def sync_wrapper(*args, **kwargs):
            start = datetime.now(timezone.utc)
            try:
                result = f(*args, **kwargs)
                log_execution(start, args=args, kwargs=kwargs)
                return result
            except Exception as e:
                log_execution(start, success=False, error=e, args=args, kwargs=kwargs)
                raise

        return async_wrapper if is_async else sync_wrapper

    return decorator


def _mask_url_credentials(value: str) -> str:
    """把连接串里的口令换成 ****，保留用户与主机端口便于诊断。

    原来的写法是 `value.replace("://", "://****@")`，实测启动日志里打出来的是
    `postgresql+asyncpg://****@postgres:preview@localhost:5432/ametrine` ——
    星号只是插在了 scheme 后面，真口令 `preview` 一个字都没遮，
    而这条日志会落进 ametrine.log（OWASP Logging Cheat Sheet 明确禁止记口令）。
    """
    if "://" not in value:
        return value
    scheme, _, remainder = value.partition("://")
    credentials, has_at, host = remainder.rpartition("@")
    if not has_at:
        return value
    user, _, _password = credentials.partition(":")
    return f"{scheme}://{user}:****@{host}"


# ─── 启动配置打印 ───
def log_config():
    """从 Settings 实例自动读取所有配置并分组打印"""
    _install_redaction_filters()
    # 绝对路径：这一行原来打的是 `abspath("./")/.env`，于是「日志里说它读了哪个 .env」
    # 会随启动目录变化，排查时反而误导（本机曾因此在前端目录里看到一份 .env 字样）。
    env_path = ENV_FILE
    config_logger.critical(f"[{LoggerTag.project.value}]-[ENV_PATH]: {env_path}")

    # Settings 字段名 → alias 的映射
    field_aliases = {
        field_name: field.alias for field_name, field in settings.model_fields.items()
    }

    for tag, aliases in _TAG_CONFIG_MAP.items():
        for alias in aliases:
            # 从 settings 取值
            value = getattr(settings, alias.lower(), None)
            # 敏感信息脱敏
            if alias in ("SECRET_KEY", "REDIS_PASSWORD"):
                display_value = f"{str(value)[:4]}****" if value else "None"
            elif alias == "POSTGRE_ADDR":
                # 数据库连接串隐藏密码
                display_value = _mask_url_credentials(str(value)) if value else "None"
            else:
                display_value = value
            config_logger.critical(f"[{tag.value}]-[{alias}]: {display_value}")
