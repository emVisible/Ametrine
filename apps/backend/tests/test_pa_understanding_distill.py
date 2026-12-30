"""PAOS Wave 6：项目理解簇 LLM 蒸馏候选任务测试。"""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timezone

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
    PaProjectJob,
    PaProjectLog,
    PaProjectState,
    PaProjectUnderstanding,
    Role,
    Tenant,
    TenantMember,
    User,
)
from src.pa import understanding as u
from src.pa import understanding_distill as d
from src.pa.project_context import build_project_brief
from src.pa.project_sync import process_job
from src.pa.understanding_service import UnderstandingService


def _with_db(callback):
    schema = f"test_pa_understanding_distill_{uuid.uuid4().hex[:8]}"
    base = make_url(postgre_addr)
    admin = create_async_engine(base)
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


async def _seed(factory, tmp_path):
    (tmp_path / "src").mkdir(parents=True, exist_ok=True)
    (tmp_path / "src" / "core.py").write_text("VERSION = 1\n", encoding="utf-8")
    async with factory() as db:
        db.add(Role(id=1, name="user"))
        await db.flush()
        tenant = Tenant(name=f"distill-{uuid.uuid4().hex[:6]}", mode="personal")
        db.add(tenant)
        await db.flush()
        user = User(
            name=f"distill-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=1,
            is_active=True,
            token_version=0,
            personal_tenant_id=tenant.id,
            tenant_id=tenant.id,
        )
        db.add(user)
        await db.flush()
        db.add(TenantMember(tenant_id=tenant.id, user_id=user.id, role="owner"))
        workspace = BuildWorkspace(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            user_id=user.id,
            name="蒸馏项目",
            path=str(tmp_path),
            root_path=str(tmp_path),
            slug=f"distill-{uuid.uuid4().hex[:6]}",
            capabilities={},
            meta={"managed": True},
        )
        db.add(workspace)
        await db.flush()
        session = BuildSession(
            id=uuid.uuid4(),
            workspace_id=workspace.id,
            tenant_id=tenant.id,
            user_id=user.id,
            title="蒸馏会话",
            kind="build",
            status="idle",
        )
        db.add(session)
        await db.flush()
        cp1 = PaProjectLog(
            workspace_id=workspace.id,
            user_id=user.id,
            tenant_id=tenant.id,
            session_id=session.id,
            kind="checkpoint",
            status="applied",
            summary="梳理核心模块并确认版本常量位置",
            payload={
                "changed_files": ["src/core.py"],
                "tests": [{"command": "pytest -q", "status": "passed"}],
                "artifacts": [{"path": "docs/plan.md", "title": "plan"}],
                "user_prompts": ["确认版本常量在哪"],
            },
            source={"from_seq": 0, "to_seq": 5},
            actor="system",
        )
        cp2 = PaProjectLog(
            workspace_id=workspace.id,
            user_id=user.id,
            tenant_id=tenant.id,
            session_id=session.id,
            kind="checkpoint",
            status="applied",
            summary="修复测试时的数据库初始化陷阱",
            payload={"changed_files": ["src/core.py"], "errors": ["db not ready"]},
            source={"from_seq": 5, "to_seq": 9},
            actor="system",
        )
        db.add_all([cp1, cp2])
        await db.commit()
        await db.refresh(user)
        await db.refresh(workspace)
        await db.refresh(session)
        await db.refresh(cp1)
        await db.refresh(cp2)
        return {
            "user": user,
            "tenant": tenant,
            "workspace": workspace,
            "session": session,
            "cp1": cp1,
            "cp2": cp2,
        }


