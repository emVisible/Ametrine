"""M4：LLM 摘要降级/预算、项目知识提升到个人记忆、项目回顾。"""

from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.build import service as build_service_module
from src.config import postgre_addr
from src.models import (
    Base,
    BuildEvent,
    BuildSession,
    BuildWorkspace,
    PaProjectJob,
    PaProjectLog,
    PaProjectState,
    PluginAudit,
    Role,
    Tenant,
    TenantMember,
    User,
)
from src.pa import project_llm, project_review, project_state, project_sync
from src.pa.project_service import PaProjectService


async def _noop_record(**kwargs):
    return None


def _with_db(monkeypatch, callback):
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


async def _seed(factory, tmp_path: Path, *, with_personal=True):
    async with factory() as db:
        role = Role(name=f"user-{uuid.uuid4().hex[:8]}")
        db.add(role)
        await db.flush()
        user = User(
            name=f"pa-{uuid.uuid4().hex[:8]}",
            password="x",
            role_id=role.id,
            is_active=True,
            token_version=0,
        )
        db.add(user)
        await db.flush()
        if with_personal:
            tenant = Tenant(name=f"personal-{uuid.uuid4().hex[:6]}", mode="personal")
            db.add(tenant)
            await db.flush()
            db.add(TenantMember(tenant_id=tenant.id, user_id=user.id, role="owner"))
            user.personal_tenant_id = tenant.id
        workspace = BuildWorkspace(
            user_id=user.id,
            name="M4 Repo",
            path=str(tmp_path),
            root_path=str(tmp_path),
            slug=f"m4-{uuid.uuid4().hex[:6]}",
            capabilities={},
            meta={"managed": True},
        )
        db.add(workspace)
        await db.flush()
        session = BuildSession(
            workspace_id=workspace.id,
            user_id=user.id,
            title="持续 repo 会话",
            kind="build",
            status="idle",
        )
        db.add(session)
        await db.commit()
        await db.refresh(user)
        await db.refresh(workspace)
        await db.refresh(session)
        if with_personal:
            await db.refresh(user)
        return user, workspace, session


async def _add_checkpoint(db, *, workspace, session, user_id, n, summary=None):
    row, _ = await project_state.append_project_log(
        db,
        workspace_id=workspace.id,
        user_id=user_id,
        session_id=session.id,
        kind="checkpoint",
        status="applied",
        summary=summary or f"第 {n} 轮完成登录修复并跑通测试",
        payload={
            "user_prompts": [f"继续第 {n} 步"],
            "changed_files": ["login.py"],
            "tests": [{"command": "pytest -q tests/test_login.py", "status": "passed"}],
        },
        source={"from_seq": n * 2 - 2, "to_seq": n * 2},
        actor="system",
    )
    return row


