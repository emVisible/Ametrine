"""移动 API 字段投影：只输出收件箱主路径所需字段，显式剔除 context_text/meta/绝对路径等。"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any


def _as_dict(raw: Any) -> dict[str, Any]:
    return raw if isinstance(raw, dict) else {}


def project_attention(raw: Any) -> dict[str, Any]:
    row = _as_dict(raw)
    options = row.get("options")
    return {
        "id": row.get("id"),
        "task_id": row.get("task_id"),
        "kind": row.get("kind"),
        "human_action": str(row.get("human_action") or ""),
        "options": options if isinstance(options, list) else [],
        "status": row.get("status"),
        "created_at": row.get("created_at"),
        "expires_at": row.get("expires_at"),
        "task_title": row.get("task_title"),
        "task_stage": row.get("task_stage"),
        "build_session_id": row.get("build_session_id"),
    }


def project_report(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    return {
        "id": raw.get("id"),
        "state": raw.get("state"),
        "summary": str(raw.get("summary") or ""),
        "next_action": raw.get("next_action"),
        "attention_id": raw.get("attention_id"),
        "created_at": raw.get("created_at"),
    }


def project_evidence(raw: Any) -> dict[str, Any]:
    row = _as_dict(raw)
    return {
        "id": row.get("id"),
        "kind": row.get("kind"),
        "summary": row.get("summary"),
        "hash": row.get("hash"),
        "created_at": row.get("created_at"),
    }


def project_event(raw: Any) -> dict[str, Any]:
    row = _as_dict(raw)
    return {
        "seq": row.get("seq"),
        "type": row.get("type"),
        "created_at": row.get("created_at"),
    }


def project_contract(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    return {
        "preset": raw.get("preset"),
        "version": raw.get("version"),
        "min_artifacts": raw.get("min_artifacts"),
        "required_evidence": list(raw.get("required_evidence") or []),
        "scan_placeholders": bool(raw.get("scan_placeholders")),
    }


def project_preflight(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    findings = []
    for item in raw.get("findings") or []:
        if not isinstance(item, dict):
            continue
        finding: dict[str, Any] = {
            "code": item.get("code"),
            "message": str(item.get("message") or ""),
        }
        for key in (
            "path",
            "line",
            "column",
            "token",
            "evidence_kind",
            "expected",
            "actual",
        ):
            if item.get(key) is not None:
                finding[key] = item[key]
        findings.append(finding)
    return {
        "ok": bool(raw.get("ok")),
        "contract": project_contract(raw.get("contract")),
        "findings": findings,
        "checked_at": raw.get("checked_at"),
    }


def project_task_summary(raw: Any) -> dict[str, Any]:
    row = _as_dict(raw)
    actions = row.get("allowed_actions")
    pending = row.get("pending_attention")
    return {
        "id": row.get("id"),
        "title": row.get("title"),
        "stage": row.get("stage"),
        "stage_detail": row.get("stage_detail") or "",
        "allowed_actions": actions if isinstance(actions, list) else [],
        "deliverable_preset": row.get("deliverable_preset"),
        "latest_report": project_report(row.get("latest_report")),
        "pending_attention": project_attention(pending) if isinstance(pending, dict) else None,
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
        "ended_at": row.get("ended_at"),
    }


def project_task_detail(raw: Any) -> dict[str, Any]:
    row = _as_dict(raw)
    out = project_task_summary(row)
    attendance = row.get("attentions")
    out.update(
        {
            "goal": str(row.get("goal") or ""),
            "acceptance": list(row.get("acceptance") or []),
            "deliverable_contract": project_contract(row.get("deliverable_contract")),
            "attentions": [
                project_attention(item)
                for item in (attendance if isinstance(attendance, list) else [])
            ],
            "events": [
                project_event(item)
                for item in (
                    row.get("events") if isinstance(row.get("events"), list) else []
                )
            ],
            "evidence": [
                project_evidence(item)
                for item in (
                    row.get("evidence") if isinstance(row.get("evidence"), list) else []
                )
            ],
            "preflight": project_preflight(row.get("preflight")),
        }
    )
    return out


def project_artifact(raw: Any) -> dict[str, Any]:
    row = _as_dict(raw)
    return {
        "id": row.get("id"),
        "title": str(row.get("title") or ""),
        "path": str(row.get("path") or ""),
        "kind": str(row.get("kind") or "file"),
        "size": int(row.get("size") or 0),
        "created_at": row.get("created_at"),
        "previewable": bool(row.get("previewable")),
    }


def project_artifact_content(raw: Any) -> dict[str, Any]:
    row = _as_dict(raw)
    return {
        "id": row.get("id"),
        "title": str(row.get("title") or ""),
        "path": str(row.get("path") or ""),
        "size": int(row.get("size") or 0),
        "binary": bool(row.get("binary")),
        "truncated": bool(row.get("truncated")),
        "content": row.get("content"),
    }


def project_task_list(raw: Any) -> dict[str, Any]:
    payload = _as_dict(raw)
    items = payload.get("items") if isinstance(payload.get("items"), list) else []
    return {
        "items": [project_task_summary(item) for item in items],
        "total": int(payload.get("total") or 0),
        "has_more": bool(payload.get("has_more")),
        "limit": int(payload.get("limit") or 0),
        "offset": int(payload.get("offset") or 0),
    }


def project_inbox(attentions_payload: Any, tasks_payload: Any) -> dict[str, Any]:
    attentions_raw = _as_dict(attentions_payload)
    tasks_raw = _as_dict(tasks_payload)
    attentions = (
        attentions_raw.get("items")
        if isinstance(attentions_raw.get("items"), list)
        else []
    )
    tasks = (
        project_task_list(tasks_payload).get("items")
        if isinstance(tasks_raw.get("items"), list)
        else []
    )
    return {
        "attentions": [project_attention(item) for item in attentions],
        "tasks": tasks,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
