from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field

from src.user.preferences import MemoryInjectionPreferences


class RememberIn(BaseModel):
    text: str = Field(..., min_length=1, max_length=4000)
    memory_type: Optional[str] = Field(None, max_length=24)
    space: Optional[str] = Field(None, max_length=64)
    title: str = Field("", max_length=200)
    summary: str = Field("", max_length=500)
    pinned: bool = False
    source_kind: str = Field("explicit", max_length=24)
    source_id: Optional[str] = Field(None, max_length=160)
    quote: Optional[str] = Field(None, max_length=1000)


class ItemUpdateIn(BaseModel):
    text: Optional[str] = Field(None, min_length=1, max_length=4000)
    title: Optional[str] = Field(None, max_length=200)
    summary: Optional[str] = Field(None, max_length=500)
    memory_type: Optional[str] = Field(None, max_length=24)
    space: Optional[str] = Field(None, max_length=64)
    importance: Optional[float] = Field(None, ge=0, le=1)
    pinned: Optional[bool] = None
    certified: Optional[bool] = None
    status: Optional[str] = Field(None, max_length=24)
    conflict_note: Optional[str] = Field(None, max_length=500)


class CandidateAcceptIn(BaseModel):
    text: Optional[str] = Field(None, min_length=1, max_length=4000)


class ConflictResolveIn(BaseModel):
    action: Literal["keep_item", "keep_new", "keep_old", "keep_both", "reject_all"]
    note: str = Field("", max_length=500)


class FeedbackIn(BaseModel):
    signal: Literal["helpful", "stale", "wrong", "corrected"]
    note: str = Field("", max_length=500)
    source_kind: str = Field("", max_length=24)
    source_id: str = Field("", max_length=160)


class MemorySettingsIn(BaseModel):
    auto_maintenance: bool = True
    auto_accept_hours: int = Field(72, ge=0, le=720)
    llm_extraction: bool = True
    daily_llm_limit: int = Field(20, ge=0, le=1000)
    injection: MemoryInjectionPreferences = Field(default_factory=MemoryInjectionPreferences)


class CommandIn(BaseModel):
    text: str = Field(..., min_length=1, max_length=4000)
    source_kind: str = Field("explicit", max_length=24)
    source_id: str = Field("", max_length=160)
    conversation_id: Optional[str] = Field(None, max_length=64)
    message_id: Optional[str] = Field(None, max_length=64)


class MemoryImportIn(BaseModel):
    data: dict
    dry_run: bool = True


class MemoryEraseIn(BaseModel):
    confirm: bool = False
    reason: str = Field("", max_length=200)