def test_llm_summary_valid_invalid_hallucination_budget_and_fallback(monkeypatch, tmp_path):
    async def run(factory):
        user, workspace, session = await _seed(factory, tmp_path)
        monkeypatch.setenv("AMETRINE_PA_LLM_ENABLED", "1")
        monkeypatch.setenv("AMETRINE_PA_LLM_EVERY_N", "2")
        monkeypatch.setenv("AMETRINE_PA_LLM_DAILY_LIMIT", "4")
        monkeypatch.setenv("AMETRINE_PA_LLM_SESSION_LIMIT", "4")
        async with factory() as db:
            cp1 = await _add_checkpoint(
                db, workspace=workspace, session=session, user_id=user.id, n=1
            )
            # 只有 1 个 checkpoint：每 2 轮去抖
            assert await project_llm.maybe_enqueue_summary(db, session) is None
            cp2 = await _add_checkpoint(
                db, workspace=workspace, session=session, user_id=user.id, n=2
            )
            job = await project_llm.maybe_enqueue_summary(db, session)
            assert job is not None and job.kind == "llm_summary"
            assert await project_llm.maybe_enqueue_summary(db, session) is None
            job_id = job.id
            valid = {
                "summary": "登录流程已修复并通过测试，下一步补充会话过期验证。",
                "decisions": [
                    {
                        "text": "登录会话改用 cookie",
                        "evidence_log_ids": [int(cp2.id)],
                    }
                ],
                "constraints": [
                    {
                        "text": "不引入 redis 新依赖",
                        "evidence_log_ids": [int(cp1.id), int(cp2.id)],
                    }
                ],
            }
            seen_prompts: list[str] = []

            def fake_llm(prompt: str) -> str:
                seen_prompts.append(prompt)
                return json.dumps(valid, ensure_ascii=False)

            async with factory() as db:
                job = await db.get(PaProjectJob, job_id)
                result = await project_sync.process_job(db, job, llm_call=fake_llm)
            assert result["llm_status"] == project_llm.LLM_OK
            assert result["candidates"] == 2 and result["rejected"] == 0
            assert seen_prompts and f"[log_id={int(cp2.id)}]" in seen_prompts[0]
            async with factory() as db:
                status_log = (
                    await db.execute(
                        select(PaProjectLog).where(
                            PaProjectLog.workspace_id == workspace.id,
                            PaProjectLog.kind == "llm_summary",
                            PaProjectLog.status == "llm_ok",
                        )
                    )
                ).scalar_one()
                assert "登录流程已修复" in (status_log.summary or "")
                candidates = (
                    await db.execute(
                        select(PaProjectLog).where(
                            PaProjectLog.workspace_id == workspace.id,
                            PaProjectLog.kind.in_(("decision", "constraint")),
                            PaProjectLog.status == "candidate",
                        )
                    )
                ).scalars().all()
                by_text = {row.summary: row for row in candidates}
                assert "登录会话改用 cookie" in by_text
                assert by_text["登录会话改用 cookie"].payload["llm_generated"] is True
                assert by_text["登录会话改用 cookie"].payload["evidence_log_ids"] == [int(cp2.id)]
                assert "不引入 redis 新依赖" in by_text
                state = await PaProjectService(db).state(user, str(workspace.id))
                assert any("登录会话改用 cookie" in c["summary"] for c in state["candidates"])
                assert not any(
                    item["text"] == "登录会话改用 cookie"
                    for item in state["state"]["decisions"]
                )

            # 非法 JSON：拒绝且保留确定性 checkpoint
            async with factory() as db:
                job2 = await project_sync.enqueue_project_job(
                    db,
                    workspace_id=workspace.id,
                    session_id=session.id,
                    user_id=user.id,
                    kind="llm_summary",
                    dedupe_key="llm-invalid-test",
                    payload={"session_id": str(session.id)},
                )
                result2 = await project_sync.process_job(
                    db, job2, llm_call=lambda _p: "not json at all"
                )
                assert result2["llm_status"] == project_llm.LLM_INVALID
                logs = (
                    await db.execute(
                        select(PaProjectLog).where(
                            PaProjectLog.workspace_id == workspace.id,
                            PaProjectLog.kind == "llm_summary",
                        )
                    )
                ).scalars().all()
                assert any(row.status == "llm_invalid" for row in logs)
                cp_count = int(
                    (
                        await db.execute(
                            select(func.count())
                            .select_from(PaProjectLog)
                            .where(PaProjectLog.kind == "checkpoint")
                        )
                    ).scalar_one()
                )
                assert cp_count == 2  # 确定性 checkpoint 仍在

            # 幻觉引用：越界证据候选被拒，摘要仍可用
            async with factory() as db:
                job3 = await project_sync.enqueue_project_job(
                    db,
                    workspace_id=workspace.id,
                    session_id=session.id,
                    user_id=user.id,
                    kind="llm_summary",
                    dedupe_key="llm-hallucination-test",
                    payload={"session_id": str(session.id)},
                )
                hallucinated = {
                    "summary": "本轮摘要",
                    "decisions": [
                        {"text": "凭空结论", "evidence_log_ids": [99999999]},
                    ],
                }
                result3 = await project_sync.process_job(
                    db,
                    job3,
                    llm_call=lambda _p: json.dumps(hallucinated, ensure_ascii=False),
                )
                assert result3["llm_status"] == project_llm.LLM_OK
                assert result3["candidates"] == 0 and result3["rejected"] == 1
                assert (
                    await db.execute(
                        select(PaProjectLog).where(
                            PaProjectLog.workspace_id == workspace.id,
                            PaProjectLog.summary == "凭空结论",
                        )
                    )
                ).scalar_one_or_none() is None

            # LLM 不可用：降级标记且不抛异常
            async with factory() as db:
                job4 = await project_sync.enqueue_project_job(
                    db,
                    workspace_id=workspace.id,
                    session_id=session.id,
                    user_id=user.id,
                    kind="llm_summary",
                    dedupe_key="llm-unavailable-test",
                    payload={"session_id": str(session.id)},
                )

                def boom(_p: str) -> str:
                    raise RuntimeError("model offline")

                result4 = await project_sync.process_job(db, job4, llm_call=boom)
                assert result4["llm_status"] == project_llm.LLM_UNAVAILABLE

            # 会话预算耗尽：不再调用模型
            async with factory() as db:
                job5 = await project_sync.enqueue_project_job(
                    db,
                    workspace_id=workspace.id,
                    session_id=session.id,
                    user_id=user.id,
                    kind="llm_summary",
                    dedupe_key="llm-budget-test",
                    payload={"session_id": str(session.id)},
                )
                called = {"n": 0}

                def should_not_call(_p: str) -> str:
                    called["n"] += 1
                    return "{}"

                result5 = await project_sync.process_job(
                    db, job5, llm_call=should_not_call
                )
                assert result5["llm_status"] == project_llm.LLM_SKIPPED
                assert called["n"] == 0
                budget_log = (
                    await db.execute(
                        select(PaProjectLog).where(PaProjectLog.dedupe_key == f"llm_summary:{session.id}:{job5.id}")
                    )
                ).scalar_one()
                assert "budget" in (budget_log.payload or {}).get("reason", "")

            # 关闭开关：llm_skipped，不影响确定性 checkpoint
            monkeypatch.setenv("AMETRINE_PA_LLM_ENABLED", "0")
            async with factory() as db:
                job6 = await project_sync.enqueue_project_job(
                    db,
                    workspace_id=workspace.id,
                    session_id=session.id,
                    user_id=user.id,
                    kind="llm_summary",
                    dedupe_key="llm-disabled-test",
                    payload={"session_id": str(session.id)},
                )
                result6 = await project_sync.process_job(
                    db, job6, llm_call=lambda _p: "{}"
                )
                assert result6["llm_status"] == project_llm.LLM_SKIPPED
                assert await project_llm.maybe_enqueue_summary(db, session) is None

    _with_db(monkeypatch, run)


