"""PA M4: proactive file source, stable trigger replay/cursor/health, policy observe→auto, candidates."""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.config import postgre_addr
from src.models import (
    Base,
    BuildSession,
    BuildWorkspace,
    PaNotification,
    PaPolicy,
    PaSource,
    PaTask,
    PaTrigger,
    PluginAudit,
    Role,
    User,
)
from src.pa.dto import PolicyIn, SourceIn, TaskSpecIn
from src.pa.proactive import PaSourceService, serialize_policy
from src.pa.service import PaTaskService


async def _noop_record(**kwargs):
    return None


def _with_db(monkeypatch, callback):
    from src.build import service as build_service_module

    monkeypatch.setattr(build_service_module.activity, "record", _noop_record)
    schema = f"test_pa_m4_{uuid.uuid4().hex[:8]}"
    base = make_url(postgre_addr)
    admin = create_async_engine(base, poolclass=None)
    engine = create_async_engine(
        base,
        connect_args={"server_settings": {"search_path": f"{schema},public"}},
    )
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def run():
        async with admin.begin() as conn:
            await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        try:
            async with engine.begin() as conn:
                await conn.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
                await conn.run_sync(
                    lambda sync_conn: Base.metadata.create_all(
                        sync_conn, checkfirst=False
                    )
                )
            return await callback(factory)
        finally:
            await engine.dispose()
            async with admin.begin() as conn:
                await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            await admin.dispose()

    return asyncio.run(run())


class FakeSupervisor:
    def __init__(self):
        self.started = []
        self.cancelled = []

    async def start_turn(self, user, session_id, prompt, attachments=None, *, mode="queue", **kwargs):
        self.started.append({"session_id": session_id, "prompt": prompt, "mode": mode})
        return {"run_id": str(uuid.uuid4()), "session_id": session_id}

    async def cancel_session(self, user, session_id):
        self.cancelled.append(session_id)
        return {"ok": True, "cancelled": True}


async def _seed(factory, tmp_path: Path):
    async with factory() as db:
        db.add(Role(id=1, name="user"))
        await db.flush()
        user = User(
            name=f"pa4-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=1,
            is_active=True,
            token_version=0,
        )
        db.add(user)
        await db.flush()
        ws = BuildWorkspace(
            user_id=user.id,
            name="PA4 Repo",
            path=str(tmp_path / "repo"),
            root_path=str(tmp_path / "repo"),
            slug=f"pa4-{uuid.uuid4().hex[:6]}",
            capabilities={},
            meta={"managed": True},
        )
        (tmp_path / "repo").mkdir(parents=True, exist_ok=True)
        db.add(ws)
        await db.commit()
        await db.refresh(user)
        await db.refresh(ws)
        return SimpleNamespace(user=user, workspace=ws)


