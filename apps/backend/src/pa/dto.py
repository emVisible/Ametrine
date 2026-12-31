from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, model_validator

TASK_STAGES = (
    "queued",
    "working",
    "needs_you",
    "blocked",
    "failed",
    "interrupted",
    "review_ready",
    "done",
    "cancelled",
)
REPORT_STATES = ("progress", "waiting", "ready", "blocked", "failed", "dropped")
ATTENTION_KINDS = (
    "question",
    "approval",
    "review",
    "blocked",
    "failed",
    "proactive_candidate",
)
CONTROL_ACTIONS = ("start", "continue", "retry", "stop", "steer", "done")


class TaskNetworkIn(BaseModel):
    mode: Literal["off", "allowlist", "full"] = "off"
    hosts: list[str] = Field(default_factory=list, max_length=100)


class TaskSpecIn(BaseModel):
    title: Optional[str] = Field(None, max_length=200)
    goal: str = Field(..., min_length=1, max_length=20000)
    acceptance: list[str] = Field(default_factory=list, max_length=40)
    origin: dict[str, Any] = Field(default_factory=dict)
    project_ref: dict[str, Any] = Field(default_factory=dict)
    context_refs: list[dict[str, Any]] = Field(default_factory=list, max_length=20)
    capability_profile: Literal["full"] = "full"
    model_binding: Literal["build"] = "build"
    network: Optional[TaskNetworkIn] = None
    budget: dict[str, Any] = Field(default_factory=dict)
    approval_policy: Literal["standard", "strict"] = "standard"
    proactive: Optional[dict[str, Any]] = None
    deliverable_preset: Optional[str] = Field(None, max_length=32)
    # Unified dispatch: deep research is a task profile, not a chat intent mode.
    task_profile: Literal["standard", "deep_research"] = "standard"
    dispatch_mode: Literal["auto", "existing_session", "new_session", "new_worktree"] = "auto"
    session_id: Optional[str] = Field(None, max_length=64)
    # 用户模板：template_id 从模板表/内置模板解析；template 允许客户端传只读快照。
    template_id: Optional[str] = Field(None, max_length=64)
    template: Optional[dict[str, Any]] = None

    @model_validator(mode="after")
    def _defaults(self):
        if not (self.title or "").strip():
            line = next(
                (part.strip() for part in self.goal.splitlines() if part.strip()), "任务"
            )
            self.title = (" ".join(line.split()))[:60]
        self.acceptance = [
            str(item).strip() for item in self.acceptance if str(item).strip()
        ]
        return self


class TaskTemplateIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    instructions: str = Field("", max_length=20000)
    acceptance: list[str] = Field(default_factory=list, max_length=40)
    default_dispatch_mode: Literal["auto", "existing_session", "new_session", "new_worktree"] = "auto"
    deliverable_preset: Optional[str] = Field(None, max_length=32)


class TaskTemplatePatchIn(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=120)
    instructions: Optional[str] = Field(None, max_length=20000)
    acceptance: Optional[list[str]] = Field(None, max_length=40)
    default_dispatch_mode: Optional[
        Literal["auto", "existing_session", "new_session", "new_worktree"]
    ] = None
    deliverable_preset: Optional[str] = Field(None, max_length=32)


class ProjectEntryIn(BaseModel):
    kind: Literal["note", "decision", "constraint", "open_loop", "next_step"]
    text: str = Field(..., min_length=1, max_length=4000)
    status: Literal["applied", "candidate"] = "applied"


class ProjectResolveIn(BaseModel):
    text: Optional[str] = Field(None, max_length=4000)


class ProjectReviewIn(BaseModel):
    period: Optional[str] = Field(None, max_length=80)


class ProjectMemoryPromoteIn(BaseModel):
    confirm: bool = False
    memory_type: Optional[str] = Field(None, max_length=24)


class ProjectBriefSettingsIn(BaseModel):
    enabled: bool


class ProjectMessageIn(BaseModel):
    text: str = Field(..., min_length=1, max_length=8000)
    session_id: Optional[str] = Field(None, max_length=64)
    mode: Literal["queue", "steer"] = "queue"


class TaskControlIn(BaseModel):
    action: Literal["start", "continue", "retry", "stop", "steer", "done"]
    text: Optional[str] = Field(None, max_length=20000)
    request_id: Optional[str] = Field(None, max_length=128)
    meta: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _steer_needs_text(self):
        if self.action == "steer" and not (self.text or "").strip():
            raise ValueError("steer 需要 text")
        return self


class TaskInputIn(BaseModel):
    text: str = Field(..., min_length=1, max_length=20000)
    kind: str = Field("message", max_length=16)
    request_id: Optional[str] = Field(None, max_length=128)


