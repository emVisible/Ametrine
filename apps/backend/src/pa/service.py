"""PA 任务服务兼容 facade：实现按变化原因拆在 work_items / dispatch / attention / reports。

对外保持 ``PaTaskService`` 这一导入路径与全部方法不变；helper/常量继续从
service 模块 re-export，避免调用方和既有测试改 import。
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from .common import (  # noqa: F401
    TERMINAL_STAGES,
    DEFAULT_TASK_ACCEPTANCE,
    DEFAULT_PA_WORKER_SLOTS,
    DEFAULT_EFFECT_BACKOFF_SECONDS,
    RETRYABLE_HTTP,
    _now,
    _iso,
    resolve_active_task,
    _env_int,
    worker_slots,
    effect_backoff_seconds,
    is_retryable_error,
    _uuid,
    _clean_lines,
    _normalize_task_network,
    _task_prompt,
    render_prompt_content,
    serialize_prompt_version,
    serialize_task_event,
    serialize_input,
    serialize_report,
    serialize_attention,
    serialize_evidence,
    serialize_effect,
    serialize_notification,
)
from .attention import AttentionMixin
from .dispatch import DispatchMixin
from .reports import ReportsMixin
from .work_items import WorkItemsMixin


class PaTaskService(WorkItemsMixin, DispatchMixin, AttentionMixin, ReportsMixin):
    def __init__(self, relation_db: AsyncSession):
        self.db = relation_db


def get_pa_service(relation_db: AsyncSession) -> PaTaskService:
    return PaTaskService(relation_db)
