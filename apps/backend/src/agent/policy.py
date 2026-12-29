"""Agent 能力策略：机制（dsh 完整 preset）与政策（配置开关）分离。

策略只决定“用什么模式、允许哪些工具组、权限/审批/预算”，不复制或裁剪 dsh
preset；变更后重置空闲 Build runtime，让下一轮用新 overlay。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from src.middleware.logger import config_logger
from src.models import AgentSetting, User

AgentMode = Literal["agent", "chat"]
PermissionMode = Literal["read-only", "workspace-write", "danger-full-access"]
ApprovalPolicy = Literal["ask", "never"]
FallbackPolicy = Literal["chat_degraded", "error"]

PERMISSION_RANK: dict[str, int] = {
    "read-only": 0,
    "workspace-write": 1,
    "danger-full-access": 2,
}

# 以已安装 dsh 0.4.0-rc.1 standard preset 的插件行为准；升级后缺行会由 overlay
# fail-closed 暴露并在此更新映射。未映射的新插件默认保持启用（完整能力语义）。
TOOL_GROUP_ROWS: dict[str, tuple[str, ...]] = {
    "web": ("tool-web",),
    "filesystem": ("tool-fs", "tool-fs-search"),
    "shell": ("tool-bash", "tool-pwsh"),
    "jobs_schedule": ("tool-jobs", "tool-schedule"),
    "skills_plugins": (
        "skill-filesystem",
        "tool-skill",
        "tool-cordis",
        "tool-plugin-manager",
        "tool-plugin-market",
    ),
    "planning_goals": (
        "planning",
        "tool-todo",
        "tool-goal",
        "tool-subagent-control",
        "tool-subagent",
        "tool-subagent-fork",
    ),
    "interaction": ("tool-ask-user",),
    "documents": ("tool-document", "present"),
    "ametrine": ("ametrine-context", "ametrine-kb", "ametrine-project", "ametrine-pa-task"),
}
BUNDLE_TOOL_GROUP = "ametrine"
BUNDLE_TOOL_IDS: tuple[str, ...] = TOOL_GROUP_ROWS[BUNDLE_TOOL_GROUP]
TOOL_GROUP_IDS: tuple[str, ...] = tuple(TOOL_GROUP_ROWS)


class ToolGroupPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = True


def default_tool_groups() -> dict[str, ToolGroupPolicy]:
    return {group: ToolGroupPolicy() for group in TOOL_GROUP_IDS}


class AgentBudgets(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_brief_chars: int = Field(default=3000, ge=200, le=12000)
    max_injection_chars: int = Field(default=12000, ge=200, le=50000)
    max_turns: int = Field(default=12, ge=1, le=100)
    turn_timeout_seconds: int = Field(default=900, ge=30, le=21600)


class AgentPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: AgentMode = "agent"
    tool_groups: dict[str, ToolGroupPolicy] = Field(default_factory=default_tool_groups)
    permission: PermissionMode = "workspace-write"
    max_permission: PermissionMode = "workspace-write"
    approval_policy: ApprovalPolicy = "ask"
    model_role: Literal["build"] = "build"
    budgets: AgentBudgets = Field(default_factory=AgentBudgets)
    fallback_on_unavailable: FallbackPolicy = "chat_degraded"
    allow_user_mode_switch: bool = True

    @field_validator("tool_groups")
    @classmethod
    def _normalize_tool_groups(
        cls, value: dict[str, ToolGroupPolicy]
    ) -> dict[str, ToolGroupPolicy]:
        unknown = set(value) - set(TOOL_GROUP_ROWS)
        if unknown:
            raise ValueError(f"未知工具组：{', '.join(sorted(unknown))}")
        merged = default_tool_groups()
        merged.update(value)
        return merged

    @model_validator(mode="after")
    def _check_permission_cap(self) -> "AgentPolicy":
        if PERMISSION_RANK[self.permission] > PERMISSION_RANK[self.max_permission]:
            raise ValueError("permission 不能高于 max_permission 上限")
        return self


class AgentPolicyPatch(BaseModel):
    """管理员更新策略：字段可省略；tool_groups 支持逐组局部更新。"""

    model_config = ConfigDict(extra="forbid")

    mode: AgentMode | None = None
    tool_groups: dict[str, ToolGroupPolicy] | None = None
    permission: PermissionMode | None = None
    max_permission: PermissionMode | None = None
    approval_policy: ApprovalPolicy | None = None
    model_role: Literal["build"] | None = None
    budgets: AgentBudgets | None = None
    fallback_on_unavailable: FallbackPolicy | None = None
    allow_user_mode_switch: bool | None = None

    @field_validator("tool_groups")
    @classmethod
    def _check_group_keys(
        cls, value: dict[str, ToolGroupPolicy] | None
    ) -> dict[str, ToolGroupPolicy] | None:
        if value is None:
            return value
        unknown = set(value) - set(TOOL_GROUP_ROWS)
        if unknown:
            raise ValueError(f"未知工具组：{', '.join(sorted(unknown))}")
        return value


def apply_policy_patch(current: AgentPolicy, patch: AgentPolicyPatch) -> AgentPolicy:
    data = current.model_dump()
    for field in patch.model_fields_set:
        value = getattr(patch, field)
        if value is None:
            continue
        if field == "tool_groups":
            groups = {g: dict(v) for g, v in data["tool_groups"].items()}
            for group, item in value.items():
                groups[group] = item.model_dump()
            data["tool_groups"] = groups
        elif field == "budgets":
            budgets = dict(data["budgets"])
            budgets.update(value.model_dump(exclude_unset=True))
            data["budgets"] = budgets
        else:
            data[field] = value
    return AgentPolicy.model_validate(data)


def preset_disabled_rows(policy: AgentPolicy) -> tuple[str, ...]:
    rows: list[str] = []
    for group, row_ids in TOOL_GROUP_ROWS.items():
        if group == BUNDLE_TOOL_GROUP:
            continue
        if not policy.tool_groups[group].enabled:
            rows.extend(row_ids)
    return tuple(rows)


def disabled_bundle_tools(policy: AgentPolicy) -> tuple[str, ...]:
    if policy.tool_groups[BUNDLE_TOOL_GROUP].enabled:
        return ()
    return BUNDLE_TOOL_IDS


def preset_policy_env(policy: AgentPolicy) -> dict[str, str]:
    """传给会话 runtime 的 bundle 策略环境（工具注册前过滤）。"""
    if policy.tool_groups[BUNDLE_TOOL_GROUP].enabled:
        return {}
    return {"AMETRINE_AGENT_BUNDLE_TOOLS_DISABLED": "1"}


@dataclass(frozen=True)
class ResolvedAgentPolicy:
    policy: AgentPolicy
    admin_policy: AgentPolicy
    mode_source: Literal["admin", "user"]


def user_agent_mode(user: Any) -> str | None:
    prefs = getattr(user, "preferences", None)
    if not isinstance(prefs, dict):
        return None
    section = prefs.get("agent")
    if not isinstance(section, dict):
        return None
    mode = section.get("mode")
    return mode if mode in ("agent", "chat") else None


async def load_admin_policy(db: AsyncSession) -> AgentPolicy:
    row = await db.get(AgentSetting, 1)
    if row is None or not isinstance(row.policy, dict) or not row.policy:
        return AgentPolicy()
    try:
        return AgentPolicy.model_validate(row.policy)
    except Exception as exc:  # noqa: BLE001 损坏策略回退安全默认
        config_logger.warning("invalid agent_setting policy, fallback to default: %s", exc)
        return AgentPolicy()


async def save_admin_policy(
    db: AsyncSession, *, actor: User, patch: AgentPolicyPatch
) -> AgentPolicy:
    current = await load_admin_policy(db)
    updated = apply_policy_patch(current, patch)
    row = await db.get(AgentSetting, 1)
    if row is None:
        row = AgentSetting(id=1, policy={})
        db.add(row)
    row.policy = updated.model_dump(mode="json")
    row.updated_by = actor.id
    await db.commit()
    await db.refresh(row)
    return updated


async def resolve_agent_policy(db: AsyncSession, user: Any) -> ResolvedAgentPolicy:
    admin = await load_admin_policy(db)
    stored = user_agent_mode(user)
    if admin.mode == "chat":
        mode: AgentMode = "chat"
        source: Literal["admin", "user"] = "admin"
    elif admin.allow_user_mode_switch and stored in ("agent", "chat"):
        mode = stored  # type: ignore[assignment]
        source = "user"
    else:
        mode = "agent"
        source = "admin"
    effective = admin.model_copy(update={"mode": mode})
    return ResolvedAgentPolicy(policy=effective, admin_policy=admin, mode_source=source)


def runtime_readiness_info() -> dict[str, Any]:
    """设置页展示用：build 模型绑定/dsh 是否就绪（不含路径与密钥）。"""
    try:
        from src.build import lock  # noqa: PLC0415
        from src.inference import bindings  # noqa: PLC0415

        runtime_present = lock.runtime_bin().exists()
        spec = bindings.current_spec("build")
        bound = spec is not None
        degraded, reason = (
            bindings.degraded_info("build", spec) if bound else (False, "")
        )
        if not bound:
            reason = "build 模型未绑定（请在模型推理中绑定 build 角色）"
        return {
            "runtime_present": bool(runtime_present),
            "build_bound": bool(bound),
            "build_degraded": bool(degraded),
            "reason": str(reason or ""),
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "runtime_present": False,
            "build_bound": False,
            "build_degraded": False,
            "reason": f"无法读取运行状态：{exc}",
        }


async def invalidate_agent_runtime_caches() -> int:
    """策略变化后回收空闲 runtime，下一次 turn 用新 overlay 重新启动。"""
    try:
        from src.build.dsh import get_supervisor  # noqa: PLC0415

        return await get_supervisor().reset_idle_runtimes()
    except Exception as exc:  # noqa: BLE001
        config_logger.warning("reset idle runtimes after policy change failed: %s", exc)
        return 0
