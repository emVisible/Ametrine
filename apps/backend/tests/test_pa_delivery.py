"""交付契约：版本化预设、确定性 preflight 与显式忽略留痕。"""

from __future__ import annotations

import asyncio
import hashlib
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
from src.models import (
    Artifact,
    Base,
    BuildWorkspace,
    PaEvidence,
    PaTask,
    PaTaskEvent,
    PluginAudit,
    Role,
    User,
)
from src.pa.controller import pa_deliverable_presets
from src.pa.delivery import (
    contract_prompt_lines,
    list_presets,
    resolve_contract,
    scan_placeholders,
)
from src.pa.dto import EvidenceIn, TaskControlIn, TaskReportIn, TaskSpecIn
from src.pa.service import PaTaskService


async def _noop_record(**kwargs):
    return None


def _with_db(monkeypatch, callback):
    monkeypatch.setattr(build_service_module.activity, "record", _noop_record)
    schema = f"test_pa_delivery_{uuid.uuid4().hex[:8]}"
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
            name=f"delivery-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=1,
            is_active=True,
            token_version=0,
        )
        db.add(user)
        await db.flush()
        workspace = BuildWorkspace(
            user_id=user.id,
            name="Delivery Repo",
            path=str(tmp_path),
            root_path=str(tmp_path),
            slug=f"delivery-{uuid.uuid4().hex[:6]}",
            capabilities={},
            meta={"managed": True},
        )
        db.add(workspace)
        await db.commit()
        await db.refresh(user)
        await db.refresh(workspace)
        return SimpleNamespace(user=user, workspace=workspace)


# ── 纯规则 ──────────────────────────────────────────────────────────────


def test_presets_are_versioned_and_unknown_rejected():
    presets = list_presets()
    by_id = {p["preset"]: p for p in presets}
    assert set(by_id) == {"standard", "code_change", "report"}
    assert all(isinstance(p["version"], int) and p["version"] >= 1 for p in presets)
    assert by_id["report"]["min_artifacts"] == 1
    assert by_id["report"]["scan_placeholders"] is True
    assert by_id["code_change"]["required_evidence"] == ["test"]
    assert by_id["standard"]["min_artifacts"] == 0
    assert resolve_contract(None)["preset"] == "standard"
    assert resolve_contract("")["preset"] == "standard"
    assert resolve_contract("code_change") == by_id["code_change"]
    with pytest.raises(HTTPException) as bad:
        resolve_contract("no-such-preset")
    assert bad.value.status_code == 422

    lines = "\n".join(contract_prompt_lines(by_id["code_change"]))
    assert "code_change" in lines and "v1" in lines and "test" in lines
    report_lines = "\n".join(contract_prompt_lines(by_id["report"]))
    assert "占位符" in report_lines and "产物" in report_lines


def test_placeholder_scan_reports_location_and_respects_cap():
    text_value = "# 标题\n\n内容正常。\nTODO 补完\n\n值 = {{amount}}\n[插入图表]\n待补充\n"
    found = scan_placeholders(text_value)
    tokens = [(f["code"], f["line"], f["token"]) for f in found]
    assert any(code == "placeholder_todo" and line == 4 and token == "TODO" for code, line, token in tokens)
    assert any(code == "placeholder_template" and line == 6 for code, line, _ in tokens)
    assert any(line == 7 for _, line, _ in tokens)
    assert any(line == 8 for _, line, _ in tokens)
    assert all("line" in f and "token" in f for f in found)

    capped = scan_placeholders("TODO " * 30, max_findings=5)
    assert len(capped) == 5
    assert scan_placeholders("正常的交付文本，没有占位内容。\n") == []


# ── 任务契约与 preflight ────────────────────────────────────────────────


