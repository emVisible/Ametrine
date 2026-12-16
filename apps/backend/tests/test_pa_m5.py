"""PA M5: timeline/evidence replay, JSONL export redaction, retention cleanup."""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timedelta, timezone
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
    BuildWorkspace,
    PaTask,
    PluginAudit,
    Role,
    User,
)
from src.pa.dto import AttentionRespondIn, EvidenceIn, TaskReportIn, TaskSpecIn
from src.pa.export import parse_export_records, replay_summary
from src.pa.service import PaTaskService


async def _noop_record(**kwargs):
    return None


def _with_db(monkeypatch, callback):
    from src.build import service as build_service_module

    monkeypatch.setattr(build_service_module.activity, "record", _noop_record)
    schema = f"test_pa_m5_{uuid.uuid4().hex[:8]}"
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
    async def start_turn(self, user, session_id, prompt, attachments=None, *, mode="queue", **kwargs):
        return {"run_id": str(uuid.uuid4()), "session_id": session_id}

    async def cancel_session(self, user, session_id):
        return {"ok": True}


async def _seed(factory, tmp_path: Path):
    async with factory() as db:
        db.add(Role(id=1, name="user"))
        await db.flush()
        user = User(
            name=f"pa5-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=1,
            is_active=True,
            token_version=0,
        )
        db.add(user)
        await db.flush()
        ws = BuildWorkspace(
            user_id=user.id,
            name="PA5 Repo",
            path=str(tmp_path),
            root_path=str(tmp_path),
            slug=f"pa5-{uuid.uuid4().hex[:6]}",
            capabilities={},
            meta={"managed": True},
        )
        db.add(ws)
        await db.commit()
        await db.refresh(user)
        await db.refresh(ws)
        return SimpleNamespace(user=user, workspace=ws)


