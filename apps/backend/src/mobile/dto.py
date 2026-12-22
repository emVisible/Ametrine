"""移动端受限 API 的请求体 DTO。"""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator


class PairIn(BaseModel):
    code: str = Field(..., min_length=1, max_length=32)
    device_name: Optional[str] = Field(None, max_length=80)


class PairingCodeIn(BaseModel):
    base_url: Optional[str] = Field(None, max_length=1024)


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
