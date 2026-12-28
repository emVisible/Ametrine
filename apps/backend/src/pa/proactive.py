"""PA M4 主动信息入口：本地文件/定时 Source、稳定 Trigger、Policy gate observe→auto。"""

from __future__ import annotations

import asyncio
import fnmatch
import hashlib
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import UUID

import anyio
from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.client import async_session
from src.middleware.logger import config_logger
from src.models import (
    PaNotification,
    PaPolicy,
    PaSource,
    PaTask,
    PaTrigger,
    PluginAudit,
    User,
)

from .dto import PolicyIn, SourceIn, TaskControlIn, TaskSpecIn
from .service import PaTaskService, _iso, _now, _uuid

MAX_SCAN_FILES = 200
MAX_TRIGGER_TEXT = 8000
TERMINAL_TASK_STAGES = ("done", "cancelled")


def serialize_source(row: PaSource) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "kind": row.kind,
        "title": row.title,
        "config": row.config or {},
        "status": row.status,
        "health": row.health or {},
        "cursor": row.cursor or {},
        "last_polled_at": _iso(row.last_polled_at),
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
    }


def serialize_trigger(row: PaTrigger) -> dict[str, Any]:
    return {
        "id": row.id,
        "source_id": str(row.source_id) if row.source_id else None,
        "kind": row.kind,
        "title": row.title,
        "text": row.text,
        "actor": row.actor,
        "refs": row.refs or [],
        "meta": row.meta or {},
        "cursor": row.cursor,
        "status": row.status,
        "policy_version": row.policy_version,
        "task_id": str(row.task_id) if row.task_id else None,
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
        "processed_at": _iso(row.processed_at),
    }


def serialize_policy(row: PaPolicy | None) -> dict[str, Any]:
    if row is None:
        return {
            "version": 0,
            "allowed": {},
            "rules": [],
            "accept_mode": "observe",
            "active": True,
            "note": "default (observe)",
            "created_by": None,
            "created_at": None,
        }
    return {
        "id": str(row.id),
        "version": row.version,
        "allowed": row.allowed or {},
        "rules": row.rules or [],
        "accept_mode": row.accept_mode,
        "active": bool(row.active),
        "note": row.note,
        "created_by": row.created_by,
        "created_at": _iso(row.created_at),
    }