def test_pa_timeline_evidence_export_redaction_replay_and_delete(monkeypatch, tmp_path):
    monkeypatch.setenv("AMETRINE_PA_WORKER_SLOTS", "10")

    async def run(factory):
        seed = await _seed(factory, tmp_path)
        async with factory() as db:
            user = await db.get(User, seed.user.id)
            service = PaTaskService(db)
            sup = FakeSupervisor()
            task = await service._create_task(
                user,
                TaskSpecIn(
                    title="Export audit",
                    goal="Produce evidence and export",
                    acceptance=["tests pass"],
                    project_ref={"project_id": str(seed.workspace.id)},
                    context_refs=[
                        {
                            "type": "attachment",
                            "name": "private.txt",
                            "text": "PRIVATE_PERSONAL_TEXT_SHOULD_NOT_EXPORT",
                        }
                    ],
                ),
                start=True,
                supervisor=sup,
            )
            await service.submit_report(
                task,
                TaskReportIn(
                    state="progress",
                    summary="half",
                    evidence={"tests": ["pytest -q"]},
                    usage={"inputTokens": 100, "model": "m1"},
                ),
                source="worker",
            )
            await service.submit_report(
                task,
                TaskReportIn(
                    state="ready",
                    summary="done",
                    evidence={"artifacts": [{"path": "out/report.md", "sha256": "abc123"}], "tests": ["pytest -q"]},
                    usage={"inputTokens": 200, "model": "m1"},
                    next_action="review PR",
                ),
                source="worker",
            )
            att = await service.create_attention(
                task,
                {
                    "kind": "question",
                    "human_action": "Continue?",
                    "details": {"authorization": "Bearer supersecret123"},
                    "options": ["yes", "no"],
                },
            )
            await service.mark_attention_answered(
                att["id"], {"token": "supersecret456", "choice": "yes"}
            )
            await service.add_evidence(
                task,
                EvidenceIn(
                    kind="test",
                    ref="pytest -q",
                    hash="b" * 64,
                    summary="tests passed; leaked sk-supersecret12345",
                    meta={
                        "api_key": "supersecret789",
                        "nested": {"password": "supersecret000", "safe": "ok"},
                    },
                ),
            )

            # timeline 可还原 Spec→报告→用量→注意力→证据
            timeline = await service.timeline(user, str(task.id))
            assert timeline["task"]["title"] == "Export audit"
            assert timeline["task"]["prompt_revision"] in (None, 0, 1, 2, 3)
            events = timeline["events"]
            assert events[0]["type"] == "task/created"
            assert "task/created" in [e["type"] for e in events]
            assert any(e["type"] == "task/report" for e in events)
            assert any(e["type"] == "task/attention" for e in events)
            assert any(e["type"] == "task/evidence" for e in events)
            assert len(timeline["reports"]) == 2
            assert len(timeline["evidence"]) == 1
            assert len(timeline["attentions"]) == 1
            assert timeline["evidence"][0]["hash"] == "b" * 64
            assert timeline["reports"][-1]["usage"]["inputTokens"] == 200

            exported = await service.export_task(user, str(task.id))
            records = parse_export_records(exported)
            types = [r["type"] for r in records]
            assert types[0] == "task"
            assert {"report", "evidence", "attention", "summary"} <= set(types)
            assert records[-1]["type"] == "summary"
            assert records[-1]["reports"] == 2
            assert records[-1]["evidence"] == 1
            # 机密值/个人原文不进入导出
            assert "PRIVATE_PERSONAL_TEXT_SHOULD_NOT_EXPORT" not in exported
            assert "supersecret123" not in exported
            assert "supersecret456" not in exported
            assert "supersecret789" not in exported
            assert "supersecret000" not in exported
            assert "sk-supersecret12345" not in exported
            assert "[REDACTED]" in exported
            evidence_record = next(r for r in records if r["type"] == "evidence")
            assert evidence_record["evidence"]["hash"] == "b" * 64
            assert evidence_record["evidence"]["meta"]["api_key"] == "[REDACTED]"
            assert evidence_record["evidence"]["meta"]["nested"]["safe"] == "ok"
            task_record = next(r for r in records if r["type"] == "task")
            assert task_record["spec"]["context_refs"][0]["type"] == "attachment"
            assert task_record["spec"]["context_refs"][0]["source_hash"]
            assert "text" not in task_record["spec"]["context_refs"][0]
            assert task_record["spec"]["model_binding"] == "build"

            # 回放夹具摘要
            summary = replay_summary(exported)
            assert summary["task_id"] == str(task.id)
            assert summary["title"] == "Export audit"
            assert summary["report_count"] == 2
            assert summary["latest_report_state"] == "ready"
            assert summary["evidence_count"] == 1
            assert summary["evidence_hashes"] == ["b" * 64]
            assert summary["attention_count"] == 1
            assert summary["records"] == len(records)

            # 保留期清理：更早任务按天数删除并逐条审计
            old = await service._create_task(
                user,
                TaskSpecIn(
                    title="Old task",
                    goal="old",
                    project_ref={"project_id": str(seed.workspace.id)},
                ),
                start=False,
            )
            old_row = await db.get(PaTask, old.id)
            old_row.created_at = datetime.now(timezone.utc) - timedelta(days=40)
            await db.commit()
            purged = await service.purge_expired_tasks(user, days=30)
            assert purged["ok"] is True
            assert str(old.id) in purged["task_ids"]
            with pytest.raises(HTTPException) as gone:
                await service.get_task(user, str(old.id))
            assert gone.value.status_code == 404

            # 按任务删除数据：任务/导出不可再取；审计留痕
            deleted = await service.delete_task_data(user, str(task.id))
            assert deleted["ok"] is True and deleted["deleted_task_id"] == str(task.id)
            with pytest.raises(HTTPException) as missing:
                await service.export_task(user, str(task.id))
            assert missing.value.status_code == 404
            audits = (
                await db.execute(select(PluginAudit).where(PluginAudit.profile == "pa-retention"))
            ).scalars().all()
            assert len(audits) >= 2
            assert any(a.target == str(task.id) and a.action == "task_data_delete" for a in audits)
            with pytest.raises(HTTPException) as bad_days:
                await service.purge_expired_tasks(user, days=0)
            assert bad_days.value.status_code == 422

    _with_db(monkeypatch, run)