def _job(db, workspace, user, *, checkpoint_ids, key=None):
    job = PaProjectJob(
        id=uuid.uuid4(),
        workspace_id=workspace.id,
        session_id=None,
        user_id=user.id,
        kind=d.DISTILL_KIND,
        dedupe_key=key or f"test-distill-{uuid.uuid4().hex[:8]}",
        payload={
            "workspace_id": str(workspace.id),
            "checkpoint_ids": list(checkpoint_ids),
            "reason": "test",
        },
        status="pending",
        attempts=0,
        max_attempts=2,
    )
    db.add(job)
    return job


def _enable_distill(monkeypatch, *, daily="50", session="50", every="1"):
    monkeypatch.setenv("AMETRINE_PA_UNDERSTANDING_LLM_ENABLED", "1")
    monkeypatch.setenv("AMETRINE_PA_LLM_ENABLED", "1")
    monkeypatch.setenv("AMETRINE_PA_LLM_DAILY_LIMIT", daily)
    monkeypatch.setenv("AMETRINE_PA_LLM_SESSION_LIMIT", session)
    monkeypatch.setenv("AMETRINE_PA_LLM_EVERY_N", every)


def test_understanding_distill_candidates_duplicates_and_confirm(tmp_path, monkeypatch):
    async def run(factory):
        seed = await _seed(factory, tmp_path)
        async with factory() as db:
            owner = await db.get(User, seed["user"].id)
            workspace = await db.get(BuildWorkspace, seed["workspace"].id)
            cp1, cp2 = seed["cp1"], seed["cp2"]
            service = UnderstandingService(db)
            existing = await service.create_manual(
                owner,
                str(workspace.id),
                kind="architecture",
                text="已有活跃理解：核心版本常量由 src/core.py 中的 VERSION 管理。",
                scope={"type": "repo", "value": "repo"},
                evidence=[{"type": "file", "path": "src/core.py"}],
            )

            _enable_distill(monkeypatch)
            captured: dict[str, str] = {}

            def fake_llm(prompt: str) -> str:
                captured["prompt"] = prompt
                return json.dumps(
                    {
                        "claims": [
                            {
                                "kind": "architecture",
                                "text": "核心模块在 src/core.py 中维护版本常量 VERSION，其他模块读取它。",
                                "scope": {"type": "path", "value": "src/core.py"},
                                "evidence_log_ids": [cp1.id],
                                "depends_on_paths": ["src/core.py"],
                            },
                            {
                                "kind": "gotcha",
                                "text": "测试前必须先初始化本地数据库，否则会在检查点报错。",
                                "scope": {"type": "repo", "value": "repo"},
                                "evidence_log_ids": [cp2.id],
                                "depends_on_paths": [],
                            },
                            {
                                "kind": "architecture",
                                "text": "已有活跃理解：核心版本常量由 src/core.py 中的 VERSION 管理。",
                                "scope": {"type": "repo", "value": "repo"},
                                "evidence_log_ids": [cp1.id],
                                "depends_on_paths": [],
                            },
                            {
                                "kind": "bad_kind",
                                "text": "非法类型的候选应当被拒绝，不应创建任何 claim。",
                                "scope": {"type": "repo", "value": "repo"},
                                "evidence_log_ids": [cp1.id],
                            },
                        ]
                    },
                    ensure_ascii=False,
                )

            job = _job(db, workspace, owner, checkpoint_ids=[cp1.id, cp2.id])
            await db.commit()
            result = await process_job(db, job, llm_call=fake_llm)
            assert result["status"] == "ok", result
            assert result["candidates"] == 2
            assert result["rejected"] == 1
            assert result["skipped_duplicates"] == 1
            assert "梳理核心模块" in captured["prompt"]
            assert "src/core.py" in captured["prompt"]
            assert "已有活跃理解" in captured["prompt"]
            await db.refresh(job)
            assert job.status == "done" and job.last_error is None

            candidates = (
                await db.execute(
                    select(PaProjectUnderstanding).where(
                        PaProjectUnderstanding.workspace_id == workspace.id,
                        PaProjectUnderstanding.status == "candidate",
                    )
                )
            ).scalars().all()
            assert len(candidates) == 2
            assert all(c.origin == "llm" and c.verification == "inferred" for c in candidates)
            by_kind = {c.kind: c for c in candidates}
            arch = by_kind["architecture"]
            assert arch.depends_on == [
                {
                    "path": "src/core.py",
                    "sha256": u.hash_workspace_file(workspace, "src/core.py"),
                }
            ]
            assert {ev["type"] for ev in arch.evidence} == {"log", "file"}
            assert arch.model_meta["job_id"] == str(job.id)
            gotcha = by_kind["gotcha"]
            assert gotcha.depends_on == []

            # candidates never enter brief/default list
            brief = await build_project_brief(db, workspace.id, workspace=workspace)
            assert "核心模块在 src/core.py 中维护版本常量" not in brief["text"]
            listed = await service.list_claims(owner, str(workspace.id))
            assert all(item["id"] != str(arch.id) for item in listed["items"])
            with_candidates = await service.list_claims(
                owner, str(workspace.id), include_candidates=True
            )
            assert len([i for i in with_candidates["items"] if i["status"] == "candidate"]) == 2

            confirmed = await service.confirm(owner, str(workspace.id), str(arch.id))
            assert confirmed["status"] == "active"
            brief = await build_project_brief(db, workspace.id, workspace=workspace)
            assert "核心模块在 src/core.py 中维护版本常量" in brief["text"]

            # re-running produces no duplicate candidates
            job2 = _job(db, workspace, owner, checkpoint_ids=[cp1.id, cp2.id])
            await db.commit()
            rerun = await process_job(db, job2, llm_call=fake_llm)
            assert rerun["status"] == "ok"
            assert rerun["candidates"] == 0
            assert rerun["skipped_duplicates"] == 3
            rows = (
                await db.execute(
                    select(PaProjectUnderstanding).where(
                        PaProjectUnderstanding.workspace_id == workspace.id
                    )
                )
            ).scalars().all()
            assert len(rows) == 3  # existing active + arch active + gotcha candidate
            status_logs = (
                await db.execute(
                    select(PaProjectLog).where(
                        PaProjectLog.workspace_id == workspace.id,
                        PaProjectLog.kind == d.DISTILL_KIND,
                    )
                )
            ).scalars().all()
            assert len(status_logs) == 2
            assert all(row.status == d.STATUS_OK for row in status_logs)

    _with_db(run)


