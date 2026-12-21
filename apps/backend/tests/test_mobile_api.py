"""移动端受限 API：收件箱/任务投影、注意力回答、任务控制与越权边界。"""

from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.build import service as build_service_module
from src.config import postgre_addr
from src.mobile.auth import MobileContext, hash_mobile_token
from src.mobile.controller import (
    mobile_inbox,
    mobile_me,
    mobile_respond_attention,
    mobile_task_control,
    mobile_task_detail,
    mobile_tasks,
)
from src.models import (
    Base,
    BuildSession,
    BuildWorkspace,
    MobileDevice,
    PaAttention,
    PaNotification,
    PaTask,
    PluginAudit,
    Role,
    User,
)
from src.pa.dto import (
    AttentionRespondIn,
    AttentionToolIn,
    TaskControlIn,
    TaskReportIn,
    TaskSpecIn,
)
from src.pa.service import PaTaskService


async def _noop_record(**kwargs):
    return None


def _with_db(monkeypatch, callback):
    monkeypatch.setattr(build_service_module.activity, "record", _noop_record)
    schema = f"test_mobile_api_{uuid.uuid4().hex[:8]}"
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


async def _seed(factory, tmp_path: Path):
    async with factory() as db:
        db.add(Role(id=1, name="user"))
        await db.flush()
        user = User(
            name=f"mapi-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=1,
            is_active=True,
            token_version=0,
        )
        other = User(
            name=f"mapi-other-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=1,
            is_active=True,
            token_version=0,
        )
        db.add_all([user, other])
        await db.flush()
        ws = BuildWorkspace(
            user_id=user.id,
            name="Mobile Repo",
            path=str(tmp_path),
            root_path=str(tmp_path),
            slug=f"mobile-{uuid.uuid4().hex[:6]}",
            capabilities={},
            meta={"managed": True},
        )
        db.add(ws)
        await db.commit()
        await db.refresh(user)
        await db.refresh(other)
        await db.refresh(ws)
        token = "amtm_" + uuid.uuid4().hex + uuid.uuid4().hex
        device = MobileDevice(
            user_id=user.id,
            name="Phone",
            token_hash=hash_mobile_token(token),
            token_version=0,
        )
        db.add(device)
        await db.commit()
        await db.refresh(device)
        return SimpleNamespace(
            user=user, other=other, workspace=ws, device=device, token=token
        )


async def _ctx(factory, user_id: int, device_id):
    async with factory() as db:
        user = await db.get(User, user_id)
        device = await db.get(MobileDevice, device_id)
        return MobileContext(user=user, device=device)


def _all_text_keys(value) -> set[str]:
    keys: set[str] = set()
    if isinstance(value, dict):
        for k, v in value.items():
            keys.add(str(k))
            keys |= _all_text_keys(v)
    elif isinstance(value, list):
        for item in value:
            keys |= _all_text_keys(item)
    return keys