def test_task_contract_prompt_and_preflight_checks(monkeypatch, tmp_path):
    async def run(factory):
        seed = await _seed(factory, tmp_path)
        async with factory() as db:
            user = await db.get(User, seed.user.id)
            service = PaTaskService(db)

            presets = await pa_deliverable_presets(_user=user)
            assert {p["preset"] for p in presets["presets"]} == {
                "standard",
                "code_change",
                "report",
            }

            # 未知预设拒绝
            with pytest.raises(HTTPException) as unknown:
                await service._create_task(
                    user,
                    TaskSpecIn(
                        title="Bad preset",
                        goal="x",
                        project_ref={"project_id": str(seed.workspace.id)},
                        deliverable_preset="elite",
                    ),
                    start=False,
                )
            assert unknown.value.status_code == 422

            # 默认 standard：无噪音 preflight
            standard = await service._create_task(
                user,
                TaskSpecIn(
                    title="Standard task",
                    goal="deliver normally",
                    project_ref={"project_id": str(seed.workspace.id)},
                ),
                start=False,
            )
            std_detail = await service.get_task(user, str(standard.id))
            assert std_detail["deliverable_preset"] == "standard"
            assert std_detail["deliverable_contract"]["version"] == 1
            assert "交付契约：standard v1" in ((await db.get(PaTask, standard.id)).meta or {}).get(
                "initial_prompt", ""
            )
            await service.submit_report(
                standard,
                TaskReportIn(state="ready", summary="done", evidence={}),
                source="worker",
            )
            std_detail = await service.get_task(user, str(standard.id))
            assert std_detail["preflight"]["ok"] is True
            assert std_detail["preflight"]["findings"] == []

            # report：需产物 + 占位符扫描 + 指纹校验
            report_task = await service._create_task(
                user,
                TaskSpecIn(
                    title="Write report",
                    goal="deliver a report",
                    project_ref={"project_id": str(seed.workspace.id)},
                    deliverable_preset="report",
                ),
                start=False,
            )
            task_row = await db.get(PaTask, report_task.id)
            prompt = (task_row.meta or {}).get("initial_prompt", "")
            assert "交付契约：report v1" in prompt
            assert "占位符" in prompt
            events = (
                await db.execute(
                    select(PaTaskEvent).where(
                        PaTaskEvent.task_id == report_task.id,
                        PaTaskEvent.type == "task/created",
                    )
                )
            ).scalars().all()
            assert events and events[0].payload["deliverable_contract"]["preset"] == "report"

            # 没有任何产物 → missing_artifacts
            await service.submit_report(
                report_task,
                TaskReportIn(state="ready", summary="no files", evidence={}),
                source="worker",
            )
            detail = await service.get_task(user, str(report_task.id))
            codes = {f["code"] for f in detail["preflight"]["findings"]}
            assert detail["preflight"]["ok"] is False
            assert "missing_artifacts" in codes

            report_path = tmp_path / "reports" / "out.md"
            report_path.parent.mkdir(parents=True, exist_ok=True)
            draft = "# 标题\n\nTODO 补完\n值：{{amount}}\n"
            report_path.write_text(draft, encoding="utf-8")
            draft_sha = hashlib.sha256(draft.encode("utf-8")).hexdigest()
            await service.submit_report(
                report_task,
                TaskReportIn(
                    state="ready",
                    summary="draft ready",
                    evidence={
                        "artifacts": [{"path": "reports/out.md", "sha256": draft_sha}]
                    },
                ),
                source="worker",
            )
            detail = await service.get_task(user, str(report_task.id))
            findings = detail["preflight"]["findings"]
            assert {f["code"] for f in findings} == {
                "placeholder_todo",
                "placeholder_template",
            }
            assert {f["line"] for f in findings} == {3, 4}
            assert all(f["path"] == "reports/out.md" for f in findings)

            # 修好占位符 → preflight 通过
            final = "# 标题\n\n已完成内容。\n"
            report_path.write_text(final, encoding="utf-8")
            final_sha = hashlib.sha256(final.encode("utf-8")).hexdigest()
            await service.submit_report(
                report_task,
                TaskReportIn(
                    state="ready",
                    summary="final",
                    evidence={
                        "artifacts": [{"path": "reports/out.md", "sha256": final_sha}]
                    },
                ),
                source="worker",
            )
            detail = await service.get_task(user, str(report_task.id))
            assert detail["preflight"]["ok"] is True
            assert detail["preflight"]["findings"] == []

            # 报告登记后文件被改 → 指纹不一致
            report_path.write_text("# 标题\n\n被改了。\n", encoding="utf-8")
            detail = await service.get_task(user, str(report_task.id))
            assert {f["code"] for f in detail["preflight"]["findings"]} == {
                "artifact_changed"
            }
            # 文件被删 → 缺失（同时不足 min_artifacts）
            report_path.unlink()
            detail = await service.get_task(user, str(report_task.id))
            assert {
                "artifact_missing",
                "missing_artifacts",
            } <= {f["code"] for f in detail["preflight"]["findings"]}
            # 空文件 → empty（并累计 missing_artifacts）
            report_path.write_text("", encoding="utf-8")
            empty_sha = hashlib.sha256(b"").hexdigest()
            await service.submit_report(
                report_task,
                TaskReportIn(
                    state="ready",
                    summary="empty",
                    evidence={
                        "artifacts": [{"path": "reports/out.md", "sha256": empty_sha}]
                    },
                ),
                source="worker",
            )
            detail = await service.get_task(user, str(report_task.id))
            assert "artifact_empty" in {f["code"] for f in detail["preflight"]["findings"]}
            assert "missing_artifacts" in {
                f["code"] for f in detail["preflight"]["findings"]
            }

            # code_change：必须附 test 证据
            code_task = await service._create_task(
                user,
                TaskSpecIn(
                    title="Fix bug",
                    goal="fix and test",
                    project_ref={"project_id": str(seed.workspace.id)},
                    deliverable_preset="code_change",
                ),
                start=False,
            )
            await service.submit_report(
                code_task,
                TaskReportIn(state="ready", summary="fixed", evidence={}),
                source="worker",
            )
            detail = await service.get_task(user, str(code_task.id))
            assert detail["preflight"]["ok"] is False
            assert any(
                f["code"] == "missing_evidence" and f.get("evidence_kind") == "test"
                for f in detail["preflight"]["findings"]
            )
            await service.add_evidence(
                code_task,
                EvidenceIn(kind="test", ref="pytest -q", hash="a" * 64, summary="passed"),
            )
            detail = await service.get_task(user, str(code_task.id))
            assert detail["preflight"]["ok"] is True

    _with_db(monkeypatch, run)