def test_understanding_distill_disabled_invalid_budget_and_enqueue(tmp_path, monkeypatch):
    async def run(factory):
        seed = await _seed(factory, tmp_path)
        async with factory() as db:
            owner = await db.get(User, seed["user"].id)
            workspace = await db.get(BuildWorkspace, seed["workspace"].id)
            session = await db.get(BuildSession, seed["session"].id)
            cp1, cp2 = seed["cp1"], seed["cp2"]
            called = []

            def fake_llm(prompt: str) -> str:
                called.append(prompt)
                return json.dumps({"claims": []})

            # disabled -> skipped, no LLM call
            monkeypatch.setenv("AMETRINE_PA_UNDERSTANDING_LLM_ENABLED", "0")
            assert d.llm_enabled() is False
            assert await d.maybe_enqueue_distill(db, session) is None
            job = _job(db, workspace, owner, checkpoint_ids=[cp1.id])
            await db.commit()
            skipped = await process_job(db, job, llm_call=fake_llm)
            assert skipped["status"] == "skipped"
            assert skipped["llm_status"] == d.STATUS_SKIPPED
            assert skipped["reason"] == "disabled"
            assert called == []

            # enabled, invalid outputs -> no candidates
            _enable_distill(monkeypatch)
            invalid_outputs = [
                "not-json",
                json.dumps({"claims": [{"kind": "x"}] * 6}),
                json.dumps(
                    {
                        "claims": [
                            {
                                "kind": "gotcha",
                                "text": "短",
                                "scope": {"type": "repo", "value": "repo"},
                                "evidence_log_ids": [cp1.id],
                            }
                        ]
                    }
                ),
                json.dumps(
                    {
                        "claims": [
                            {
                                "kind": "gotcha",
                                "text": "这条引用不存在的证据日志，应被拒绝。",
                                "scope": {"type": "repo", "value": "repo"},
                                "evidence_log_ids": [999999],
                            }
                        ]
                    }
                ),
                json.dumps(
                    {
                        "claims": [
                            {
                                "kind": "gotcha",
                                "text": "这条引用越界路径，不应成为候选。",
                                "scope": {"type": "repo", "value": "repo"},
                                "evidence_log_ids": [cp1.id],
                                "depends_on_paths": ["../escape.txt"],
                            }
                        ]
                    }
                ),
                json.dumps(
                    {
                        "claims": [
                            {
                                "kind": "gotcha",
                                "text": "配置集中在 /Users/thawn/secret/config.json，绝对路径不应成为候选。",
                                "scope": {"type": "repo", "value": "repo"},
                                "evidence_log_ids": [cp1.id],
                                "depends_on_paths": [],
                            }
                        ]
                    }
                ),
            ]
            for idx, raw in enumerate(invalid_outputs):
                j = _job(
                    db,
                    workspace,
                    owner,
                    checkpoint_ids=[cp1.id, cp2.id],
                    key=f"invalid-{idx}",
                )
                await db.commit()
                res = await process_job(db, j, llm_call=lambda _p, r=raw: r)
                if idx == 0 or idx == 1:
                    assert res["status"] == "skipped", (idx, res)
                    assert res["llm_status"] == d.STATUS_INVALID
                else:
                    assert res["status"] == "ok", (idx, res)
                    assert res["candidates"] == 0
                    assert res["rejected"] == 1
            candidates = (
                await db.execute(
                    select(PaProjectUnderstanding).where(
                        PaProjectUnderstanding.workspace_id == workspace.id,
                    )
                )
            ).scalars().all()
            assert candidates == []

            # budget exhausted
            _enable_distill(monkeypatch, daily="0", session="0")
            job_budget = _job(db, workspace, owner, checkpoint_ids=[cp1.id], key="budget-1")
            await db.commit()
            budget_res = await process_job(db, job_budget, llm_call=fake_llm)
            assert budget_res["status"] == "skipped"
            assert budget_res["reason"] == "daily_budget"

            # enqueue helpers: manual requires checkpoints; periodic dedupes
            _enable_distill(monkeypatch)
            queued = await d.enqueue_understanding_distill(
                db, workspace=workspace, user_id=owner.id, reason="test"
            )
            assert queued.kind == d.DISTILL_KIND
            again = await d.enqueue_understanding_distill(
                db, workspace=workspace, user_id=owner.id, reason="test"
            )
            assert again.id == queued.id
            periodic = await d.maybe_enqueue_distill(db, session)
            assert periodic is not None
            assert periodic.kind == d.DISTILL_KIND
            assert await d.maybe_enqueue_distill(db, session) is None

            empty_dir = tmp_path / "empty"
            empty_dir.mkdir(parents=True, exist_ok=True)
            empty_ws = BuildWorkspace(
                id=uuid.uuid4(),
                tenant_id=workspace.tenant_id,
                user_id=owner.id,
                name="无检查点项目",
                path=str(empty_dir),
                root_path=str(empty_dir),
                slug=f"empty-{uuid.uuid4().hex[:6]}",
                capabilities={},
                meta={},
            )
            db.add(empty_ws)
            await db.commit()
            with pytest.raises(HTTPException) as no_cp:
                await d.enqueue_understanding_distill(
                    db, workspace=empty_ws, user_id=owner.id
                )
            assert no_cp.value.status_code == 409

    _with_db(run)


