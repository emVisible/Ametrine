"""移动端受限 API 的请求体 DTO。"""

from __future__ import annotations

import re
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator


class PairIn(BaseModel):
    code: str = Field(..., min_length=1, max_length=32)
    device_name: Optional[str] = Field(None, max_length=80)


class PairingCodeIn(BaseModel):
    base_url: Optional[str] = Field(None, max_length=1024)


class MobileTaskCreateIn(BaseModel):
    """移动端快速派发：只开放目标与安全默认项；危险字段由服务端固定/拒绝。"""

    model_config = ConfigDict(extra="forbid")

    goal: str = Field(..., min_length=1, max_length=20000)
    request_id: str = Field(..., min_length=8, max_length=128)
    title: Optional[str] = Field(None, max_length=200)
    project_id: Optional[str] = Field(None, max_length=64)
    acceptance: list[str] = Field(default_factory=list, max_length=20)
    deliverable_preset: Optional[str] = Field(None, max_length=32)
    approval_policy: Literal["standard", "strict"] = "standard"
    memory_event_ids: list[str] = Field(default_factory=list, max_length=6)
    # 派发目标白名单：默认继续项目主会话；移动端不开放 worktree 创建
    dispatch_mode: Literal["auto", "existing_session", "new_session"] = "auto"
    session_id: Optional[str] = Field(None, max_length=64)

    @field_validator("memory_event_ids")
    @classmethod
    def _memory_event_ids_valid(cls, value: list[str]) -> list[str]:
        out: list[str] = []
        seen: set[str] = set()
        for raw in value:
            event_id = (raw or "").strip()
            if not re.fullmatch(r"ev-\d{6}", event_id):
                raise ValueError("memory_event_ids 只接受 ev-XXXXXX")
            if event_id not in seen:
                seen.add(event_id)
                out.append(event_id)
        return out

    @field_validator("goal")
    @classmethod
    def _goal_nonblank(cls, value: str) -> str:
        if not (value or "").strip():
            raise ValueError("目标不能为空")
        return value

    @field_validator("request_id")
    @classmethod
    def _request_id_trimmed(cls, value: str) -> str:
        trimmed = (value or "").strip()
        if len(trimmed) < 8:
            raise ValueError("request_id 至少 8 个字符")
        return trimmed


class PushSubscriptionIn(BaseModel):
    endpoint: str = Field(..., min_length=1, max_length=1024)
    p256dh: str = Field(..., min_length=1, max_length=255)
    auth: str = Field(..., min_length=1, max_length=255)
    locale: str = Field("zh-CN", max_length=8)


class PushUnsubscribeIn(BaseModel):
    endpoint: str = Field(..., min_length=1, max_length=1024)


EXPO_TOKEN_PATTERN = r"^(ExponentPushToken|ExpoPushToken)\[[^\]\s]{1,200}\]$"


class NativePushTokenIn(BaseModel):
    provider: Literal["expo"] = "expo"
    token: str = Field(..., min_length=8, max_length=255)
    platform: Literal["ios", "android"]
    locale: str = Field("zh-CN", max_length=8)

    @field_validator("token")
    @classmethod
    def _token(cls, value: str) -> str:
        token = (value or "").strip()
        import re  # noqa: PLC0415

        if not re.match(EXPO_TOKEN_PATTERN, token):
            raise ValueError("token 必须是 Expo push token（ExponentPushToken[...] 或 ExpoPushToken[...]）")
        return token


class NativePushTokenDeleteIn(BaseModel):
    token: str = Field(..., min_length=8, max_length=255)


class MobileProjectMessageIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(..., min_length=1, max_length=8000)
    session_id: Optional[str] = Field(None, max_length=64)