def test_preflight_checks_only_report_declared_artifacts(monkeypatch, tmp_path):
    """工作区里已有 venv 空文件/临时网页等会话产物时，不应当成交付物阻断完成。"""

    async def run(factory):
        seed = await _seed(factory, tmp_path)
        async with factory() as db:
            user = await db.get(User, seed.user.id)
            service = PaTaskService(db)
            task = await service._create_task(
                user,
                TaskSpecIn(
                    title="Report with noisy workspace",
                    goal="deliver report",
                    project_ref={"project_id": str(seed.workspace.id)},
                    deliverable_preset="report",
                ),
                start=False,
            )
            row = await db.get(PaTask, task.id)
            assert row.build_session_id is not None
            noise = {
                ".venv-celery/__init__.py": "",
                "temp/page.html": "<html>{{template}}</html>",
            }
            for rel, body in noise.items():
                path = tmp_path / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(body, encoding="utf-8")
                raw = path.read_bytes()
                db.add(
                    Artifact(
                        session_id=row.build_session_id,
                        workspace_id=seed.workspace.id,
                        tenant_id=user.tenant_id,
                        user_id=user.id,
                        path=rel,
                        title=path.name,
                        kind="code",
                        size=len(raw),
                        sha256=hashlib.sha256(raw).hexdigest(),
                    )
                )
            report_dir = tmp_path / "reports"
            report_dir.mkdir(parents=True, exist_ok=True)
            final = report_dir / "out.md"
            final.write_text("# 报告\n\n正文完整。\n", encoding="utf-8")
            sha = hashlib.sha256(final.read_bytes()).hexdigest()
            await db.commit()
            await service.submit_report(
                task,
                TaskReportIn(
                    state="ready",
                    summary="done",
                    evidence={"artifacts": [{"path": "reports/out.md", "sha256": sha}]},
                ),
                source="worker",
            )
            detail = await service.get_task(user, str(task.id))
            assert detail["preflight"]["ok"] is True
            assert detail["preflight"]["findings"] == []

            done = await service.control_task(
                user, str(task.id), TaskControlIn(action="done")
            )
            assert done["stage"] == "done"

    _with_db(monkeypatch, run)