def test_project_entry_promoted_to_personal_memory_and_forget(monkeypatch, tmp_path):
    async def run(factory):
        user, workspace, session = await _seed(factory, tmp_path)
        other_user, other_ws, _ = await _seed(factory, tmp_path / "other")
        async with factory() as db:
            svc = PaProjectService(db)
            added = await svc.add_entry(
                user,
                str(workspace.id),
                kind="decision",
                text="登录会话改用 cookie",
            )
            log_id = int(added["entry"]["id"])
            candidate, _ = await project_state.append_project_log(
                db,
                workspace_id=workspace.id,
                user_id=user.id,
                kind="constraint",
                status="candidate",
                summary="候选约束",
                payload={"text": "候选约束"},
                actor="agent",
            )
            # 未确认拒绝写入
            with pytest.raises(HTTPException) as no_confirm:
                await svc.promote_to_memory(user, str(workspace.id), log_id, confirm=False)
            assert no_confirm.value.status_code == 422
            # 候选不能直接提升
            with pytest.raises(HTTPException) as cand:
                await svc.promote_to_memory(
                    user, str(workspace.id), int(candidate.id), confirm=True
                )
            assert cand.value.status_code == 409
            # 跨用户/跨项目拒绝
            with pytest.raises(HTTPException) as cross_user:
                await svc.promote_to_memory(
                    other_user, str(workspace.id), log_id, confirm=True
                )
            assert cross_user.value.status_code == 404
            # 正常提升
            promoted = await svc.promote_to_memory(
                user, str(workspace.id), log_id, confirm=True
            )
            assert promoted["ok"] is True
            item = promoted["item"]
            assert item["text"] == "登录会话改用 cookie"
            assert item["space"] == "user_core"
            assert item["memory_type"] == "decision"
            assert item["status"] == "active"
            assert item["evidence"][0]["source_kind"] == "project"
            assert str(workspace.id) in item["evidence"][0]["source_id"]
            assert f"log:{log_id}" in item["evidence"][0]["source_id"]
            assert promoted["source"]["log_id"] == log_id
            audits = (
                await db.execute(
                    select(PluginAudit).where(
                        PluginAudit.profile == "pa-project",
                        PluginAudit.action == "memory_promote",
                    )
                )
            ).scalars().all()
            assert len(audits) == 1 and audits[0].target == item["id"]
            # 个人记忆检索可见
            from src.personal.projection import MemoryProjection
            from src.personal.service import PersonalService

            tenant_id = await PersonalService(db).tenant_id(user)
            projection = MemoryProjection(db)
            listed = await projection.list_items(tenant_id, q="cookie")
            ids = [row["id"] for row in listed["items"]]
            assert item["id"] in ids
            # 项目状态不因个人记忆自动改变
            state = await svc.state(user, str(workspace.id))
            assert all("cookie" != d["text"] or d["log_id"] == log_id for d in state["state"]["decisions"])
            # 撤回后个人记忆检索不可见
            actor = await projection.actor_name(user, tenant_id)
            forgotten = await projection.forget(
                tenant_id, item["id"], actor=actor, reason="测试撤回"
            )
            assert forgotten.status == "retracted"
            after = await projection.list_items(tenant_id, q="cookie")
            assert item["id"] not in [row["id"] for row in after["items"]]

    _with_db(monkeypatch, run)


