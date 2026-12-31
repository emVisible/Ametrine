"""跨租户共享合同请求模型。"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field


class ShareContractCreateIn(BaseModel):
    grantee_tenant_id: int = Field(..., ge=1)
    resource_type: Literal["database", "artifact", "project", "agent_task", "memory"] = "database"
    resource_id: str = Field(..., min_length=1, max_length=128)
    mode: Literal["trusted_local_node", "e2ee_space"] = "trusted_local_node"
    scopes: list[str] = Field(default_factory=lambda: ["read"], min_length=1, max_length=2)
    wrapped_key: Optional[str] = Field(None, max_length=16384)
    expires_at: Optional[datetime] = None
    meta: dict[str, Any] = Field(default_factory=dict)


class ShareContractRevokeIn(BaseModel):
    reason: str = Field("", max_length=500)


class ShareKeyRotateIn(BaseModel):
    wrapped_key: Optional[str] = Field(None, max_length=16384)


class ShareCiphertextIn(BaseModel):
    ciphertext: str = Field(..., min_length=1, max_length=2_000_000)


class ShareCapabilityIn(BaseModel):
    ttl_seconds: int = Field(900, ge=1, le=3600)
    device_id: Optional[str] = Field(None, max_length=64)
    scopes: Optional[list[str]] = Field(None, min_length=1, max_length=2)


class ShareNoteCreateIn(BaseModel):
    kind: Literal["comment", "suggestion"] = "comment"
    body: str = Field(..., min_length=1, max_length=2000)


class ShareNoteResolveIn(BaseModel):
    decision: Literal["accepted", "declined"]


class ShareProposalCreateIn(BaseModel):
    kind: Literal["decision", "constraint", "open_loop", "next_step", "note"]
    text: str = Field(..., min_length=1, max_length=2000)


class ShareProposalResolveIn(BaseModel):
    decision: Literal["accepted", "declined"]


class ShareDisputeCreateIn(BaseModel):
    kind: Literal[
        "scope_violation",
        "deliverable_quality",
        "evidence_discrepancy",
        "timeline",
        "other",
    ] = "other"
    body: str = Field(..., min_length=1, max_length=2000)
    requested_remedy: str = Field("", max_length=1000)


class ShareDisputeEntryCreateIn(BaseModel):
    kind: Literal["statement", "evidence"] = "statement"
    body: str = Field(..., min_length=1, max_length=2000)


class ShareDisputeResolveIn(BaseModel):
    decision: Literal["upheld", "rejected", "settled"]
    note: str = Field(..., min_length=1, max_length=2000)


class ShareTaskInputIn(BaseModel):
    text: str = Field(..., min_length=1, max_length=4000)
    request_id: Optional[str] = Field(None, min_length=1, max_length=85)