def test_done_guard_requires_explicit_override_with_audit(monkeypatch, tmp_path):
    async def run(factory):
        seed = await _seed(factory, tmp_path)
        async with factory() as db:
            user = await db.get(User, seed.user.id)
            service = PaTaskService(db)
            task = await service._create_task(
                user,
                TaskSpecIn(
                    title="Report with guard",
                    goal="deliver report",
                    project_ref={"project_id": str(seed.workspace.id)},
                    deliverable_preset="report",
                ),
                start=False,
            )
            await service.submit_report(
                task,
                TaskReportIn(state="ready", summary="no artifact yet", evidence={}),
                source="worker",
            )

            # 有 findings 且没有忽略原因 → 409，任务不被标记完成
            with pytest.raises(HTTPException) as blocked:
                await service.control_task(
                    user, str(task.id), TaskControlIn(action="done")
                )
            assert blocked.value.status_code == 409
            assert "交付前检查未通过" in blocked.value.detail
            row = await db.get(PaTask, task.id)
            assert row.stage != "done"
            assert not (row.meta or {}).get("manually_done")

            with pytest.raises(HTTPException) as blank_reason:
                await service.control_task(
                    user,
                    str(task.id),
                    TaskControlIn(action="done", meta={"preflight_override_reason": "   "}),
                )
            assert blank_reason.value.status_code == 409

            done = await service.control_task(
                user,
                str(task.id),
                TaskControlIn(
                    action="done",
                    meta={"preflight_override_reason": "用户确认先交付，报告后补"},
                ),
            )
            assert done["stage"] == "done"
            row = await db.get(PaTask, task.id)
            waived = (row.meta or {}).get("preflight_waived")
            assert waived["reason"] == "用户确认先交付，报告后补"
            assert "missing_artifacts" in {f["code"] for f in waived["findings"]}
            events = (
                await db.execute(
                    select(PaTaskEvent).where(
                        PaTaskEvent.task_id == task.id,
                        PaTaskEvent.type == "task/preflight_waived",
                    )
                )
            ).scalars().all()
            assert len(events) == 1
            assert events[0].payload["reason"] == "用户确认先交付，报告后补"
            audits = (
                await db.execute(
                    select(PluginAudit).where(
                        PluginAudit.profile == "pa-delivery",
                        PluginAudit.action == "preflight_waive",
                    )
                )
            ).scalars().all()
            assert len(audits) == 1
            assert audits[0].user_id == user.id
            assert audits[0].detail["reason"] == "用户确认先交付，报告后补"
            assert "missing_artifacts" in audits[0].detail["findings"]

            # 契约通过时 done 直接完成，不产生忽略记录
            clean = await service._create_task(
                user,
                TaskSpecIn(
                    title="Clean delivery",
                    goal="deliver",
                    project_ref={"project_id": str(seed.workspace.id)},
                ),
                start=False,
            )
            await service.submit_report(
                clean,
                TaskReportIn(state="ready", summary="done", evidence={}),
                source="worker",
            )
            done_clean = await service.control_task(
                user, str(clean.id), TaskControlIn(action="done")
            )
            assert done_clean["stage"] == "done"
            clean_row = await db.get(PaTask, clean.id)
            assert not (clean_row.meta or {}).get("preflight_waived")
            clean_audits = (
                await db.execute(
                    select(PluginAudit).where(
                        PluginAudit.profile == "pa-delivery",
                        PluginAudit.target == str(clean.id),
                    )
                )
            ).scalars().all()
            assert clean_audits == []

    _with_db(monkeypatch, run)