class PaSourceService:
    def __init__(self, relation_db: AsyncSession):
        self.db = relation_db
        self.tasks = PaTaskService(relation_db)

    # ── Sources ───────────────────────────────────────────────────────
    async def _load_source(self, user: User, source_id: str) -> PaSource:
        sid = _uuid(source_id, "来源")
        row = (
            await self.db.execute(
                select(PaSource)
                .where(PaSource.id == sid)
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if row is None or row.user_id != user.id:
            raise HTTPException(status_code=404, detail="主动来源不存在")
        return row

    async def create_source(self, user: User, body: SourceIn) -> dict[str, Any]:
        kind = body.kind if body.kind in ("file", "local") else "file"
        config = dict(body.config or {})
        if kind in ("file", "local"):
            raw_path = str(config.get("path") or "").strip()
            if not raw_path:
                raise HTTPException(status_code=422, detail="文件来源需要 config.path")
            path = Path(os.path.expanduser(raw_path))
            if not path.is_absolute():
                raise HTTPException(status_code=422, detail="config.path 必须是绝对路径（可 ~ 开头）")
            config["path"] = str(path)
        row = PaSource(
            user_id=user.id,
            kind=kind,
            title=(body.title or f"本地文件 · {Path(str(config.get('path') or 'source')).name}")[:200],
            config=config,
            status="ready",
            health={"status": "ready", "detail": "等待首次扫描"},
            cursor={},
        )
        self.db.add(row)
        await self.db.commit()
        await self.db.refresh(row)
        return serialize_source(row)

    async def list_sources(self, user: User) -> dict[str, Any]:
        rows = (
            await self.db.execute(
                select(PaSource)
                .where(PaSource.user_id == user.id)
                .order_by(PaSource.created_at.desc())
            )
        ).scalars().all()
        return {"items": [serialize_source(row) for row in rows], "total": len(rows)}

    def _scan_files(self, source: PaSource) -> list[Path]:
        config = source.config or {}
        root = Path(os.path.expanduser(str(config.get("path") or "")))
        if not root.exists():
            raise FileNotFoundError(f"来源路径不存在：{root}")
        if root.is_file():
            files = [root]
        elif root.is_dir():
            files = sorted(
                p for p in root.rglob("*") if p.is_file() and ".git" not in p.parts
            )
        else:
            raise ValueError(f"来源路径不是文件或目录：{root}")
        pattern = str(config.get("pattern") or "").strip()
        if pattern:
            files = [p for p in files if fnmatch.fnmatch(p.name, pattern)]
        try:
            limit = max(1, min(int(config.get("max_files") or 50), MAX_SCAN_FILES))
        except (TypeError, ValueError):
            limit = 50
        return files[:limit]

    @staticmethod
    def _file_trigger_id(source_id: UUID, path: Path, content_hash: str) -> str:
        raw = f"{source_id}:{path}:{content_hash}".encode("utf-8")
        return "file:" + hashlib.sha256(raw).hexdigest()

    def _trigger_from_file(self, source: PaSource, path: Path) -> PaTrigger | None:
        try:
            raw = path.read_bytes()
        except OSError:
            return None
        content_hash = hashlib.sha256(raw).hexdigest()
        text = raw[:MAX_TRIGGER_TEXT].decode("utf-8", errors="replace")
        if not text.strip():
            text = f"文件变更：{path.name}"
        tid = self._file_trigger_id(source.id, path, content_hash)
        return PaTrigger(
            id=tid,
            source_id=source.id,
            user_id=source.user_id,
            kind="file",
            title=path.name[:255],
            text=text[:MAX_TRIGGER_TEXT],
            actor="file-source",
            refs=[{"type": "path", "path": str(path)}],
            meta={
                "path": str(path),
                "sha256": content_hash,
                "size": len(raw),
                "source_title": source.title,
                "intent_evidence": bool(text.strip()),
            },
            cursor=str(path),
            status="new",
        )

    async def poll_source(
        self,
        user: User,
        source_id: str,
        *,
        supervisor: Any = None,
    ) -> dict[str, Any]:
        source = await self._load_source(user, source_id)
        try:
            files = await anyio.to_thread.run_sync(self._scan_files, source)
        except Exception as exc:  # noqa: BLE001
            # 失败不推进游标；健康信息可行动
            source.status = "error"
            source.health = {
                "status": "error",
                "detail": str(exc)[:500],
                "fix": "检查 config.path / pattern 是否可读，修复后重新 poll",
                "at": _iso(_now()),
            }
            source.updated_at = _now()
            await self.db.commit()
            await self.db.refresh(source)
            return {
                "source": serialize_source(source),
                "created": [],
                "processed": [],
                "error": str(exc),
            }

        created: list[PaTrigger] = []
        seen = 0
        cursor_files: dict[str, str] = {}
        for path in files:
            seen += 1
            trigger = await anyio.to_thread.run_sync(self._trigger_from_file, source, path)
            if trigger is None:
                continue
            existing = await self.db.get(PaTrigger, trigger.id)
            if existing is not None:
                cursor_files[str(path)] = str((existing.meta or {}).get("sha256") or "")
                continue
            self.db.add(trigger)
            created.append(trigger)
            cursor_files[str(path)] = str((trigger.meta or {}).get("sha256") or "")
        source.cursor = {
            **(source.cursor or {}),
            "files": cursor_files,
            "last_scan_files": seen,
            "last_scan_at": _iso(_now()),
        }
        source.status = "ready"
        source.last_polled_at = _now()
        source.health = {
            "status": "ready",
            "detail": f"扫描 {seen} 个文件，新增 {len(created)} 个 trigger",
            "at": _iso(_now()),
        }
        source.updated_at = _now()
        await self.db.commit()
        for row in created:
            await self.db.refresh(row)
        processed = await self.process_pending_triggers(
            user, supervisor=supervisor, source_id=source.id
        )
        await self.db.refresh(source)
        return {
            "source": serialize_source(source),
            "created": [serialize_trigger(row) for row in created],
            "processed": processed,
            "error": None,
        }

    # ── Policy ────────────────────────────────────────────────────────
    async def _active_policy_row(self, user_id: int) -> PaPolicy | None:
        return (
            await self.db.execute(
                select(PaPolicy)
                .where(PaPolicy.user_id == user_id, PaPolicy.active.is_(True))
                .order_by(PaPolicy.version.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

    async def get_policy(self, user: User) -> dict[str, Any]:
        active = await self._active_policy_row(user.id)
        rows = (
            await self.db.execute(
                select(PaPolicy)
                .where(PaPolicy.user_id == user.id)
                .order_by(PaPolicy.version.desc())
                .limit(20)
            )
        ).scalars().all()
        return {
            "active": serialize_policy(active),
            "versions": [serialize_policy(row) for row in rows],
        }

    async def update_policy(self, user: User, body: PolicyIn) -> dict[str, Any]:
        if body.confirm is not True:
            raise HTTPException(status_code=422, detail="主动策略变更需要 confirm=true 二次确认")
        active = await self._active_policy_row(user.id)
        latest_version = active.version if active else 0
        if body.base_revision is not None and int(body.base_revision) != latest_version:
            raise HTTPException(
                status_code=409,
                detail=f"策略版本冲突：当前最新版本 {latest_version}，提交基线 {body.base_revision}",
            )
        rules = []
        for index, raw in enumerate(body.rules or []):
            if not isinstance(raw, dict):
                raise HTTPException(status_code=422, detail="rules 每项必须是对象")
            rule = dict(raw)
            rule.setdefault("id", f"rule-{index + 1}")
            rule.setdefault("name", str(rule.get("id")))
            rule.setdefault("enabled", True)
            if rule.get("keywords") is not None and not isinstance(rule["keywords"], list):
                raise HTTPException(status_code=422, detail="rule.keywords 必须是数组")
            if rule.get("regex"):
                try:
                    re.compile(str(rule["regex"]))
                except re.error as exc:
                    raise HTTPException(status_code=422, detail=f"rule.regex 不合法：{exc}") from exc
            rules.append(rule)
        if active is not None:
            active.active = False
        new_row = PaPolicy(
            user_id=user.id,
            version=latest_version + 1,
            allowed=dict(body.allowed or {}),
            rules=rules,
            accept_mode=body.accept_mode,
            active=True,
            note=body.note,
            created_by=user.id,
        )
        self.db.add(new_row)
        await self.db.commit()
        await self.db.refresh(new_row)
        self.db.add(
            PluginAudit(
                tenant_id=user.tenant_id,
                user_id=user.id,
                profile="pa-policy",
                action="policy_update",
                target=f"v{new_row.version}",
                status="ok",
                detail={
                    "version": new_row.version,
                    "accept_mode": new_row.accept_mode,
                    "rule_count": len(rules),
                    "base_revision": body.base_revision,
                },
            )
        )
        await self.db.commit()
        # 策略变更通知受影响任务（主动任务/相关任务）
        affected = (
            await self.db.execute(
                select(PaTask).where(
                    PaTask.user_id == user.id,
                    PaTask.stage.not_in(TERMINAL_TASK_STAGES),
                    PaTask.proactive.is_not(None),
                )
            )
        ).scalars().all()
        notified = 0
        for task in affected:
            dedupe = f"policy:{new_row.version}:task:{task.id}"
            existing = (
                await self.db.execute(
                    select(PaNotification).where(PaNotification.dedupe_key == dedupe)
                )
            ).scalar_one_or_none()
            if existing is not None:
                continue
            self.db.add(
                PaNotification(
                    user_id=user.id,
                    task_id=task.id,
                    attention_id=None,
                    kind="policy_change",
                    dedupe_key=dedupe,
                    status="pending",
                    title=f"主动策略更新到 v{new_row.version}",
                    body=f"新策略 accept_mode={new_row.accept_mode}，请确认是否影响当前任务：{task.title}",
                    payload={"policy_version": new_row.version, "task_id": str(task.id)},
                )
            )
            notified += 1
        await self.db.commit()
        return {"active": serialize_policy(new_row), "notified_tasks": notified}

    # ── Trigger gate / processing ────────────────────────────────────
    @staticmethod
    def _rule_matches(rule: dict[str, Any], trigger: PaTrigger) -> bool:
        if rule.get("enabled") is False:
            return False
        if rule.get("source_kind") and rule["source_kind"] != trigger.kind:
            return False
        if rule.get("source_id") and str(rule["source_id"]) != str(trigger.source_id):
            return False
        text = trigger.text or ""
        keywords = [str(k).lower() for k in (rule.get("keywords") or []) if str(k).strip()]
        if keywords:
            lowered = text.lower()
            if not any(word in lowered for word in keywords):
                return False
        regex = rule.get("regex")
        if regex:
            try:
                if not re.search(str(regex), text):
                    return False
            except re.error:
                return False
        return True

    async def _proposed_spec(
        self,
        user: User,
        trigger: PaTrigger,
        policy: dict[str, Any],
        rule: dict[str, Any] | None,
    ) -> dict[str, Any]:
        rule = rule or {}
        project_id = (
            rule.get("project_id")
            or (trigger.meta or {}).get("project_id")
            or (trigger.meta or {}).get("proposed_spec", {}).get("project_ref", {}).get("project_id")
        )
        workspace = await self.tasks._resolve_workspace(
            user, {"project_id": project_id} if project_id else {}
        )
        title = (
            str(rule.get("task_title") or rule.get("title") or "").strip()
            or f"{trigger.title or '主动任务'}"[:60]
        )
        goal_template = str(rule.get("goal_template") or "").strip()
        goal = (
            goal_template.format(text=trigger.text, title=trigger.title)
            if goal_template
            else f"处理触发内容：{trigger.text}"
        )
        spec = TaskSpecIn(
            title=title,
            goal=goal,
            acceptance=list(rule.get("acceptance") or ["完成来源触发对应的任务并回报结果"]),
            origin={
                "source": "pa_source",
                "source_id": str(trigger.source_id) if trigger.source_id else None,
                "trigger_id": trigger.id,
                "source_kind": trigger.kind,
            },
            project_ref={
                "project_id": str(workspace.id),
                "workspace_mode": rule.get("workspace_mode") or "existing",
            },
            context_refs=list((trigger.meta or {}).get("context_refs") or []),
            capability_profile="full",
            model_binding="build",
            approval_policy=rule.get("approval_policy") or "standard",
            dispatch_mode=(
                rule.get("dispatch_mode")
                if rule.get("dispatch_mode")
                in ("auto", "existing_session", "new_session", "new_worktree")
                else "auto"
            ),
            proactive={
                "rule_id": rule.get("id") if rule else None,
                "observe_mode": policy.get("accept_mode") != "auto",
                "trigger_id": trigger.id,
            },
        )
        return spec.model_dump()

    async def evaluate_trigger(
        self,
        user: User,
        trigger: PaTrigger,
        policy: dict[str, Any],
        *,
        supervisor: Any = None,
    ) -> dict[str, Any]:
        rule: dict[str, Any] | None = None
        for item in policy.get("rules") or []:
            if self._rule_matches(item, trigger):
                rule = item
                break
        mode = policy.get("accept_mode") or "observe"
        intent_ok = bool((trigger.meta or {}).get("intent_evidence", True))
        meta = dict(trigger.meta or {})
        meta["policy_version"] = policy.get("version")
        meta["matched_rule"] = rule.get("id") if rule else None

        if mode == "observe":
            spec = await self._proposed_spec(user, trigger, policy, rule)
            meta.update(
                {
                    "decision": "would_create",
                    "reason": "observe_mode",
                    "would_create_task": True,
                    "proposed_spec": spec,
                    "why": f"观察模式：命中规则 {rule.get('name') if rule else '默认'}，本来会派发此任务",
                }
            )
            trigger.meta = meta
            trigger.status = "would_create"
            trigger.policy_version = policy.get("version")
            trigger.processed_at = _now()
            trigger.updated_at = _now()
            await self.db.commit()
            return {"trigger": serialize_trigger(trigger), "decision": "would_create"}

        # auto：必须匹配启用规则 + 意图证据；否则拒绝（记录原因，不建任务）
        if rule is None:
            meta.update(
                {
                    "decision": "rejected",
                    "reason": "no_rule",
                    "would_create_task": False,
                    "why": "没有匹配的启用规则",
                }
            )
            trigger.meta = meta
            trigger.status = "observed"
            trigger.policy_version = policy.get("version")
            trigger.processed_at = _now()
            trigger.updated_at = _now()
            await self.db.commit()
            return {"trigger": serialize_trigger(trigger), "decision": "rejected"}
        if not intent_ok:
            meta.update(
                {
                    "decision": "rejected",
                    "reason": "missing_intent_evidence",
                    "would_create_task": False,
                    "why": "缺少意图证据，auto 不派发",
                }
            )
            trigger.meta = meta
            trigger.status = "observed"
            trigger.policy_version = policy.get("version")
            trigger.processed_at = _now()
            trigger.updated_at = _now()
            await self.db.commit()
            return {"trigger": serialize_trigger(trigger), "decision": "rejected"}
        spec_dict = await self._proposed_spec(user, trigger, policy, rule)
        if rule.get("accept_mode") == "observe":
            meta.update(
                {
                    "decision": "would_create",
                    "reason": "rule_observe_mode",
                    "would_create_task": True,
                    "proposed_spec": spec_dict,
                    "why": f"规则 {rule.get('name')} 为 observe，本来会派发",
                }
            )
            trigger.meta = meta
            trigger.status = "would_create"
            trigger.policy_version = policy.get("version")
            trigger.processed_at = _now()
            trigger.updated_at = _now()
            await self.db.commit()
            return {"trigger": serialize_trigger(trigger), "decision": "would_create"}
        from src.inference.costs import InferenceCostService  # noqa: PLC0415

        budget = await InferenceCostService(self.db).budget_state()
        if (
            budget.get("enabled")
            and budget.get("level") in ("critical", "exceeded")
        ):
            ratio = float(budget.get("ratio") or 0.0)
            pct = round(ratio * 100, 1)
            meta.update(
                {
                    "decision": "rejected",
                    "reason": "budget_guard",
                    "would_create_task": False,
                    "proposed_spec": spec_dict,
                    "budget_level": budget.get("level"),
                    "budget_ratio": ratio,
                    "why": (
                        f"月度推理预算已用 {pct}%（{budget.get('currency')} "
                        f"{budget.get('used')} / {budget.get('monthly_budget')}，"
                        f"档位 {budget.get('level')}），auto 自动派发暂停；手动派发仍可用"
                    ),
                }
            )
            trigger.meta = meta
            trigger.status = "observed"
            trigger.policy_version = policy.get("version")
            trigger.processed_at = _now()
            trigger.updated_at = _now()
            await self.db.commit()
            return {"trigger": serialize_trigger(trigger), "decision": "rejected"}
        if supervisor is None:
            from src.build.dsh import get_supervisor  # noqa: PLC0415

            supervisor = get_supervisor()
        try:
            task = await self.tasks._create_task(
                user, TaskSpecIn.model_validate(spec_dict), start=True, supervisor=supervisor
            )
        except Exception as exc:  # noqa: BLE001
            meta.update(
                {
                    "decision": "rejected",
                    "reason": "dispatch_failed",
                    "error": str(exc)[:1000],
                    "would_create_task": False,
                    "proposed_spec": spec_dict,
                }
            )
            trigger.meta = meta
            trigger.status = "observed"
            trigger.policy_version = policy.get("version")
            trigger.processed_at = _now()
            trigger.updated_at = _now()
            await self.db.commit()
            return {"trigger": serialize_trigger(trigger), "decision": "rejected"}
        meta.update(
            {
                "decision": "dispatched",
                "reason": "auto_rule",
                "would_create_task": True,
                "proposed_spec": spec_dict,
                "task_id": str(task.id),
                "why": f"auto 命中规则 {rule.get('name')} 并带意图证据",
            }
        )
        trigger.meta = meta
        trigger.status = "dispatched"
        trigger.task_id = task.id
        trigger.policy_version = policy.get("version")
        trigger.processed_at = _now()
        trigger.updated_at = _now()
        await self.db.commit()
        return {"trigger": serialize_trigger(trigger), "decision": "dispatched", "task_id": str(task.id)}

    async def process_pending_triggers(
        self,
        user: User,
        *,
        source_id: UUID | None = None,
        supervisor: Any = None,
    ) -> list[dict[str, Any]]:
        stmt = select(PaTrigger).where(
            PaTrigger.user_id == user.id, PaTrigger.status == "new"
        )
        if source_id is not None:
            stmt = stmt.where(PaTrigger.source_id == source_id)
        rows = (
            await self.db.execute(stmt.order_by(PaTrigger.created_at.asc()).limit(200))
        ).scalars().all()
        if not rows:
            return []
        policy = serialize_policy(await self._active_policy_row(user.id))
        results = []
        for trigger in rows:
            result = await self.evaluate_trigger(user, trigger, policy, supervisor=supervisor)
            results.append(result)
        return results

    # ── Trigger read/actions ─────────────────────────────────────────
    async def _load_trigger(self, user: User, trigger_id: str) -> PaTrigger:
        row = (
            await self.db.execute(
                select(PaTrigger)
                .where(PaTrigger.id == trigger_id)
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if row is None or row.user_id != user.id:
            raise HTTPException(status_code=404, detail="Trigger 不存在")
        return row

    async def list_triggers(
        self,
        user: User,
        *,
        status: str | None = None,
        source_id: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> dict[str, Any]:
        limit = max(1, min(int(limit), 200))
        offset = max(0, int(offset))
        conds = [PaTrigger.user_id == user.id]
        if status == "inbox":
            conds.append(PaTrigger.status.in_(("would_create", "observed", "new")))
        elif status:
            conds.append(PaTrigger.status == status)
        if source_id:
            conds.append(PaTrigger.source_id == _uuid(source_id, "来源"))
        total = int(
            (
                await self.db.execute(
                    select(func.count()).select_from(PaTrigger).where(*conds)
                )
            ).scalar_one()
            or 0
        )
        rows = (
            await self.db.execute(
                select(PaTrigger)
                .where(*conds)
                .order_by(PaTrigger.created_at.desc())
                .offset(offset)
                .limit(limit)
            )
        ).scalars().all()
        return {
            "items": [serialize_trigger(row) for row in rows],
            "total": total,
            "has_more": offset + len(rows) < total,
            "limit": limit,
            "offset": offset,
        }

    async def get_trigger(self, user: User, trigger_id: str) -> dict[str, Any]:
        return serialize_trigger(await self._load_trigger(user, trigger_id))

    async def dispatch_trigger(
        self, user: User, trigger_id: str, *, supervisor: Any = None
    ) -> dict[str, Any]:
        trigger = await self._load_trigger(user, trigger_id)
        if trigger.status in ("dismissed", "ignored", "stopped", "dispatched"):
            raise HTTPException(status_code=409, detail=f"Trigger 状态 {trigger.status} 不能再派发")
        meta = dict(trigger.meta or {})
        spec_dict = meta.get("proposed_spec")
        if not spec_dict:
            spec_dict = await self._proposed_spec(user, trigger, {"accept_mode": "observe", "version": trigger.policy_version or 0, "rules": []}, None)
        if supervisor is None:
            from src.build.dsh import get_supervisor  # noqa: PLC0415

            supervisor = get_supervisor()
        try:
            task = await self.tasks._create_task(
                user, TaskSpecIn.model_validate(spec_dict), start=True, supervisor=supervisor
            )
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        meta.update(
            {
                "decision": "dispatched",
                "would_create_task": True,
                "task_id": str(task.id),
                "dispatched_by": "human",
                "proposed_spec": spec_dict,
            }
        )
        trigger.meta = meta
        trigger.status = "dispatched"
        trigger.task_id = task.id
        trigger.processed_at = _now()
        trigger.updated_at = _now()
        await self.db.commit()
        await self.db.refresh(trigger)
        detail = await self.tasks.get_task(user, str(task.id))
        return {"trigger": serialize_trigger(trigger), "task": detail}

    async def trigger_action(
        self,
        user: User,
        trigger_id: str,
        action: str,
        *,
        supervisor: Any = None,
    ) -> dict[str, Any]:
        if action == "dispatch":
            return await self.dispatch_trigger(user, trigger_id, supervisor=supervisor)
        trigger = await self._load_trigger(user, trigger_id)
        if action == "dismiss":
            if trigger.status == "dispatched":
                raise HTTPException(status_code=409, detail="已派发的 Trigger 不能忽略")
            trigger.status = "dismissed"
            trigger.processed_at = _now()
            trigger.updated_at = _now()
        elif action == "ignore":
            if trigger.status == "dispatched":
                raise HTTPException(status_code=409, detail="已派发的 Trigger 不能忽略")
            trigger.status = "ignored"
            trigger.processed_at = _now()
            trigger.updated_at = _now()
        elif action == "observe":
            if trigger.status in ("dispatched", "stopped"):
                raise HTTPException(status_code=409, detail=f"Trigger 状态 {trigger.status} 不能保持观察")
            meta = dict(trigger.meta or {})
            meta["kept_observing"] = True
            meta["decision"] = "would_create"
            meta.setdefault("would_create_task", True)
            trigger.meta = meta
            trigger.status = "would_create"
            trigger.processed_at = _now()
            trigger.updated_at = _now()
        elif action == "stop":
            trigger.status = "stopped"
            trigger.processed_at = _now()
            trigger.updated_at = _now()
            meta = dict(trigger.meta or {})
            meta["stopped_by"] = "human"
            trigger.meta = meta
            if trigger.task_id:
                task = await self.db.get(PaTask, trigger.task_id)
                if task is not None and task.stage not in TERMINAL_TASK_STAGES:
                    try:
                        await self.tasks.control_task(
                            user,
                            str(task.id),
                            TaskControlIn(action="stop"),
                            supervisor=supervisor,
                        )
                    except Exception:  # noqa: BLE001 停止 trigger 为主，任务停止失败不阻塞
                        pass
        else:
            raise HTTPException(status_code=422, detail="不支持的 Trigger 动作")
        await self.db.commit()
        await self.db.refresh(trigger)
        return {"trigger": serialize_trigger(trigger)}


async def poll_all_sources(supervisor: Any = None) -> dict[str, Any]:
    """后台轮询所有来源（本地定时/文件触发 Source）。"""
    async with async_session() as db:
        rows = (
            await db.execute(
                select(PaSource).order_by(PaSource.created_at.asc())
            )
        ).scalars().all()
        sources = [(row.id, row.user_id) for row in rows]
    polled = 0
    created = 0
    errors = 0
    for source_id, user_id in sources:
        try:
            async with async_session() as db:
                user = await db.get(User, user_id)
                if user is None:
                    continue
                from src.rls import rls_scope  # noqa: PLC0415

                async with rls_scope(db, getattr(user, "tenant_id", None)):
                    service = PaSourceService(db)
                    result = await service.poll_source(
                        user, str(source_id), supervisor=supervisor
                    )
                polled += 1
                created += len(result.get("created") or [])
                if result.get("error"):
                    errors += 1
        except Exception as exc:  # noqa: BLE001
            errors += 1
            config_logger.warning("pa source poll failed for %s: %s", source_id, exc)
    return {"polled": polled, "created": created, "errors": errors}


def source_poll_interval() -> float:
    raw = os.environ.get("AMETRINE_PA_SOURCE_POLL_SECONDS")
    if raw is None:
        return 30.0
    try:
        value = float(raw)
    except ValueError:
        return 30.0
    return max(5.0, value) if value > 0 else 0.0


async def source_poll_loop() -> None:
    while True:
        interval = source_poll_interval()
        if interval <= 0:
            return
        await asyncio.sleep(interval)
        try:
            await poll_all_sources()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            config_logger.warning("pa source poll loop error: %s", exc)