def test_pa_source_file_poll_idempotent_cursor_failure_recovery_health(monkeypatch, tmp_path):
    monkeypatch.setenv("AMETRINE_PA_WORKER_SLOTS", "10")

    async def run(factory):
        seed = await _seed(factory, tmp_path)
        async with factory() as db:
            user = await db.get(User, seed.user.id)
            service = PaSourceService(db)
            tasks = PaTaskService(db)
            sup = FakeSupervisor()
            inbox = tmp_path / "inbox"
            inbox.mkdir()
            note = inbox / "note.md"
            note.write_text("Fix bug in auth module", encoding="utf-8")
            source = await service.create_source(
                user, SourceIn(kind="file", title="Inbox", config={"path": str(inbox)})
            )
            assert source["status"] == "ready"
            first = await service.poll_source(user, source["id"], supervisor=sup)
            assert first["error"] is None
            assert len(first["created"]) == 1
            trigger = first["created"][0]
            assert trigger["status"] == "would_create"
            assert trigger["meta"]["would_create_task"] is True
            assert trigger["meta"]["decision"] == "would_create"
            assert trigger["task_id"] is None
            spec = trigger["meta"]["proposed_spec"]
            assert spec["goal"] == "处理触发内容：Fix bug in auth module"
            assert spec["project_ref"]["project_id"] == str(seed.workspace.id)
            assert len(first["processed"]) == 1
            assert first["source"]["cursor"]["files"][str(note)]
            assert first["source"]["health"]["status"] == "ready"
            assert sup.started == []
            triggers = await service.list_triggers(user)
            assert triggers["total"] == 1
            assert triggers["items"][0]["id"] == trigger["id"]

            # 重放同一文件：稳定 id 幂等，不新增 trigger，不重复派发
            again = await service.poll_source(user, source["id"], supervisor=sup)
            assert again["created"] == []
            assert (await service.list_triggers(user))["total"] == 1

            # 内容变化 -> 新 content hash -> 新 trigger id
            note.write_text("Fix bug in auth module v2", encoding="utf-8")
            changed = await service.poll_source(user, source["id"], supervisor=sup)
            assert len(changed["created"]) == 1
            assert changed["created"][0]["id"] != trigger["id"]
            assert (await service.list_triggers(user))["total"] == 2
            assert sup.started == []

            # 失败不推进游标 + 健康 error；修复后恢复 ready
            missing = tmp_path / "missing-inbox"
            bad_source = await service.create_source(
                user, SourceIn(kind="file", title="Missing", config={"path": str(missing)})
            )
            before_cursor = bad_source["cursor"]
            failed = await service.poll_source(user, bad_source["id"], supervisor=sup)
            assert failed["error"]
            assert failed["source"]["status"] == "error"
            assert failed["source"]["health"]["status"] == "error"
            assert failed["source"]["health"]["fix"]
            assert failed["source"]["cursor"] == before_cursor
            health = await tasks.health(user)
            by_key = {item["key"]: item for item in health["items"]}
            assert by_key["source"]["status"] == "error"
            missing.mkdir()
            (missing / "new.txt").write_text("Recovered source item", encoding="utf-8")
            recovered = await service.poll_source(user, bad_source["id"], supervisor=sup)
            assert recovered["error"] is None
            assert recovered["source"]["status"] == "ready"
            assert recovered["source"]["health"]["status"] == "ready"
            assert len(recovered["created"]) == 1
            health = await tasks.health(user)
            assert {item["key"]: item for item in health["items"]}["source"]["status"] == "ready"

    _with_db(monkeypatch, run)