class TaskReportIn(BaseModel):
    task_id: Optional[str] = Field(None, max_length=64)
    state: Literal["progress", "waiting", "ready", "blocked", "failed", "dropped"]
    summary: str = Field("", max_length=20000)
    evidence: dict[str, Any] = Field(default_factory=dict)
    attention_id: Optional[str] = Field(None, max_length=64)
    usage: dict[str, Any] = Field(default_factory=dict)
    next_action: Optional[str] = Field(None, max_length=2000)


class AttentionToolIn(BaseModel):
    task_id: Optional[str] = Field(None, max_length=64)
    kind: Literal[
        "question",
        "approval",
        "review",
        "blocked",
        "failed",
        "proactive_candidate",
    ] = "question"
    human_action: str = Field(..., min_length=1, max_length=2000)
    details: dict[str, Any] = Field(default_factory=dict)
    options: list[Any] = Field(default_factory=list, max_length=20)
    reply_to: Optional[str] = Field(None, max_length=255)
    expires_at: Optional[datetime] = None


class AttentionRespondIn(BaseModel):
    response: Optional[dict[str, Any]] = None
    answers: Optional[list[dict[str, Any]]] = None
    answer: Optional[str] = Field(None, max_length=4000)
    option: Optional[str] = Field(None, max_length=200)
    outcome: Optional[str] = Field(None, max_length=32)


class ContextReadIn(BaseModel):
    task_id: Optional[str] = Field(None, max_length=64)
    offset: int = Field(0, ge=0)
    limit: int = Field(4000, ge=1, le=20000)


class EvidenceIn(BaseModel):
    task_id: Optional[str] = Field(None, max_length=64)
    kind: str = Field("note", max_length=32)
    ref: Optional[str] = Field(None, max_length=1024)
    hash: Optional[str] = Field(None, max_length=64)
    summary: Optional[str] = Field(None, max_length=4000)
    meta: dict[str, Any] = Field(default_factory=dict)


class SourceIn(BaseModel):
    kind: Literal["file", "local"] = "file"
    title: str = Field("", max_length=200)
    config: dict[str, Any] = Field(default_factory=dict)


class PolicyIn(BaseModel):
    allowed: dict[str, Any] = Field(default_factory=dict)
    rules: list[dict[str, Any]] = Field(default_factory=list, max_length=50)
    accept_mode: Literal["observe", "auto"] = "observe"
    note: str = Field("", max_length=200)
    base_revision: Optional[int] = None
    confirm: bool = False


class AmyProposeIn(BaseModel):
    message: str = Field(..., min_length=1, max_length=20000)
    project_id: Optional[str] = Field(None, max_length=64)
    title: Optional[str] = Field(None, max_length=200)
    # Task template selected at dispatch time (deep research is a template, not a chat mode).
    task_profile: Literal["standard", "deep_research"] = "standard"
    template_id: Optional[str] = Field(None, max_length=64)


class PromptVersionIn(BaseModel):
    scope: str = Field("default", max_length=120)
    content: Any
    note: str = Field("", max_length=200)
    base_revision: Optional[int] = None
    make_default: bool = True


class PromptRollbackIn(BaseModel):
    scope: str = Field("default", max_length=120)
    version: int = Field(..., ge=1)
    note: str = Field("", max_length=200)


class PromptPreviewIn(BaseModel):
    scope: str = Field("default", max_length=120)
    content: Optional[Any] = None
    version: Optional[int] = Field(None, ge=1)


class AmyMemoryIn(BaseModel):
    text: str = Field(..., min_length=1, max_length=4000)
    why: str = Field("", max_length=500)
    confirm: bool = False


class ProjectPrimarySessionIn(BaseModel):
    session_id: str = Field(..., min_length=1, max_length=64)


class UnderstandingCreateIn(BaseModel):
    kind: Literal[
        "architecture",
        "invariant",
        "command",
        "domain_rule",
        "gotcha",
        "failed_attempt",
        "root_cause",
        "pattern",
    ]
    text: str = Field(..., min_length=1, max_length=600)
    scope: dict[str, Any] = Field(default_factory=dict)
    evidence: list[dict[str, Any]] = Field(..., min_length=1, max_length=8)
    verification: Optional[Literal["evidenced", "verified"]] = "evidenced"


class UnderstandingSupersedeIn(BaseModel):
    text: Optional[str] = Field(None, min_length=1, max_length=600)
    kind: Optional[
        Literal[
            "architecture",
            "invariant",
            "command",
            "domain_rule",
            "gotcha",
            "failed_attempt",
            "root_cause",
            "pattern",
        ]
    ] = None
    scope: Optional[dict[str, Any]] = None
    evidence: Optional[list[dict[str, Any]]] = Field(None, min_length=1, max_length=8)
    verification: Optional[Literal["evidenced", "verified"]] = None


class UnderstandingReasonIn(BaseModel):
    reason: Optional[str] = Field(None, max_length=200)