def test_understanding_distill_retracted_dedupe_and_stale_refresh(tmp_path, monkeypatch):
    async def run(factory):
        seed = await _seed(factory, tmp_path)
        async with factory() as db:
            owner = await db.get(User, seed["user"].id)
            workspace = await db.get(BuildWorkspace, seed["workspace"].id)
            cp1, cp2 = seed["cp1"], seed["cp2"]
            service = UnderstandingService(db)
            existing = await service.create_manual(
                owner,
                str(workspace.id),
                kind="command",
                text="修改版本常量后需要重新运行本地测试。",
                scope={"type": "path", "value": "src/core.py"},
                evidence=[{"type": "file", "path": "src/core.py"}],
            )
            _enable_distill(monkeypatch)
            captured: list[str] = []
            rejected_claim = {
                "kind": "gotcha",
                "text": "数据库未初始化时测试会失败，需要先确认本地库就绪。",
                "scope": {"type": "repo", "value": "repo"},
                "evidence_log_ids": [cp2.id],
                "depends_on_paths": [],
            }
            new_claim = {
                "kind": "architecture",
                "text": "核心版本常量位于 src/core.py，并决定运行时行为。",
                "scope": {"type": "repo", "value": "repo"},
                "evidence_log_ids": [cp1.id],
                "depends_on_paths": [],
            }

            def fake_first(prompt: str) -> str:
                captured.append(prompt)
                return json.dumps({"claims": [rejected_claim]}, ensure_ascii=False)

            job = _job(db, workspace, owner, checkpoint_ids=[cp1.id, cp2.id])
            await db.commit()
            first = await process_job(db, job, llm_call=fake_first)
            assert first["status"] == "ok" and first["candidates"] == 1
            cand = next(
                row
                for row in (
                    await db.execute(
                        select(PaProjectUnderstanding).where(
                            PaProjectUnderstanding.workspace_id == workspace.id,
                            PaProjectUnderstanding.status == "candidate",
                        )
                    )
                ).scalars().all()
                if row.text == rejected_claim["text"]
            )
            rejected = await service.reject(
                owner, str(workspace.id), str(cand.id), reason="证据不足"
            )
            assert rejected["status"] == "retracted"

            # 修改依赖文件，使已有 active claim 变 stale 并持久化 stale 标记
            (tmp_path / "src" / "core.py").write_text("VERSION = 2\n", encoding="utf-8")
            stale_list = await service.list_claims(
                owner, str(workspace.id), include_stale=True
            )
            stale_item = next(
                item for item in stale_list["items"] if item["id"] == existing["id"]
            )
            assert stale_item["stale"] is True

            def fake_second(prompt: str) -> str:
                captured.append(prompt)
                return json.dumps(
                    {"claims": [rejected_claim, new_claim]}, ensure_ascii=False
                )

            job2 = _job(db, workspace, owner, checkpoint_ids=[cp1.id, cp2.id])
            await db.commit()
            second = await process_job(db, job2, llm_call=fake_second)
            assert second["status"] == "ok"
            assert second["candidates"] == 1
            assert second["skipped_duplicates"] == 1
            assert "之前已拒绝或已替代" in captured[-1]
            assert rejected_claim["text"] in captured[-1]

            rows = (
                await db.execute(
                    select(PaProjectUnderstanding).where(
                        PaProjectUnderstanding.workspace_id == workspace.id
                    )
                )
            ).scalars().all()
            by_key = {(row.kind, row.text): row.status for row in rows}
            assert by_key[(rejected_claim["kind"], rejected_claim["text"])] == "retracted"
            assert by_key[(new_claim["kind"], new_claim["text"])] == "candidate"

            active_row = await db.get(PaProjectUnderstanding, uuid.UUID(existing["id"]))
            await db.refresh(active_row)
            assert active_row.stale_at is not None
            assert active_row.stale_reason == "file_changed:src/core.py"

    _with_db(run)
