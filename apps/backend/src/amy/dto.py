from __future__ import annotations

from pydantic import BaseModel, Field

from .soul import SOUL_MAX_CHARS, SOUL_NOTE_MAX_CHARS


class SoulPreviewIn(BaseModel):
    content: str = Field(..., min_length=1, max_length=SOUL_MAX_CHARS)


class SoulVersionIn(BaseModel):
    content: str = Field(..., min_length=1, max_length=SOUL_MAX_CHARS)
    note: str = Field("", max_length=SOUL_NOTE_MAX_CHARS)
    base_version: str = Field(..., min_length=1, max_length=32)


class SoulRollbackIn(BaseModel):
    version: str = Field(..., min_length=1, max_length=32)
    base_version: str = Field(..., min_length=1, max_length=32)
    note: str = Field("", max_length=SOUL_NOTE_MAX_CHARS)