def test_project_review_manual_periodic_and_idempotency(monkeypatch, tmp_path):
    async def run(factory):
        user, workspace, session = await _seed(factory, tmp_path)
        other_user, _other_ws, _ = await _seed(factory, tmp_path / "other")
        async with factory() as db:
            svc = PaProjectService(db)
            await svc.add_entry(
                user, str(workspace.id), kind="decision", text="使用 dsh 内核"
            )
            await svc.add_entry(
                user, str(workspace.id), kind="open_loop", text="补充过期会话测试"
            )
            await svc.add_entry(
                user, str(workspace.id), kind="next_step", text="跑一轮回归"
            )
            await project_state.append_project_log(
                db,
                workspace_id=workspace.id,
                user_id=user.id,
                kind="constraint",
                status="candidate",
                summary="待确认约束",
                payload={"text": "待确认约束"},
                actor="agent",
            )
            await _add_checkpoint(
                db, workspace=workspace, session=session, user_id=user.id, n=1
            )
            first = await svc.review(user, str(workspace.id), period="daily")
            assert first["created"] is True
            summary = first["review"]["summary"]
            assert "项目回顾" in summary
            assert "未决问题 1" in summary
            assert "补充过期会话测试" in summary
            assert "待确认候选 1" in summary
            payload = first["review"]["payload"]
            assert payload["counts"]["decisions"] == 1
            assert payload["counts"]["open_loops"] == 1
            assert payload["counts"]["candidates"] == 1
            assert payload["checkpoint_log_ids"]
            assert first["state"]["state"]["last_review"]["log_id"] == first["review"]["id"]
            # 同周期幂等：不追加新日志
            second = await svc.review(user, str(workspace.id), period="daily")
            assert second["created"] is False
            assert second["review"]["id"] == first["review"]["id"]
            count_daily = int(
                (
                    await db.execute(
                        select(func.count())
                        .select_from(PaProjectLog)
                        .where(
                            PaProjectLog.workspace_id == workspace.id,
                            PaProjectLog.kind == "project_review",
                        )
                    )
                ).scalar_one()
            )
            assert count_daily == 1
            # 不同周期/手动追加新回顾
            weekly = await svc.review(user, str(workspace.id), period="weekly")
            assert weekly["created"] is True and weekly["review"]["id"] != first["review"]["id"]
            with pytest.raises(HTTPException) as cross:
                await svc.review(other_user, str(workspace.id), period="daily")
            assert cross.value.status_code == 404

        # 可选定期 job：开关关闭不调度
        monkeypatch.delenv("AMETRINE_PA_REVIEW_ENABLED", raising=False)
        async with factory() as db:
            session_row = await db.get(BuildSession, session.id)
            assert await project_sync.maybe_enqueue_periodic_review(db, session_row) is None
        monkeypatch.setenv("AMETRINE_PA_REVIEW_ENABLED", "1")
        async with factory() as db:
            session_row = await db.get(BuildSession, session.id)
            # 已存在今天 daily 回顾（手动生成），不再重复调度
            assert await project_sync.maybe_enqueue_periodic_review(db, session_row) is None
        monkeypatch.setenv("AMETRINE_PA_REVIEW_PERIOD", "monthly")
        async with factory() as db:
            session_row = await db.get(BuildSession, session.id)
            job = await project_sync.maybe_enqueue_periodic_review(db, session_row)
            assert job is not None and job.kind == "review"
            # 再调度幂等
            assert await project_sync.maybe_enqueue_periodic_review(db, session_row) is None
            result = await project_sync.process_job(db, job)
            assert result["status"] == "done" and result["created"] is True
            review_row = await db.get(PaProjectLog, result["log_id"])
            assert review_row.kind == "project_review"
            assert review_row.actor == "system"
            # 已生成后幂等：不重复调度
            assert await project_sync.maybe_enqueue_periodic_review(db, session_row) is None

    _with_db(monkeypatch, run)


