"""离线授权包 / 同步操作 / 文档 / 冲突处理的请求模型。"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

from .authz import (
    ALLOWED_OFFLINE_SCOPES,
    DEFAULT_OFFLINE_TTL_SECONDS,
    MAX_OFFLINE_TTL_SECONDS,
)


class OfflinePackCreateIn(BaseModel):
    ttl_seconds: int = Field(
        DEFAULT_OFFLINE_TTL_SECONDS, ge=1, le=MAX_OFFLINE_TTL_SECONDS
    )
    scopes: list[str] = Field(
        default_factory=lambda: list(ALLOWED_OFFLINE_SCOPES),
        min_length=1,
        max_length=2,
    )
    device_id: Optional[str] = Field(None, max_length=64)
    include_snapshot: bool = True
    meta: dict[str, Any] = Field(default_factory=dict)


class OfflineDocIn(BaseModel):
    title: str = Field("", max_length=200)
    body: str = Field("", max_length=200_000)
    tags: list[str] = Field(default_factory=list, max_length=32)


class OfflineOpIn(BaseModel):
    op_id: str = Field(..., min_length=1, max_length=64)
    doc_id: str = Field(..., min_length=1, max_length=64)
    replica_id: str = Field("web", min_length=1, max_length=64)
    kind: Literal["create", "set"] = "set"
    field: Optional[Literal["title", "body", "tags"]] = None
    value: Any = None
    base_op_id: Optional[str] = Field(None, max_length=64)
    clock: Optional[int] = Field(None, ge=0)
    client_at: Optional[datetime] = None


class OfflineSyncIn(BaseModel):
    pack: str = Field(..., min_length=1, max_length=8192)
    ops: list[OfflineOpIn] = Field(default_factory=list, max_length=500)


class ConflictResolveIn(BaseModel):
    action: Literal["keep_current", "apply_offline"]
