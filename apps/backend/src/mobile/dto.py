"""移动端受限 API 的请求体 DTO。"""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field


class PairIn(BaseModel):
    code: str = Field(..., min_length=1, max_length=32)
    device_name: Optional[str] = Field(None, max_length=80)


class PushSubscriptionIn(BaseModel):
    endpoint: str = Field(..., min_length=1, max_length=1024)
    p256dh: str = Field(..., min_length=1, max_length=255)
    auth: str = Field(..., min_length=1, max_length=255)
    locale: str = Field("zh-CN", max_length=8)


class PushUnsubscribeIn(BaseModel):
    endpoint: str = Field(..., min_length=1, max_length=1024)