def test_checkpoint_redacts_secrets_and_rebuild_concurrent_idempotent(monkeypatch, tmp_path):
    async def run(factory):
        user, workspace, session = await _seed(factory, tmp_path)
        async with factory() as db:
            db.add(
                BuildEvent(
                    session_id=session.id,
                    seq=1,
                    type="ametrine/prompt",
                    payload={"text": "用 api_key=sk-supersecret1234567890abcdef 调用接口"},
                )
            )
            db.add(
                BuildEvent(
                    session_id=session.id,
                    seq=2,
                    type="assistant/message",
                    payload={
                        "data": {
                            "text": "已修复登录，token=ghp_abcdefghijklmnopqrstuvwxyz1234567890 已轮换"
                        }
                    },
                )
            )
            await db.commit()
            summary, payload = await project_sync.extract_checkpoint(
                db, session, from_seq=0, to_seq=2, reason="test"
            )
            blob = json.dumps(payload, ensure_ascii=False) + summary
            assert "sk-supersecret1234567890abcdef" not in blob
            assert "ghp_abcdefghijklmnopqrstuvwxyz1234567890" not in blob
            assert "[REDACTED]" in blob
            # 写入项目日志并制造投影漂移
            row, _ = await project_state.append_project_log(
                db,
                workspace_id=workspace.id,
                user_id=user.id,
                session_id=session.id,
                kind="checkpoint",
                status="applied",
                summary=summary,
                payload=payload,
                source={"from_seq": 0, "to_seq": 2},
                dedupe_key=f"cp:{session.id}:2",
            )
            state_row = await db.get(PaProjectState, workspace.id)
            state_row.state = {"schema_version": 1, "focus": "drift"}
            before_rev = int(state_row.revision or 0)
            await db.commit()

        async def rebuild_once():
            async with factory() as db:
                return await project_state.rebuild_project_state(
                    db, workspace.id, user_id=user.id, tenant_id=workspace.tenant_id
                )

        results = await asyncio.gather(rebuild_once(), rebuild_once())
        async with factory() as db:
            final = await db.get(PaProjectState, workspace.id)
            assert final.state["focus"] == ""
            assert final.revision == before_rev + 1
            assert len(results) == 2
            assert final.state["recent_changes"]

    _with_db(monkeypatch, run)