def test_mobile_api_projection_attention_control_and_scope(monkeypatch, tmp_path):
    async def run(factory):
        seed = await _seed(factory, tmp_path)
        async with factory() as db:
            user = await db.get(User, seed.user.id)
            service = PaTaskService(db)
            task = await service._create_task(
                user,
                TaskSpecIn(
                    title="Report task",
                    goal="deliver report",
                    project_ref={"project_id": str(seed.workspace.id)},
                    deliverable_preset="report",
                ),
                start=False,
            )
            # 注入敏感字段，验证投影不泄露
            task.context_text = "SECRET_CONTEXT"
            task.context_refs = [
                {
                    "type": "local_file",
                    "root_id": "root-1",
                    "path": "secret.md",
                    "label": "本地文件 secret.md",
                }
            ]
            task.meta = {**(task.meta or {}), "secret_key": "HIDDEN_META"}
            await db.commit()
            attention = await service.create_attention(
                task,
                AttentionToolIn(
                    kind="question",
                    human_action="选择方案 A 还是 B",
                    options=[{"value": "a", "label": "A"}],
                    details={"questions": [{"id": "q1", "question": "选哪个"}]},
                ),
            )
            attention_id = attention["id"]

            queued = await service._create_task(
                user,
                TaskSpecIn(
                    title="Queued task",
                    goal="wait",
                    project_ref={"project_id": str(seed.workspace.id)},
                ),
                start=False,
            )
            queued_id = str(queued.id)

        ctx = await _ctx(factory, seed.user.id, seed.device.id)
        other_ctx = await _ctx(factory, seed.other.id, seed.device.id)
        other_ctx = MobileContext(user=other_ctx.user, device=ctx.device)

        async with factory() as db:
            me = await mobile_me(ctx=ctx)
            assert me["user"]["id"] == seed.user.id
            assert me["device"]["id"] == str(seed.device.id)
            assert "hash" not in json.dumps(me)

            inbox = await mobile_inbox(ctx=ctx, db=db)
            assert [a["id"] for a in inbox["attentions"]] == [attention_id]
            att = inbox["attentions"][0]
            assert att["human_action"] == "选择方案 A 还是 B"
            assert att["task_title"] == "Report task"
            assert att["task_stage"] == "needs_you"
            assert [t["id"] for t in inbox["tasks"]] and "tasks" in inbox
            raw_inbox = json.dumps(inbox, ensure_ascii=False)
            for forbidden in (
                "SECRET_CONTEXT",
                "secret.md",
                "HIDDEN_META",
                str(tmp_path),
                "context_refs",
                "root_path",
                "details",
            ):
                assert forbidden not in raw_inbox, forbidden

            listing = await mobile_tasks(
                stage=None, limit=20, offset=0, ctx=ctx, db=db
            )
            assert listing["total"] == 2 and listing["items"]
            assert set(listing["items"][0]) >= {
                "id",
                "title",
                "stage",
                "allowed_actions",
                "latest_report",
            }
            assert _all_text_keys(listing).isdisjoint(
                {"context_text", "meta", "origin", "project_ref", "context_refs"}
            )

            detail = await mobile_task_detail(
                task_id=str(task.id), ctx=ctx, db=db
            )
            assert detail["id"] == str(task.id)
            assert detail["goal"] == "deliver report"
            assert detail["deliverable_contract"]["preset"] == "report"
            assert detail["allowed_actions"] == ["answer", "stop"]
            forbidden_keys = {
                "context_text",
                "meta",
                "origin",
                "project_ref",
                "context_refs",
                "inputs",
                "reports",
            }
            assert _all_text_keys(detail).isdisjoint(forbidden_keys)
            raw_detail = json.dumps(detail, ensure_ascii=False)
            for forbidden in ("SECRET_CONTEXT", "secret.md", "HIDDEN_META", str(tmp_path)):
                assert forbidden not in raw_detail, forbidden

        # 他人不能读取/回答/控制
        async with factory() as db:
            with pytest.raises(HTTPException) as foreign_detail:
                await mobile_task_detail(
                    task_id=str(task.id), ctx=other_ctx, db=db
                )
            assert foreign_detail.value.status_code == 404
            with pytest.raises(HTTPException) as foreign_respond:
                await mobile_respond_attention(
                    attention_id=attention_id,
                    body=AttentionRespondIn(answer="x"),
                    ctx=other_ctx,
                    db=db,
                    supervisor=SimpleNamespace(),
                )
            assert foreign_respond.value.status_code == 404
            with pytest.raises(HTTPException) as foreign_control:
                await mobile_task_control(
                    task_id=queued_id,
                    body=TaskControlIn(action="stop"),
                    ctx=other_ctx,
                    db=db,
                    supervisor=SimpleNamespace(),
                )
            assert foreign_control.value.status_code == 404

        # 回答注意力：走既有服务，通知撤回
        async with factory() as db:
            answered = await mobile_respond_attention(
                attention_id=attention_id,
                body=AttentionRespondIn(answer="方案 A"),
                ctx=ctx,
                db=db,
                supervisor=SimpleNamespace(),
            )
            assert answered["status"] == "answered"
            assert answered["id"] == attention_id
            row = await db.get(PaAttention, uuid.UUID(attention_id))
            assert row.status == "answered"
            assert row.response == {"answer": "方案 A"}
            notif = (
                await db.execute(
                    select(PaNotification).where(
                        PaNotification.attention_id == row.id
                    )
                )
            ).scalar_one()
            assert notif.status == "withdrawn"

        # 非法阶段动作 409
        async with factory() as db:
            with pytest.raises(HTTPException) as not_allowed:
                await mobile_task_control(
                    task_id=queued_id,
                    body=TaskControlIn(action="continue"),
                    ctx=ctx,
                    db=db,
                    supervisor=SimpleNamespace(),
                )
            assert not_allowed.value.status_code == 409

        # done：preflight 未通过 409；显式忽略原因才放行并留痕
        async with factory() as db:
            service = PaTaskService(db)
            task_row = await db.get(PaTask, task.id)
            await service.submit_report(
                task_row,
                TaskReportIn(state="ready", summary="done", evidence={}),
                source="worker",
            )
        async with factory() as db:
            detail = await mobile_task_detail(
                task_id=str(task.id), ctx=ctx, db=db
            )
            assert detail["stage"] == "review_ready"
            assert detail["latest_report"]["state"] == "ready"
            assert "done" in detail["allowed_actions"]
            assert detail["preflight"]["ok"] is False
            assert any(
                item["code"] == "missing_artifacts"
                for item in detail["preflight"]["findings"]
            )
            with pytest.raises(HTTPException) as blocked:
                await mobile_task_control(
                    task_id=str(task.id),
                    body=TaskControlIn(action="done"),
                    ctx=ctx,
                    db=db,
                    supervisor=SimpleNamespace(),
                )
            assert blocked.value.status_code == 409
            assert "交付前检查未通过" in blocked.value.detail

            done = await mobile_task_control(
                task_id=str(task.id),
                body=TaskControlIn(
                    action="done",
                    meta={"preflight_override_reason": "先交付，报告后补"},
                ),
                ctx=ctx,
                db=db,
                supervisor=SimpleNamespace(),
            )
            assert done["stage"] == "done"
            row = await db.get(PaTask, task.id)
            assert (row.meta or {}).get("preflight_waived", {}).get("reason") == (
                "先交付，报告后补"
            )
            audits = (
                await db.execute(
                    select(PluginAudit).where(
                        PluginAudit.profile == "pa-delivery",
                        PluginAudit.action == "preflight_waive",
                        PluginAudit.target == str(task.id),
                    )
                )
            ).scalars().all()
            assert len(audits) == 1

    _with_db(monkeypatch, run)


