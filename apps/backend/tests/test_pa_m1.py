"""PA M1: TaskSpec/TaskReport/TaskState/Attention、Build 适配、Amy 入口、记忆边界、插件工具端点。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from starlette.requests import Request

from src.build import gateway
from src.build.service import BuildService
from src.config import postgre_addr
from src.models import (
    Artifact,
    Base,
    BuildEvent,
    BuildInteraction,
    BuildRun,
    BuildSession,
    BuildWorkspace,
    Collection,
    Database,
    Document,
    DocumentChunk,
    PaAttention,
    PaEvidence,
    PaNotification,
    PaTask,
    PaTaskEvent,
    PaTaskInput,
    PaTaskReport,
    PersonalLedger,
    PluginAudit,
    Role,
    Tenant,
    TenantMember,
    User,
    UserDatabasePermission,
)
from src.pa import bridge as pa_bridge
from src.pa.controller import _agent_task, pa_memory_recall
from src.pa.dto import AttentionRespondIn, ContextReadIn, EvidenceIn, AmyMemoryIn, AmyProposeIn, TaskControlIn, TaskReportIn, TaskSpecIn
from src.pa.service import PaTaskService


async def _noop_record(**kwargs):
    return None


def _with_db(monkeypatch, callback):
    from src.build import service as build_service_module

    monkeypatch.setattr(build_service_module.activity, "record", _noop_record)
    schema = f"test_pa_m1_{uuid.uuid4().hex[:8]}"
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


class _Ctx:
    def __init__(self, factory):
        self.session = factory()

    async def __aenter__(self):
        return await self.session.__aenter__()

    async def __aexit__(self, *args):
        return await self.session.__aexit__(*args)


class FakeSupervisor:
    def __init__(self):
        self.started: list[dict] = []
        self.continued: list[str] = []
        self.cancelled: list[str] = []
        self.responded: list[tuple[str, str, dict]] = []

    async def start_turn(self, user, session_id, prompt, attachments=None, *, mode="queue", **kwargs):
        self.started.append(
            {
                "session_id": session_id,
                "prompt": prompt,
                "mode": mode,
                "context_refs": kwargs.get("context_refs"),
                "context_text": kwargs.get("context_text", ""),
            }
        )
        return {"run_id": str(uuid.uuid4()), "session_id": session_id}

    async def continue_session(self, user, session_id):
        self.continued.append(session_id)
        return {"run_id": str(uuid.uuid4()), "session_id": session_id}

    async def cancel_session(self, user, session_id):
        self.cancelled.append(session_id)
        return {"ok": True, "cancelled": True}

    async def respond_interaction(self, user, session_id, interaction_id, response):
        self.responded.append((session_id, interaction_id, response))
        return {"ok": True, "response": response}


async def _seed(factory, tmp_path: Path, *, with_kb: bool = True):
    async with factory() as db:
        db.add(Role(id=1, name="user"))
        await db.flush()
        user = User(
            name=f"pa-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=1,
            is_active=True,
            token_version=0,
        )
        db.add(user)
        await db.flush()
        workspace = BuildWorkspace(
            user_id=user.id,
            name="PA Repo",
            path=str(tmp_path),
            root_path=str(tmp_path),
            slug=f"pa-{uuid.uuid4().hex[:6]}",
            capabilities={},
            meta={"managed": True},
        )
        db.add(workspace)
        await db.flush()
        kb_doc = None
        kb_db = None
        kb_col = None
        if with_kb:
            kb_db = Database(name=f"pa-kb-{uuid.uuid4().hex[:6]}", description="PA KB")
            db.add(kb_db)
            await db.flush()
            kb_col = Collection(name=f"pa-col-{uuid.uuid4().hex[:6]}", database_id=kb_db.id)
            db.add(kb_col)
            await db.flush()
            kb_doc = Document(
                id=uuid.uuid4(),
                title="pa-guide.md",
                uploader=user.name,
                collection_id=kb_col.id,
                meta={"sha256": "kbhash"},
            )
            db.add(kb_doc)
            await db.flush()
            db.add(
                DocumentChunk(
                    doc_id=kb_doc.id,
                    content="PA explicit context snippet for task",
                    enabled=True,
                )
            )
            db.add(
                UserDatabasePermission(
                    user_id=user.id,
                    database_id=kb_db.id,
                    can_read=True,
                    can_write=False,
                    can_manage=False,
                )
            )
        await db.commit()
        await db.refresh(user)
        await db.refresh(workspace)
        if kb_doc is not None:
            await db.refresh(kb_doc)
            await db.refresh(kb_db)
            await db.refresh(kb_col)
        return SimpleNamespace(
            user=user,
            workspace=workspace,
            kb_doc=kb_doc,
            kb_db=kb_db,
            kb_col=kb_col,
        )


def test_pa_task_create_context_control_report_and_auto_report(monkeypatch, tmp_path):
    # 个人账本里放一个标记，确认 Build 默认不会收到个人 brief/账本。
    async def run(factory):
        seed = await _seed(factory, tmp_path)
        (tmp_path / "out").mkdir(exist_ok=True)
        (tmp_path / "out" / "report.md").write_text("final report\n", encoding="utf-8")
        async with factory() as db:
            tenant = Tenant(name=f"pa-personal-{uuid.uuid4().hex[:6]}", mode="personal")
            db.add(tenant)
            await db.flush()
            now = datetime.now(timezone.utc)
            db.add(
                PersonalLedger(
                    tenant_id=tenant.id,
                    seq=1,
                    id=f"ev-{uuid.uuid4().hex[:12]}",
                    prev="0" * 64,
                    hash="h" * 64,
                    occurred_at=now,
                    recorded_at=now,
                    actor="owner",
                    source="live",
                    kind="ask",
                    text="PERSONAL_BRIEF_SECRET_SHOULD_NOT_APPEAR",
                    valid_from=now,
                    payload={"id": "ev-x", "text": "PERSONAL_BRIEF_SECRET_SHOULD_NOT_APPEAR"},
                )
            )
            user = await db.get(User, seed.user.id)
            user.personal_tenant_id = tenant.id
            await db.commit()
            await db.refresh(user)

            service = PaTaskService(db)
            sup = FakeSupervisor()
            loaded_doc = await db.get(Document, seed.kb_doc.id)
            spec = TaskSpecIn(
                title="Fix M1",
                goal="Implement PA task flow",
                acceptance=["Tests pass", "Report ready"],
                project_ref={"project_id": str(seed.workspace.id), "workspace_mode": "existing"},
                context_refs=[
                    {"type": "kb_document", "document_id": str(loaded_doc.id)},
                ],
                origin={"amy_chat_id": "chat-1", "message_id": "m-1"},
            )
            task = await service._create_task(user, spec, start=True, supervisor=sup)
            detail = await service.get_task(user, str(task.id))
            assert detail["stage"] == "working"
            assert detail["build_session_id"]
            assert "Fix M1" == detail["title"]
            assert detail["acceptance"] == ["Tests pass", "Report ready"]
            assert detail["context_refs"][0]["type"] == "kb_document"
            assert detail["context_refs"][0]["source_hash"]
            assert detail["context_refs"][0]["resolved_at"]
            assert detail["allowed_actions"] == ["steer", "stop"]

            # 任务适配：同一 BuildSession，带 task_id；模型提示含目标/验收与显式 ContextRef，不含个人账本
            assert len(sup.started) == 1
            call = sup.started[0]
            assert call["session_id"] == detail["build_session_id"]
            assert "Implement PA task flow" in call["prompt"]
            assert "Tests pass" in call["prompt"]
            assert "PA explicit context snippet" in call["context_text"]
            assert "PERSONAL_BRIEF_SECRET_SHOULD_NOT_APPEAR" not in call["prompt"]
            assert "PERSONAL_BRIEF_SECRET_SHOULD_NOT_APPEAR" not in call["context_text"]
            assert call["context_refs"][0]["document_id"] == str(loaded_doc.id)

            session_row = await db.get(BuildSession, uuid.UUID(detail["build_session_id"]))
            assert session_row.task_id == task.id
            assert BuildService.serialize_session(session_row)["task_id"] == str(task.id)
            inputs = (
                await db.execute(
                    select(PaTaskInput).where(PaTaskInput.task_id == task.id)
                )
            ).scalars().all()
            assert len(inputs) == 1 and inputs[0].status == "delivered"
            events = (
                await db.execute(
                    select(PaTaskEvent)
                    .where(PaTaskEvent.task_id == task.id)
                    .order_by(PaTaskEvent.seq)
                )
            ).scalars().all()
            assert "task/created" in [e.type for e in events]
            assert "task/run_started" in [e.type for e in events]
            assert any(
                e.type == "task/created" and e.payload["context_refs"][0]["source_hash"]
                for e in events
            )

            # 报告：progress -> working；ready -> review_ready；通知幂等
            progress = await service.submit_report(
                task, TaskReportIn(state="progress", summary="halfway"), source="worker"
            )
            assert progress["state"] == "progress"
            assert (await service.get_task(user, str(task.id)))["stage"] == "working"
            ready = await service.submit_report(
                task,
                TaskReportIn(
                    state="ready",
                    summary="all done",
                    evidence={"tests": ["pytest -q"], "artifacts": ["out/report.md"]},
                ),
                source="worker",
            )
            assert ready["state"] == "ready"
            detail = await service.get_task(user, str(task.id))
            assert detail["stage"] == "review_ready"
            assert detail["allowed_actions"] == ["continue", "done", "stop"]
            assert detail["latest_report"]["summary"] == "all done"
            assert detail["reports"][0]["state"] == "ready"

            # 非法转换拒绝
            with pytest.raises(HTTPException) as illegal:
                await service.control_task(
                    user, str(task.id), TaskControlIn(action="steer", text="x"), supervisor=sup
                )
            assert illegal.value.status_code == 409

            # done 终止任务
            done = await service.control_task(
                user, str(task.id), TaskControlIn(action="done"), supervisor=sup
            )
            assert done["stage"] == "done" and done["allowed_actions"] == []
            with pytest.raises(HTTPException) as terminal:
                await service.control_task(
                    user, str(task.id), TaskControlIn(action="stop"), supervisor=sup
                )
            assert terminal.value.status_code == 409

            # waiting 报告自动建 attention；stop 取消任务与 pending 注意力/通知
            task2 = await service._create_task(
                user,
                TaskSpecIn(title="Waiting task", goal="Wait for human", project_ref={"project_id": str(seed.workspace.id)}),
                start=True,
                supervisor=sup,
            )
            report_waiting = await service.submit_report(
                task2,
                TaskReportIn(state="waiting", summary="need confirm", next_action="confirm plan"),
                source="worker",
            )
            assert report_waiting["attention_id"]
            detail2 = await service.get_task(user, str(task2.id))
            assert detail2["stage"] == "needs_you"
            assert detail2["stage_detail"] == "review"
            assert detail2["pending_attention"]["status"] == "pending"
            attention_id = detail2["pending_attention"]["id"]
            notifications = await service.list_notifications(user)
            attention_notifs = [
                item for item in notifications["items"] if item["attention_id"] == attention_id
            ]
            assert len(attention_notifs) == 1
            stopped = await service.control_task(
                user, str(task2.id), TaskControlIn(action="stop"), supervisor=sup
            )
            assert stopped["stage"] == "cancelled"
            assert str(session_row.id) in sup.cancelled or len(sup.cancelled) >= 1
            att_row = await db.get(PaAttention, uuid.UUID(attention_id))
            assert att_row.status == "cancelled"
            nrow = await db.get(PaNotification, uuid.UUID(attention_notifs[0]["id"]))
            assert nrow.status == "withdrawn"

            # failed 报告 -> failed -> retry 重新发送初始提示
            task3 = await service._create_task(
                user,
                TaskSpecIn(title="Retry task", goal="Retry goal", project_ref={"project_id": str(seed.workspace.id)}),
                start=True,
                supervisor=sup,
            )
            before = len(sup.started)
            await service.submit_report(
                task3, TaskReportIn(state="failed", summary="boom"), source="worker"
            )
            detail3 = await service.get_task(user, str(task3.id))
            assert detail3["stage"] == "failed"
            assert detail3["allowed_actions"] == ["retry", "stop"]
            retried = await service.control_task(
                user, str(task3.id), TaskControlIn(action="retry"), supervisor=sup
            )
            assert retried["stage"] == "working"
            assert len(sup.started) == before + 1
            assert "Retry goal" in sup.started[-1]["prompt"]

            # run 结束适配层自动产出结构化 ready 报告与 evidence
            task4 = await service._create_task(
                user,
                TaskSpecIn(title="Auto report", goal="Auto report goal", project_ref={"project_id": str(seed.workspace.id)}),
                start=True,
                supervisor=sup,
            )
            s4 = await db.get(BuildSession, uuid.UUID((await service.get_task(user, str(task4.id)))["build_session_id"]))
            run4 = BuildRun(session_id=s4.id, task_id=task4.id, status="running")
            db.add(run4)
            s4.status = "idle"
            s4.meta = {**(s4.meta or {}), "last_assistant": "auto report summary"}
            await db.commit()
            await db.refresh(run4)
            auto = await service.record_run_finished(
                s4.id, run4.id, status="done"
            )
            # 新规则：每轮 run 结束只记进度事件，不自动产出 ready 报告/不推 review_ready
            assert auto is None
            detail4 = await service.get_task(user, str(task4.id))
            assert detail4["stage"] == "working"
            assert all(
                row["state"] != "ready" for row in detail4["reports"]
            )
            # 显式提交 ready 报告之后才进入待审阅
            await service.submit_report(
                task4,
                TaskReportIn(state="ready", summary="auto report summary"),
                source="worker",
            )
            detail4 = await service.get_task(user, str(task4.id))
            assert detail4["stage"] == "review_ready"

            # 列表过滤/搜索/时间线
            listed = await service.list_tasks(user, stage="review_ready", q="Auto")
            assert listed["total"] == 1 and listed["items"][0]["title"] == "Auto report"
            timeline = await service.timeline(user, str(task4.id))
            assert timeline["events"][0]["type"] == "task/created"
            assert timeline["has_more"] is False

            # Amy 摘要只给摘要/证据/注意力，不给全量 trace/prompt
            summary = await service.amy_task_summary(user, str(task4.id))
            assert summary["title"] == "Auto report"
            assert summary["summary"] == "auto report summary"
            assert "events" not in summary and "goal" not in summary
            assert summary["build_session_id"] == str(s4.id)

    _with_db(monkeypatch, run)


def test_pa_context_ref_permission_denied_and_attachment_context(monkeypatch, tmp_path):
    async def run(factory):
        seed = await _seed(factory, tmp_path)

        async with factory() as db:
            user = await db.get(User, seed.user.id)
            # 另一个无权限用户创建任务引用该 KB 文档 -> 403
            other = User(
                name=f"pa-other-{uuid.uuid4().hex[:6]}",
                password="x",
                role_id=1,
                is_active=True,
                token_version=0,
            )
            db.add(other)
            await db.flush()
            other_ws = BuildWorkspace(
                user_id=other.id,
                name="Other Repo",
                path=str(tmp_path / "other"),
                root_path=str(tmp_path / "other"),
                slug=f"pa-other-{uuid.uuid4().hex[:6]}",
                capabilities={},
                meta={"managed": True},
            )
            (tmp_path / "other").mkdir(parents=True, exist_ok=True)
            db.add(other_ws)
            await db.commit()
            await db.refresh(other)
            await db.refresh(other_ws)
            service = PaTaskService(db)
            with pytest.raises(HTTPException) as denied:
                await service._create_task(
                    other,
                    TaskSpecIn(
                        title="Denied",
                        goal="Read other kb",
                        project_ref={"project_id": str(other_ws.id)},
                        context_refs=[{"type": "kb_document", "document_id": str(seed.kb_doc.id)}],
                    ),
                    start=False,
                )
            assert denied.value.status_code == 403
            # 权限拒绝时不能留下任务行
            count = (
                await db.execute(
                    select(PaTask).where(PaTask.title == "Denied")
                )
            ).scalars().all()
            assert count == []

            # 合法授权任务保存 context_refs + context_text，可走 context_read 分页
            task = await service._create_task(
                user,
                TaskSpecIn(
                    title="Read KB",
                    goal="Use explicit doc",
                    project_ref={"project_id": str(seed.workspace.id)},
                    context_refs=[
                        {"type": "kb_document", "document_id": str(seed.kb_doc.id)}
                    ],
                ),
                start=False,
            )
            loaded = await db.get(PaTask, task.id)
            assert loaded.context_refs[0]["type"] == "kb_document"
            page = await service.context_read(loaded, ContextReadIn(offset=0, limit=20))
            assert page["total"] > 20 and page["has_more"] is True
            assert "PA explicit context snippet" in page["text"] + (
                await service.context_read(loaded, ContextReadIn(offset=20, limit=4000))
            )["text"]
            assert page["refs"][0]["source_hash"]

    _with_db(monkeypatch, run)


def test_pa_attention_bridge_approval_question_timeout_and_amy_respond(monkeypatch, tmp_path):
    async def run(factory):
        seed = await _seed(factory, tmp_path, with_kb=False)
        monkeypatch.setattr(pa_bridge, "async_session", lambda: _Ctx(factory))
        async with factory() as db:
            user = await db.get(User, seed.user.id)
            service = PaTaskService(db)
            sup = FakeSupervisor()
            task = await service._create_task(
                user,
                TaskSpecIn(title="Needs approval", goal="Run risky tool", project_ref={"project_id": str(seed.workspace.id)}),
                start=True,
                supervisor=sup,
            )
            detail = await service.get_task(user, str(task.id))
            sid = uuid.UUID(detail["build_session_id"])
            build = BuildService(db)

            approval = await build.create_interaction(
                sid,
                None,
                kind="approval",
                request_id="req-approval-1",
                payload={
                    "toolName": "bash",
                    "callId": "call-1",
                    "details": {
                        "name": "bash",
                        "arguments": {"command": "rm -rf build"},
                        "summary": "rm -rf build",
                    },
                },
            )
            await pa_bridge.on_interaction_created(sid, approval)
            await pa_bridge.on_interaction_created(sid, approval)  # 幂等
            att_list = await service.list_attention(user, status="pending")
            assert att_list["total"] == 1
            attention = att_list["items"][0]
            assert attention["kind"] == "approval"
            assert "rm -rf build" in attention["human_action"]
            assert attention["details"]["details"]["arguments"]["command"] == "rm -rf build"
            assert attention["reply_to"] == str(approval.id)
            assert attention["task_title"] == "Needs approval"
            notifications = await service.list_notifications(user, status="pending")
            assert sum(1 for n in notifications["items"] if n["attention_id"] == attention["id"]) == 1
            detail = await service.get_task(user, str(task.id))
            assert detail["stage"] == "needs_you"
            assert detail["stage_detail"] == "approval"
            assert detail["allowed_actions"] == ["answer", "stop"]

            answered = await service.respond_attention(
                user,
                attention["id"],
                AttentionRespondIn(outcome="allowed-once"),
                supervisor=sup,
            )
            assert answered["status"] == "answered"
            assert answered["response"] == {"outcome": "allowed-once"}
            assert sup.responded[-1][0] == str(sid)
            assert sup.responded[-1][1] == str(approval.id)
            assert sup.responded[-1][2] == {"outcome": "allowed-once"}
            notes_after = await service.list_notifications(user)
            note = next(n for n in notes_after["items"] if n["attention_id"] == attention["id"])
            assert note["status"] == "withdrawn"
            # 再次回答 -> 409
            with pytest.raises(HTTPException) as again:
                await service.respond_attention(
                    user, attention["id"], AttentionRespondIn(outcome="rejected"), supervisor=sup
                )
            assert again.value.status_code == 409

            # 提问：结构化选项 + 自定义回答映射回 Build answers
            question = await build.create_interaction(
                sid,
                None,
                kind="question",
                request_id="req-q-1",
                payload={
                    "questions": [
                        {
                            "id": "q1",
                            "header": "Scope",
                            "question": "Which branch?",
                            "options": [{"label": "main"}, {"label": "dev"}],
                        }
                    ]
                },
            )
            await pa_bridge.on_interaction_created(sid, question)
            q_att = next(
                item
                for item in (await service.list_attention(user, status="pending"))["items"]
                if item["reply_to"] == str(question.id)
            )
            assert q_att["kind"] == "question"
            assert q_att["human_action"] == "Which branch?"
            assert q_att["options"] == [{"label": "main"}, {"label": "dev"}]
            await service.respond_attention(
                user, q_att["id"], AttentionRespondIn(answer="feature-x"), supervisor=sup
            )
            assert sup.responded[-1][2] == {
                "answers": [{"id": "q1", "selected": [], "custom": "feature-x"}]
            }

            # 超时 hook -> expired + 通知撤回
            q2 = await build.create_interaction(
                sid,
                None,
                kind="question",
                request_id="req-q-timeout",
                payload={"questions": [{"id": "q2", "question": "Continue?"}]},
            )
            await pa_bridge.on_interaction_created(sid, q2)
            att2 = next(
                item
                for item in (await service.list_attention(user, status="pending"))["items"]
                if item["reply_to"] == str(q2.id)
            )
            await pa_bridge.on_interaction_closed(sid, q2.id, status="timed_out")
            row2 = await db.get(PaAttention, uuid.UUID(att2["id"]))
            await db.refresh(row2)
            assert row2.status == "expired"
            n2 = next(
                n for n in (await service.list_notifications(user))["items"] if n["attention_id"] == att2["id"]
            )
            assert n2["status"] == "withdrawn"

            # Build UI 回答 hook 也写回同一注意力
            q3 = await build.create_interaction(
                sid,
                None,
                kind="approval",
                request_id="req-build-ui",
                payload={"toolName": "bash", "details": {"summary": "x"}},
            )
            await pa_bridge.on_interaction_created(sid, q3)
            att3 = next(
                item
                for item in (await service.list_attention(user, status="pending"))["items"]
                if item["reply_to"] == str(q3.id)
            )
            await pa_bridge.on_interaction_answered(sid, q3, {"outcome": "rejected"})
            row3 = await db.get(PaAttention, uuid.UUID(att3["id"]))
            await db.refresh(row3)
            assert row3.status == "answered" and row3.response == {"outcome": "rejected"}

            # 证据追加
            evidence = await service.add_evidence(
                task,
                EvidenceIn(kind="test", ref="pytest -q", hash="a" * 64, summary="passed"),
            )
            assert evidence["kind"] == "test" and evidence["hash"] == "a" * 64
            evs = (
                await db.execute(
                    select(PaEvidence).where(PaEvidence.task_id == task.id)
                )
            ).scalars().all()
            assert len(evs) == 1

            # 审批减负指标与回执：全部来自既有 PaAttention 行，不新增表
            summary = await service.attention_summary(user, days=7, receipts_limit=10)
            metrics = summary["metrics"]
            assert summary["window_days"] == 7
            assert metrics["pending_total"] == 0
            assert metrics["pending_by_kind"] == {}
            assert metrics["resolved_window"] == 4
            assert metrics["approval_resolved_window"] == 2
            assert metrics["approval_outcomes_window"] == {
                "allowed-once": 1,
                "rejected": 1,
                "cancelled": 0,
            }
            assert metrics["median_approval_response_seconds_window"] is not None
            receipts = summary["receipts"]
            assert len(receipts) == 4
            assert all(item["status"] != "pending" for item in receipts)
            assert any(
                item["kind"] == "approval"
                and (item.get("response") or {}).get("outcome") == "rejected"
                for item in receipts
            )
            assert any(item.get("task_title") == "Needs approval" for item in receipts)

    _with_db(monkeypatch, run)


def test_pa_amy_memory_gate_and_agent_tool_auth(monkeypatch, tmp_path):
    monkeypatch.setenv("AMETRINE_PA_WORKER_SLOTS", "10")

    async def run(factory):
        seed = await _seed(factory, tmp_path, with_kb=False)
        async with factory() as db:
            user = await db.get(User, seed.user.id)
            # personal tenant/ledger for Amy memory gate
            tenant = Tenant(name=f"pa-mem-{uuid.uuid4().hex[:6]}", mode="personal")
            db.add(tenant)
            await db.flush()
            db.add(TenantMember(tenant_id=tenant.id, user_id=user.id, role="owner"))
            user.personal_tenant_id = tenant.id
            await db.commit()
            await db.refresh(user)

            service = PaTaskService(db)
            proposed = await service.amy_propose_task(
                user,
                AmyProposeIn(message="修复登录问题\n需要跑测试", project_id=str(seed.workspace.id)),
            )
            assert proposed["spec"]["title"] == "修复登录问题"
            assert proposed["spec"]["goal"].startswith("修复登录问题")
            assert proposed["project"]["id"] == str(seed.workspace.id)
            assert proposed["spec"]["context_refs"] == []

            sup = FakeSupervisor()
            task = await service._create_task(
                user, TaskSpecIn.model_validate(proposed["spec"]), start=True, supervisor=sup
            )
            detail = await service.get_task(user, str(task.id))
            assert detail["stage"] == "working"
            assert detail["build_session_id"]
            assert "PERSONAL" not in sup.started[-1]["prompt"]
            assert sup.started[-1].get("context_text", "") == ""

            # 记忆门：未确认拒绝；确认后只写 personal ledger 并留审计
            with pytest.raises(HTTPException) as no_confirm:
                await service.amy_memory_write(
                    user, AmyMemoryIn(text="记住我喜欢 pytest", confirm=False)
                )
            assert no_confirm.value.status_code == 422
            written = await service.amy_memory_write(
                user, AmyMemoryIn(text="记住我喜欢 pytest", why="user said keep", confirm=True)
            )
            assert written["ok"] is True
            assert written["event"]["source"] == "amy"
            assert written["event"]["text"] == "记住我喜欢 pytest"
            ledger = (
                await db.execute(
                    select(PersonalLedger).where(PersonalLedger.tenant_id == tenant.id)
                )
            ).scalars().all()
            assert len(ledger) == 1
            audits = (
                await db.execute(
                    select(PluginAudit).where(PluginAudit.profile == "pa-amy")
                )
            ).scalars().all()
            assert len(audits) == 1 and audits[0].action == "memory_write"

            # 确认写入的 note 必须被记忆门当作稳定记忆，并能进入 context_for
            from src.personal.service import PersonalService

            personal = PersonalService(db)
            memory = await personal.memory(tenant.id)
            by_id = {item["event_id"]: item for item in memory["items"]}
            event_id = written["event"]["id"]
            assert by_id[event_id]["phase"] == "stable"
            assert "kept" in by_id[event_id]["reasons"]
            context = await personal.context_for(user)
            assert event_id in context["event_ids"]
            assert event_id in context["prompt"]

            # 召回 API：只给预览字段；按目标召回可带出确认记忆
            recalled = await pa_memory_recall(
                q="按我喜欢的方式跑 pytest", limit=6, user=user, db=db
            )
            assert recalled["count"] == 1
            assert recalled["items"][0]["event_id"] == event_id
            assert recalled["items"][0]["phase"] == "stable"
            assert "text" not in recalled["items"][0]

            # Amy 任务提案不再自动召回记忆塞入 context_refs
            proposed_with_memory = await service.amy_propose_task(
                user, AmyProposeIn(message="按我喜欢的方式跑 pytest", project_id=str(seed.workspace.id))
            )
            assert proposed_with_memory["spec"]["context_refs"] == []

            # 未显式选择引用时，任务不自动带入记忆，也不生成 memory_snapshot
            sup_memory = FakeSupervisor()
            memory_task = await service._create_task(
                user,
                TaskSpecIn.model_validate(proposed_with_memory["spec"]),
                start=True,
                supervisor=sup_memory,
            )
            memory_detail = await service.get_task(user, str(memory_task.id))
            assert "memory_snapshot" not in memory_detail["meta"]
            assert not sup_memory.started[-1]["context_refs"]
            assert "记住我喜欢 pytest" not in sup_memory.started[-1]["context_text"]
            # 显式选择记忆引用仍按原语义解析并固化快照
            explicit_task = await service._create_task(
                user,
                TaskSpecIn(
                    title="显式记忆",
                    goal="按我喜欢的方式跑 pytest",
                    project_ref={"project_id": str(seed.workspace.id)},
                    context_refs=[{"type": "personal_quote", "event_id": event_id}],
                ),
                start=True,
                supervisor=sup_memory,
            )
            explicit_detail = await service.get_task(user, str(explicit_task.id))
            snapshot = explicit_detail["meta"]["memory_snapshot"]
            assert snapshot[0]["event_id"] == event_id
            assert "pytest" in snapshot[0]["excerpt"]
            assert snapshot[0]["hash"] == written["event"]["hash"]
            assert "记住我喜欢 pytest" in sup_memory.started[-1]["context_text"]
            assert sup_memory.started[-1]["context_refs"][0]["type"] == "personal_quote"

            # agent token 鉴权：grant 绑定 BuildSession -> task；无效 token 拒绝
            sid = uuid.UUID(detail["build_session_id"])
            grant = await gateway.issue_runtime_grant(
                db,
                user,
                session_id=str(sid),
                extra_scopes=("pa:agent",),
            )

            def _req(token: str) -> Request:
                headers = [(b"authorization", f"Bearer {token}".encode())]
                return Request({"type": "http", "headers": headers})

            _g, _u, session, resolved = await _agent_task(_req(grant.token), db)
            assert session.id == sid and resolved.id == task.id
            with pytest.raises(HTTPException) as bad_token:
                await _agent_task(_req("not-a-token"), db)
            assert bad_token.value.status_code == 401
            # 非任务会话的 token -> 404
            plain = await BuildService(db).create_session(
                user, title="plain", kind="build", workspace_id=str(seed.workspace.id)
            )
            plain_grant = await gateway.issue_runtime_grant(
                db,
                user,
                session_id=str(plain.id),
                extra_scopes=("pa:agent",),
            )
            with pytest.raises(HTTPException) as not_task:
                await _agent_task(_req(plain_grant.token), db)
            assert not_task.value.status_code == 404
            from src.capability.service import CapabilityService

            await CapabilityService(db).revoke_jti(grant.jti, reason="test_done")
            await CapabilityService(db).revoke_jti(plain_grant.jti, reason="test_done")
            gateway.revoke_grant(grant.token)
            gateway.revoke_grant(plain_grant.token)

            # agent 侧工具对应 service 操作：报告/注意力/上下文分页读/证据 均落到 task
            loaded_task = await db.get(PaTask, task.id)
            report = await service.submit_report(
                loaded_task, TaskReportIn(state="waiting", summary="need answer"), source="worker"
            )
            assert report["state"] == "waiting"
            att = await service.create_attention(
                loaded_task,
                {"kind": "question", "human_action": "继续吗？", "options": ["yes", "no"]},
            )
            assert att["kind"] == "question" and att["status"] == "pending"
            ctx = await service.context_read(loaded_task, ContextReadIn())
            assert ctx["total"] == 0 and ctx["has_more"] is False
            ev = await service.add_evidence(loaded_task, EvidenceIn(kind="note", summary="worker note"))
            assert ev["kind"] == "note"
            await service.withdraw_notification(user, (await service.list_notifications(user))["items"][0]["id"])
            assert any(
                item["status"] == "withdrawn"
                for item in (await service.list_notifications(user))["items"]
            )

    _with_db(monkeypatch, run)


def test_pa_memory_core_propose_carries_memory_item_and_blocks_withheld(monkeypatch, tmp_path):
    from src.build.context import ContextResolver
    from src.personal.projection import MemoryProjection

    async def run(factory):
        seed = await _seed(factory, tmp_path, with_kb=False)
        async with factory() as db:
            user = await db.get(User, seed.user.id)
            tenant = Tenant(name=f"pa-mem-core-{uuid.uuid4().hex[:6]}", mode="personal")
            db.add(tenant)
            await db.flush()
            db.add(TenantMember(tenant_id=tenant.id, user_id=user.id, role="owner"))
            user.personal_tenant_id = tenant.id
            await db.commit()
            await db.refresh(user)

            projection = MemoryProjection(db)
            item = await projection.remember(
                tenant.id,
                actor="me",
                text="整理报告时先给结论再展开细节",
                memory_type="preference",
                evidence=[
                    {
                        "source_kind": "message",
                        "source_id": "msg-memory-core-1",
                        "quote": "整理报告时先给结论再展开细节",
                    }
                ],
            )
            service = PaTaskService(db)
            recalled = await pa_memory_recall(q="整理报告", limit=6, user=user, db=db)
            assert recalled["count"] >= 1
            first = recalled["items"][0]
            assert first["memory_id"] == item.id
            assert first["event_id"] == "msg-memory-core-1"
            assert first["kind"] == "preference" and first["phase"] == "active"

            proposed = await service.amy_propose_task(
                user, AmyProposeIn(message="整理报告", project_id=str(seed.workspace.id))
            )
            # 提案不再自动注入记忆；
            assert proposed["spec"]["context_refs"] == []

            # 显式选择 memory_item 仍可解析并固化快照
            sup = FakeSupervisor()
            task = await service._create_task(
                user,
                TaskSpecIn(
                    title=proposed["spec"]["title"],
                    goal=proposed["spec"]["goal"],
                    project_ref=proposed["spec"]["project_ref"],
                    context_refs=[{"type": "memory_item", "memory_id": item.id}],
                ),
                start=True,
                supervisor=sup,
            )
            detail = await service.get_task(user, str(task.id))
            assert detail["context_refs"][0]["type"] == "memory_item"
            stored = await db.get(PaTask, task.id)
            assert "先给结论" in (stored.context_text or "")
            assert "先给结论" in sup.started[-1]["context_text"]
            assert sup.started[-1]["context_refs"][0]["type"] == "memory_item"
            snapshot = detail["meta"]["memory_snapshot"]
            assert snapshot[0]["memory_id"] == item.id
            assert snapshot[0]["event_id"] == item.id
            assert "先给结论" in snapshot[0]["excerpt"]

            # 旧版已渲染提案把 citation_id 写成 personal_quote.event_id：兼容可解析
            legacy = await ContextResolver(db).resolve(
                user, [{"type": "personal_quote", "event_id": "msg-memory-core-1"}]
            )
            assert "先给结论" in legacy["text"]

            # 非 active 不可引用，也不因兼容路径泄露
            await projection.withhold(tenant.id, item.id, actor="me")
            for ref in (
                {"type": "memory_item", "memory_id": item.id},
                {"type": "personal_quote", "event_id": "msg-memory-core-1"},
            ):
                with pytest.raises(HTTPException) as denied:
                    await ContextResolver(db).resolve(user, [ref])
                assert denied.value.status_code == 403

    _with_db(monkeypatch, run)


def test_pa_task_network_override_validation_and_persistence(monkeypatch, tmp_path):
    async def run(factory):
        seed = await _seed(factory, tmp_path, with_kb=False)
        async with factory() as db:
            service = PaTaskService(db)
            user = seed.user
            project_ref = {"project_id": str(seed.workspace.id), "workspace_mode": "existing"}

            # allowlist 空 hosts / 非法 host / 未知 mode 拒绝，且不落任务
            for bad in (
                {"mode": "allowlist", "hosts": []},
                {"mode": "allowlist", "hosts": ["https://example.com/x"]},
            ):
                with pytest.raises(HTTPException) as exc:
                    await service._create_task(
                        user,
                        TaskSpecIn(
                            title="bad-net",
                            goal="bad",
                            project_ref=project_ref,
                            network=bad,
                        ),
                        start=False,
                    )
                assert exc.value.status_code == 422
            with pytest.raises(ValidationError):
                TaskSpecIn(
                    title="bad-mode",
                    goal="bad",
                    project_ref=project_ref,
                    network={"mode": "raw", "hosts": []},
                )
            remaining = (
                await db.execute(select(PaTask).where(PaTask.user_id == user.id))
            ).scalars().all()
            assert remaining == []

            # 缺省 network = 继承项目：不写会话级 capabilities 覆盖
            inherited = await service._create_task(
                user,
                TaskSpecIn(
                    title="inherit-net",
                    goal="inherit project capabilities",
                    project_ref=project_ref,
                ),
                start=False,
            )
            await db.refresh(inherited)
            assert inherited.network is None
            inherit_session = await db.get(BuildSession, inherited.build_session_id)
            assert "capabilities" not in (inherit_session.meta or {})
            inherited_detail = await service.get_task(user, str(inherited.id))
            assert inherited_detail["network"] is None

            # 显式 full：规范化 hosts=[]，写任务列/会话覆盖/事件/审计/导出
            full_task = await service._create_task(
                user,
                TaskSpecIn(
                    title="full-net",
                    goal="fetch public web",
                    project_ref=project_ref,
                    network={"mode": "full", "hosts": ["ignored.example.com"]},
                ),
                start=False,
            )
            await db.refresh(full_task)
            assert full_task.network == {"mode": "full", "hosts": []}
            full_session = await db.get(BuildSession, full_task.build_session_id)
            assert "capabilities" not in (full_session.meta or {})
            detail = await service.get_task(user, str(full_task.id))
            assert detail["network"] == {"mode": "full", "hosts": []}

            created_events = (
                await db.execute(
                    select(PaTaskEvent).where(
                        PaTaskEvent.task_id == full_task.id,
                        PaTaskEvent.type == "task/created",
                    )
                )
            ).scalars().all()
            assert created_events
            assert created_events[0].payload["network"] == {
                "mode": "full",
                "hosts": [],
            }
            audits = (
                await db.execute(
                    select(PluginAudit).where(
                        PluginAudit.profile == "pa",
                        PluginAudit.action == "task_network",
                        PluginAudit.target == str(full_task.id),
                    )
                )
            ).scalars().all()
            assert len(audits) == 1
            assert audits[0].detail["network"] == {"mode": "full", "hosts": []}
            assert audits[0].detail["confirm"] is True

            exported = await service.export_task(user, str(full_task.id))
            spec_rows = [
                json.loads(line)
                for line in exported.splitlines()
                if line.strip()
            ]
            task_spec = next(
                row["spec"] for row in spec_rows if row.get("type") == "task"
            )
            assert task_spec["network"] == {"mode": "full", "hosts": []}

            # 显式 allowlist：主机规范化并保留（仅任务会话覆盖）
            allow_task = await service._create_task(
                user,
                TaskSpecIn(
                    title="allow-net",
                    goal="fetch allowlisted web",
                    project_ref=project_ref,
                    network={
                        "mode": "allowlist",
                        "hosts": ["Example.COM", "example.com", "docs.example.com:443"],
                    },
                ),
                start=True,
                supervisor=FakeSupervisor(),
            )
            await db.refresh(allow_task)
            assert allow_task.network == {
                "mode": "allowlist",
                "hosts": ["example.com", "docs.example.com:443"],
            }
            allow_session = await db.get(BuildSession, allow_task.build_session_id)
            # dsh 原生权限下任务网络字段仅作为历史字段保存在任务上，不再覆盖会话权限
            assert "capabilities" not in (allow_session.meta or {})

            # Amy propose 返回 project.capabilities，spec.network 默认 None
            proposed = await service.amy_propose_task(
                user, AmyProposeIn(message="找几篇文章")
            )
            assert proposed["spec"]["network"] is None
            assert proposed["project"]["capabilities"] == {
                "permission": "workspace-write",
            }

    _with_db(monkeypatch, run)
