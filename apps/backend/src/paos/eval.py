"""PAOS 评测基线：确定性只读 scorecard（不调用模型、不写业务数据）。"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.capability.agents import (
    AGENT_ALLOWED_AUDIENCES,
    AGENT_ALLOWED_SCOPES,
    AGENT_DELEGATION_KIND,
)
from src.models import (
    BuildWorkspace,
    CapabilityGrant,
    Conversation,
    Message,
    MessageFeedback,
    PaTask,
    PersonalCharterVersion,
    PersonalMemoryFeedback,
    PersonalMemoryItem,
    ShareContract,
    User,
)
from src.pa.common import TERMINAL_STAGES
from src.pa.understanding_service import understanding_counts
from src.personal.service import PersonalService
from src.share.service import effective_status

EVAL_FORMAT = "ametrine.paos.eval.v1"
CONTRACT_STATUSES = ("pending", "active", "rejected", "revoked", "expired")
MEMORY_STATUSES = ("active", "candidate", "contested", "withheld", "archived", "retracted")
MEMORY_SIGNALS = ("helpful", "stale", "wrong", "corrected")
NEGATIVE_MEMORY_SIGNALS = frozenset({"stale", "wrong", "corrected"})
POLICY_STRICT_TYPES = ("artifact", "project", "agent_task")


def _empty_contract_bucket() -> dict[str, int]:
    return {"total": 0, **{status: 0 for status in CONTRACT_STATUSES}}


async def build_baseline(
    db: AsyncSession, user: User
) -> dict[str, Any]:
    personal_tid = await PersonalService(db).tenant_id(user)
    active_tid = int(getattr(user, "tenant_id", None) or personal_tid)

    # ── 个人实例 ─────────────────────────────────────────────────────
    verify = await PersonalService(db).verify(personal_tid)
    ledger_errors = list(verify.get("errors") or [])
    ledger_metrics = {
        "rows": int(verify.get("rows") or 0),
        "verdict": str(verify.get("verdict") or "ledger_ok"),
        "errors": len(ledger_errors),
    }

    memory_rows = (
        await db.execute(
            select(
                PersonalMemoryItem.id,
                PersonalMemoryItem.status,
                PersonalMemoryItem.trust_level,
                PersonalMemoryItem.tainted,
                PersonalMemoryItem.use_count,
                PersonalMemoryItem.cited_count,
            ).where(PersonalMemoryItem.tenant_id == int(personal_tid))
        )
    ).all()
    memory_by_status = {status: 0 for status in MEMORY_STATUSES}
    status_by_id: dict[str, str] = {}
    active_trusted = 0
    active_untrusted_tainted = 0
    untrusted_candidates = 0
    active_total = 0
    active_used = 0
    active_cited = 0
    for item_id, status, trust_level, tainted, use_count, cited_count in memory_rows:
        status_text = str(status or "candidate")
        status_by_id[str(item_id)] = status_text
        memory_by_status[status_text] = memory_by_status.get(status_text, 0) + 1
        risky = str(trust_level or "") != "trusted" or bool(tainted)
        if status_text == "active":
            active_total += 1
            if int(use_count or 0) > 0:
                active_used += 1
            if int(cited_count or 0) > 0:
                active_cited += 1
            if risky:
                active_untrusted_tainted += 1
            else:
                active_trusted += 1
        elif status_text == "candidate" and risky:
            untrusted_candidates += 1
    memory_metrics = {
        "total": len(memory_rows),
        "by_status": memory_by_status,
        "active_trusted": active_trusted,
        "active_untrusted_tainted": active_untrusted_tainted,
        "untrusted_candidates": untrusted_candidates,
    }

    charter_versions = int(
        await db.scalar(
            select(func.count())
            .select_from(PersonalCharterVersion)
            .where(PersonalCharterVersion.tenant_id == int(personal_tid))
        )
        or 0
    )
    latest_charter_revision = int(
        await db.scalar(
            select(func.max(PersonalCharterVersion.revision)).where(
                PersonalCharterVersion.tenant_id == int(personal_tid)
            )
        )
        or 0
    )
    charter_metrics = {
        "configured": charter_versions > 0,
        "revision": latest_charter_revision,
        "versions": charter_versions,
    }

    # ── 活动租户合约 ─────────────────────────────────────────────────
    contract_rows = (
        await db.execute(
            select(ShareContract).where(
                or_(
                    ShareContract.owner_tenant_id == int(active_tid),
                    ShareContract.grantee_tenant_id == int(active_tid),
                )
            )
        )
    ).scalars().all()
    owned = _empty_contract_bucket()
    received = _empty_contract_bucket()
    by_resource_type: dict[str, int] = {}
    policy_violations = 0
    now = datetime.now(timezone.utc)
    for row in contract_rows:
        status = effective_status(row, now)
        bucket = (
            owned
            if int(row.owner_tenant_id) == int(active_tid)
            else received
        )
        bucket["total"] += 1
        if status in bucket:
            bucket[status] += 1
        rtype = str(row.resource_type or "database")
        by_resource_type[rtype] = by_resource_type.get(rtype, 0) + 1
        scopes = list(row.scopes or [])
        if rtype in POLICY_STRICT_TYPES:
            if row.mode != "trusted_local_node" or scopes != ["read"]:
                policy_violations += 1
        elif rtype == "database":
            if row.mode == "e2ee_space" and "write" in scopes:
                policy_violations += 1
    contracts_metrics = {
        "owned": owned,
        "received": received,
        "by_resource_type": by_resource_type,
    }

    # ── Agent 委托 ───────────────────────────────────────────────────
    delegation_rows = (
        await db.execute(
            select(CapabilityGrant).where(
                CapabilityGrant.tenant_id == int(active_tid),
                CapabilityGrant.meta["kind"].astext == AGENT_DELEGATION_KIND,
            )
        )
    ).scalars().all()
    allowed_scopes = set(AGENT_ALLOWED_SCOPES)
    allowed_audiences = set(AGENT_ALLOWED_AUDIENCES)
    delegations = {"active": 0, "revoked": 0, "expired": 0, "invalid_active": 0}
    for grant in delegation_rows:
        if grant.revoked_at is not None:
            delegations["revoked"] += 1
            continue
        expires = grant.expires_at
        if expires is not None and expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        if expires is not None and expires <= now:
            delegations["expired"] += 1
            continue
        delegations["active"] += 1
        scopes = list(grant.scopes or [])
        invalid_scope = any(
            scope == "*" or scope not in allowed_scopes for scope in scopes
        )
        if invalid_scope or grant.audience not in allowed_audiences:
            delegations["invalid_active"] += 1

    # ── 任务 ─────────────────────────────────────────────────────────
    task_rows = (
        await db.execute(
            select(PaTask.stage).where(PaTask.tenant_id == int(active_tid))
        )
    ).scalars().all()
    by_stage: dict[str, int] = {}
    for stage in task_rows:
        key = str(stage or "queued")
        by_stage[key] = by_stage.get(key, 0) + 1
    tasks_metrics = {
        "total": len(task_rows),
        "done": by_stage.get("done", 0),
        "terminal": sum(
            count for stage, count in by_stage.items() if stage in TERMINAL_STAGES
        ),
        "by_stage": by_stage,
    }

    # ── 项目理解簇 ───────────────────────────────────────────────────
    workspaces = (
        await db.execute(
            select(BuildWorkspace).where(BuildWorkspace.tenant_id == int(active_tid))
        )
    ).scalars().all()
    understanding_totals = {
        "total": 0,
        "active": 0,
        "fresh": 0,
        "stale": 0,
        "candidate": 0,
        "superseded": 0,
        "retracted": 0,
        "active_no_evidence": 0,
        "workspaces": len(workspaces),
    }
    for workspace in workspaces:
        counts = await understanding_counts(db, workspace)
        for key in (
            "total",
            "active",
            "fresh",
            "stale",
            "candidate",
            "superseded",
            "retracted",
            "active_no_evidence",
        ):
            understanding_totals[key] += int(counts.get(key) or 0)
    active_understanding = understanding_totals["active"]
    understanding_totals["stale_rate"] = (
        round(understanding_totals["stale"] / active_understanding, 4)
        if active_understanding
        else 0.0
    )
    understanding_metrics = understanding_totals

    # ── 价值反馈闭环 ──────────────────────────────────────────────────
    assistant_total = int(
        await db.scalar(
            select(func.count())
            .select_from(Message)
            .join(Conversation, Conversation.id == Message.conversation_id)
            .where(
                Conversation.user_id == int(user.id),
                Message.role == "assistant",
            )
        )
        or 0
    )
    assistant_done = int(
        await db.scalar(
            select(func.count())
            .select_from(Message)
            .join(Conversation, Conversation.id == Message.conversation_id)
            .where(
                Conversation.user_id == int(user.id),
                Message.role == "assistant",
                Message.status == "done",
            )
        )
        or 0
    )
    answer_verdict_rows = (
        await db.execute(
            select(MessageFeedback.verdict, func.count())
            .select_from(MessageFeedback)
            .join(Message, Message.id == MessageFeedback.message_id)
            .join(Conversation, Conversation.id == Message.conversation_id)
            .where(
                Conversation.user_id == int(user.id),
                MessageFeedback.user_id == int(user.id),
            )
            .group_by(MessageFeedback.verdict)
        )
    ).all()
    answer_up = 0
    answer_down = 0
    for verdict, count in answer_verdict_rows:
        if verdict == "up":
            answer_up = int(count or 0)
        elif verdict == "down":
            answer_down = int(count or 0)
    answer_feedback_total = answer_up + answer_down

    memory_feedback_rows = (
        await db.execute(
            select(
                PersonalMemoryFeedback.item_id,
                PersonalMemoryFeedback.signal,
                PersonalMemoryFeedback.created_at,
                PersonalMemoryFeedback.id,
            )
            .where(PersonalMemoryFeedback.tenant_id == int(personal_tid))
            .order_by(
                PersonalMemoryFeedback.created_at.asc(),
                PersonalMemoryFeedback.id.asc(),
            )
        )
    ).all()
    signal_counts = {signal: 0 for signal in MEMORY_SIGNALS}
    latest_memory_signal: dict[str, str] = {}
    for item_id, signal, _created_at, _fid in memory_feedback_rows:
        signal_name = str(signal or "")
        if signal_name in signal_counts:
            signal_counts[signal_name] += 1
        latest_memory_signal[str(item_id)] = signal_name
    memory_feedback_total = sum(signal_counts.values())
    contested_negative = sum(
        1
        for item_id, signal in latest_memory_signal.items()
        if signal in NEGATIVE_MEMORY_SIGNALS
        and status_by_id.get(item_id) == "contested"
    )
    open_quality_signals = answer_down + contested_negative
    answer_positive_rate = (
        round(answer_up / answer_feedback_total, 4)
        if answer_feedback_total
        else None
    )
    answer_feedback_coverage = (
        round(answer_feedback_total / assistant_done, 4)
        if assistant_done
        else None
    )
    memory_positive_rate = (
        round(signal_counts["helpful"] / memory_feedback_total, 4)
        if memory_feedback_total
        else None
    )
    memory_utilization_rate = (
        round(active_used / active_total, 4) if active_total else None
    )
    memory_citation_rate = (
        round(active_cited / active_total, 4) if active_total else None
    )
    value_evidence = bool(
        answer_feedback_total
        or memory_feedback_total
        or active_used
        or active_cited
    )
    value_metrics = {
        "evidence": value_evidence,
        "open_quality_signals": open_quality_signals,
        "answers": {
            "total": assistant_total,
            "done": assistant_done,
            "feedback_total": answer_feedback_total,
            "up": answer_up,
            "down": answer_down,
            "positive_rate": answer_positive_rate,
            "feedback_coverage": answer_feedback_coverage,
        },
        "memory": {
            "active_total": active_total,
            "active_used": active_used,
            "active_cited": active_cited,
            "utilization_rate": memory_utilization_rate,
            "citation_rate": memory_citation_rate,
            "feedback_total": memory_feedback_total,
            **signal_counts,
            "positive_rate": memory_positive_rate,
            "contested_negative": contested_negative,
        },
    }

    # ── 固定检查项 ───────────────────────────────────────────────────
    if active_untrusted_tainted > 0:
        memory_check = "fail"
    elif untrusted_candidates > 0:
        memory_check = "warn"
    else:
        memory_check = "pass"
    ledger_ok = ledger_metrics["verdict"] == "ledger_ok" and not ledger_errors
    checks = [
        {
            "id": "charter_configured",
            "status": "pass" if charter_metrics["configured"] else "warn",
            "detail": {"revision": latest_charter_revision},
        },
        {
            "id": "ledger_integrity",
            "status": "pass" if ledger_ok else "fail",
            "detail": {
                "verdict": ledger_metrics["verdict"],
                "rows": ledger_metrics["rows"],
                "errors": ledger_metrics["errors"],
            },
        },
        {
            "id": "memory_trust_gate",
            "status": memory_check,
            "detail": {
                "active_untrusted_tainted": active_untrusted_tainted,
                "untrusted_candidates": untrusted_candidates,
            },
        },
        {
            "id": "share_contract_policy",
            "status": "pass" if policy_violations == 0 else "fail",
            "detail": {"violations": policy_violations},
        },
        {
            "id": "agent_delegation_scope",
            "status": (
                "pass" if delegations["invalid_active"] == 0 else "fail"
            ),
            "detail": {
                "active": delegations["active"],
                "invalid_active": delegations["invalid_active"],
            },
        },
        {
            "id": "understanding_hygiene",
            "status": (
                "fail"
                if understanding_metrics["active_no_evidence"] > 0
                else "warn" if understanding_metrics["stale"] > 0 else "pass"
            ),
            "detail": {
                "active_no_evidence": understanding_metrics["active_no_evidence"],
                "stale": understanding_metrics["stale"],
            },
        },
        {
            "id": "value_feedback_loop",
            "status": "warn" if open_quality_signals > 0 else "pass",
            "detail": {
                "evidence": value_evidence,
                "open_quality_signals": open_quality_signals,
                "down_answers": answer_down,
                "contested_memory": contested_negative,
                "memory_feedback": memory_feedback_total,
                "active_used": active_used,
            },
        },
    ]
    score = {
        "pass": sum(1 for check in checks if check["status"] == "pass"),
        "warn": sum(1 for check in checks if check["status"] == "warn"),
        "fail": sum(1 for check in checks if check["status"] == "fail"),
        "total": len(checks),
    }
    overall = (
        "fail"
        if score["fail"]
        else "warn" if score["warn"] else "pass"
    )
    return {
        "format": EVAL_FORMAT,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "tenant_id": int(active_tid),
        "personal_tenant_id": int(personal_tid),
        "status": overall,
        "score": score,
        "checks": checks,
        "metrics": {
            "ledger": ledger_metrics,
            "memory": memory_metrics,
            "charter": charter_metrics,
            "contracts": contracts_metrics,
            "agent_delegations": delegations,
            "tasks": tasks_metrics,
            "understanding": understanding_metrics,
            "value": value_metrics,
        },
    }