def test_mobile_build_bound_attention_routes_supervisor(monkeypatch, tmp_path):
    class FakeSupervisor:
        def __init__(self):
            self.responded: list[tuple] = []

        async def respond_interaction(self, user, session_id, interaction_id, response):
            self.responded.append((user.id, session_id, interaction_id, response))
            return {"ok": True, "response": response}

    async def run(factory):
        seed = await _seed(factory, tmp_path)
        async with factory() as db:
            user = await db.get(User, seed.user.id)
            service = PaTaskService(db)
            task = await service._create_task(
                user,
                TaskSpecIn(
                    title="Build-bound",
                    goal="approve",
                    project_ref={"project_id": str(seed.workspace.id)},
                ),
                start=False,
            )
            session = BuildSession(
                workspace_id=seed.workspace.id,
                user_id=user.id,
                title="Build session",
                kind="build",
                status="waiting",
            )
            db.add(session)
            await db.flush()
            session.task_id = task.id
            task.build_session_id = session.id
            await db.commit()
            attention = await service.create_attention(
                task,
                AttentionToolIn(
                    kind="question",
                    human_action="模型有一个问题",
                    reply_to="interaction-1",
                    details={"questions": [{"id": "q1", "question": "继续吗"}]},
                ),
            )
            attention_id = attention["id"]
            session_id = str(session.id)

        ctx = await _ctx(factory, seed.user.id, seed.device.id)
        supervisor = FakeSupervisor()
        async with factory() as db:
            answered = await mobile_respond_attention(
                attention_id=attention_id,
                body=AttentionRespondIn(answer="继续"),
                ctx=ctx,
                db=db,
                supervisor=supervisor,
            )
            assert answered["status"] == "answered"
        assert len(supervisor.responded) == 1
        uid, sid, reply_to, response = supervisor.responded[0]
        assert uid == seed.user.id
        assert sid == session_id and reply_to == "interaction-1"
        assert response == {
            "answers": [{"id": "q1", "selected": [], "custom": "继续"}]
        }
        async with factory() as db:
            row = await db.get(PaAttention, uuid.UUID(attention_id))
            assert row.status == "answered"

    _with_db(monkeypatch, run)