def test_pa_policy_observe_auto_rules_evidence_candidates_stop_notify(monkeypatch, tmp_path):
    monkeypatch.setenv("AMETRINE_PA_WORKER_SLOTS", "10")

    async def run(factory):
        seed = await _seed(factory, tmp_path)
        async with factory() as db:
            user = await db.get(User, seed.user.id)
            service = PaSourceService(db)
            tasks = PaTaskService(db)
            sup = FakeSupervisor()
            # 默认策略 observe
            default_policy = await service.get_policy(user)
            assert default_policy["active"]["version"] == 0
            assert default_policy["active"]["accept_mode"] == "observe"

            # confirm=false 拒绝
            with pytest.raises(HTTPException) as no_confirm:
                await service.update_policy(
                    user, PolicyIn(accept_mode="observe", rules=[], confirm=False)
                )
            assert no_confirm.value.status_code == 422

            v1 = await service.update_policy(
                user,
                PolicyIn(
                    accept_mode="observe",
                    rules=[
                        {
                            "id": "auth-rule",
                            "name": "认证修复",
                            "enabled": True,
                            "keywords": ["auth"],
                            "project_id": str(seed.workspace.id),
                            "task_title": "修复认证问题",
                            "goal_template": "来自来源的任务：{text}",
                            "acceptance": ["补测试"],
                        }
                    ],
                    note="observe first",
                    base_revision=0,
                    confirm=True,
                ),
            )
            assert v1["active"]["version"] == 1 and v1["active"]["accept_mode"] == "observe"
            audit_rows = (
                await db.execute(select(PluginAudit).where(PluginAudit.profile == "pa-policy"))
            ).scalars().all()
            assert len(audit_rows) == 1 and audit_rows[0].action == "policy_update"

            inbox = tmp_path / "inbox"
            inbox.mkdir()
            (inbox / "a.md").write_text("Please fix auth bug", encoding="utf-8")
            source = await service.create_source(
                user, SourceIn(kind="file", title="Inbox", config={"path": str(inbox)})
            )
            polled = await service.poll_source(user, source["id"], supervisor=sup)
            assert len(polled["created"]) == 1
            obs_trigger = polled["created"][0]
            assert obs_trigger["status"] == "would_create"
            assert obs_trigger["meta"]["matched_rule"] == "auth-rule"
            assert obs_trigger["meta"]["proposed_spec"]["title"] == "修复认证问题"
            assert obs_trigger["meta"]["proposed_spec"]["goal"].startswith("来自来源的任务：")
            assert obs_trigger["task_id"] is None
            assert sup.started == []
            assert (await tasks.list_tasks(user))["total"] == 0

            # 升级到 auto：baseRevision 冲突 409；成功后旧版本 inactive
            with pytest.raises(HTTPException) as conflict:
                await service.update_policy(
                    user,
                    PolicyIn(accept_mode="auto", rules=[], base_revision=0, confirm=True),
                )
            assert conflict.value.status_code == 409
            v2_payload = PolicyIn(
                accept_mode="auto",
                rules=[
                    {
                        "id": "auth-rule",
                        "name": "认证修复",
                        "enabled": True,
                        "keywords": ["auth"],
                        "project_id": str(seed.workspace.id),
                        "task_title": "修复认证问题",
                        "goal_template": "来自来源的任务：{text}",
                        "acceptance": ["补测试"],
                    }
                ],
                note="auto auth",
                base_revision=1,
                confirm=True,
            )
            v2 = await service.update_policy(user, v2_payload)
            assert v2["active"]["version"] == 2 and v2["active"]["accept_mode"] == "auto"
            old = (
                await db.execute(select(PaPolicy).where(PaPolicy.version == 1))
            ).scalar_one()
            assert old.active is False

            # auto 命中规则 + 意图证据 -> 创建任务并关联 trigger
            (inbox / "b.md").write_text("Fix auth regression now", encoding="utf-8")
            polled = await service.poll_source(user, source["id"], supervisor=sup)
            auto_trigger = next(
                t for t in polled["created"] if "regression" in t["text"]
            )
            auto_processed = polled["processed"][-1]
            assert auto_processed["decision"] == "dispatched"
            assert auto_processed["trigger"]["status"] == "dispatched"
            task_id = auto_processed["task_id"]
            assert auto_processed["trigger"]["task_id"] == task_id
            detail = await tasks.get_task(user, task_id)
            assert detail["title"] == "修复认证问题"
            assert detail["stage"] == "working"
            assert detail["proactive"]["rule_id"] == "auth-rule"
            assert detail["proactive"]["observe_mode"] is False
            assert len(sup.started) == 1

            # 缺意图证据 -> auto 拒绝
            no_evidence = PaTrigger(
                id=f"manual:noev:{uuid.uuid4().hex[:6]}",
                user_id=user.id,
                kind="file",
                title="no evidence",
                text="auth without evidence",
                actor="manual",
                refs=[],
                meta={"intent_evidence": False},
                status="new",
            )
            db.add(no_evidence)
            await db.commit()
            result = await service.process_pending_triggers(user, supervisor=sup)
            decision = next(r for r in result if r["trigger"]["id"] == no_evidence.id)
            assert decision["decision"] == "rejected"
            assert decision["trigger"]["status"] == "observed"
            assert decision["trigger"]["meta"]["reason"] == "missing_intent_evidence"
            assert decision["trigger"]["task_id"] is None
            assert len(sup.started) == 1

            # 无规则匹配 -> auto 拒绝 no_rule
            no_rule = PaTrigger(
                id=f"manual:norule:{uuid.uuid4().hex[:6]}",
                user_id=user.id,
                kind="file",
                title="unrelated",
                text="completely unrelated content",
                actor="manual",
                refs=[],
                meta={"intent_evidence": True},
                status="new",
            )
            db.add(no_rule)
            await db.commit()
            result = await service.process_pending_triggers(user, supervisor=sup)
            decision = next(r for r in result if r["trigger"]["id"] == no_rule.id)
            assert decision["decision"] == "rejected"
            assert decision["trigger"]["meta"]["reason"] == "no_rule"
            assert decision["trigger"]["status"] == "observed"

            # 主动候选动作：保留观察 -> 手工派发 -> stop 停止任务；忽略/驳回不重复
            candidate = PaTrigger(
                id=f"manual:candidate:{uuid.uuid4().hex[:6]}",
                user_id=user.id,
                kind="file",
                title="candidate",
                text="auth candidate",
                actor="manual",
                refs=[],
                meta={"intent_evidence": True},
                status="new",
            )
            db.add(candidate)
            await db.commit()
            await service.process_pending_triggers(user, supervisor=sup)
            # 上面 auto 会直接派发 candidate；改为新建一个 would_create 的候选做动作
            manual_candidate = PaTrigger(
                id=f"manual:observe:{uuid.uuid4().hex[:6]}",
                user_id=user.id,
                kind="file",
                title="manual observe",
                text="human review item",
                actor="manual",
                refs=[],
                meta={
                    "intent_evidence": True,
                    "would_create_task": True,
                    "proposed_spec": {
                        "title": "手工候选任务",
                        "goal": "来自候选卡",
                        "acceptance": [],
                        "origin": {},
                        "project_ref": {"project_id": str(seed.workspace.id)},
                        "context_refs": [],
                        "capability_profile": "full",
                        "model_binding": "build",
                        "budget": {},
                        "approval_policy": "standard",
                    },
                },
                status="would_create",
            )
            db.add(manual_candidate)
            await db.commit()
            kept = await service.trigger_action(user, manual_candidate.id, "observe")
            assert kept["trigger"]["status"] == "would_create"
            assert kept["trigger"]["meta"]["kept_observing"] is True
            before = len(sup.started)
            dispatched = await service.dispatch_trigger(
                user, manual_candidate.id, supervisor=sup
            )
            assert dispatched["trigger"]["status"] == "dispatched"
            assert dispatched["trigger"]["meta"]["dispatched_by"] == "human"
            assert dispatched["task"]["title"] == "手工候选任务"
            assert len(sup.started) == before + 1
            stopped = await service.trigger_action(
                user, manual_candidate.id, "stop", supervisor=sup
            )
            assert stopped["trigger"]["status"] == "stopped"
            stopped_task = await tasks.get_task(user, dispatched["task"]["id"])
            assert stopped_task["stage"] == "cancelled"

            # 忽略/驳回的候选不能再派发
            ignored = PaTrigger(
                id=f"manual:ignore:{uuid.uuid4().hex[:6]}",
                user_id=user.id,
                kind="file",
                title="ignored",
                text="ignored item",
                actor="manual",
                refs=[],
                meta={"intent_evidence": True},
                status="would_create",
            )
            db.add(ignored)
            await db.commit()
            dismissed = await service.trigger_action(user, ignored.id, "ignore")
            assert dismissed["trigger"]["status"] == "ignored"
            with pytest.raises(HTTPException) as cannot:
                await service.dispatch_trigger(user, ignored.id, supervisor=sup)
            assert cannot.value.status_code == 409

            # 候选收件箱查询：would_create/observed/new
            inbox_items = await service.list_triggers(user, status="inbox")
            statuses = {item["status"] for item in inbox_items["items"]}
            assert statuses <= {"would_create", "observed", "new"}
            assert "observed" in statuses and "would_create" in statuses

            # 策略变更通知受影响主动任务 + 审计
            before_notifs = (
                await db.execute(
                    select(PaNotification).where(
                        PaNotification.user_id == user.id,
                        PaNotification.kind == "policy_change",
                    )
                )
            ).scalars().all()
            v3 = await service.update_policy(
                user,
                PolicyIn(
                    accept_mode="auto",
                    rules=v2_payload.rules,
                    note="tighten",
                    base_revision=2,
                    confirm=True,
                ),
            )
            assert v3["active"]["version"] == 3
            assert v3["notified_tasks"] >= 1
            notifs = (
                await db.execute(
                    select(PaNotification).where(
                        PaNotification.user_id == user.id,
                        PaNotification.kind == "policy_change",
                    )
                )
            ).scalars().all()
            assert len(notifs) == len(before_notifs) + v3["notified_tasks"]
            assert any("v3" in n.title for n in notifs)
            audits = (
                await db.execute(select(PluginAudit).where(PluginAudit.profile == "pa-policy"))
            ).scalars().all()
            assert len(audits) >= 3

    _with_db(monkeypatch, run)
