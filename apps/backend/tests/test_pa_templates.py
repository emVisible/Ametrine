"""PA 自定义任务模板 CRUD、内置只读、隔离与派发快照。"""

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
from src.models import Base, BuildWorkspace, PaTask, Role, User
from src.pa.controller import (
    pa_create_task_template,
    pa_delete_task_template,
    pa_list_task_templates,
    pa_update_task_template,
)
from src.pa.dto import TaskSpecIn, TaskTemplateIn, TaskTemplatePatchIn
from src.pa.service import PaTaskService
from src.pa.templates import BUILTIN_TEMPLATES, get_template


async def _noop_record(**kwargs):
    return None


def _with_db(monkeypatch, callback):
    from src.build import service as build_service_module

    monkeypatch.setattr(build_service_module.activity, "record", _noop_record)
    schema = f"test_pa_tpl_{uuid.uuid4().hex[:8]}"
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

    async def start_turn(self, user, session_id, prompt, attachments=None, *, mode="queue", **kwargs):
        self.started.append({"session_id": session_id, "prompt": prompt, "kwargs": kwargs})
        return {"run_id": str(uuid.uuid4()), "session_id": session_id}


async def _seed(factory, tmp_path: Path):
    async with factory() as db:
        db.add(Role(id=1, name="user"))
        await db.flush()
        users = []
        for idx in range(2):
            user = User(
                name=f"tpl-{idx}-{uuid.uuid4().hex[:6]}",
                password="x",
                role_id=1,
                is_active=True,
                token_version=0,
            )
            db.add(user)
            users.append(user)
        await db.flush()
        ws = BuildWorkspace(
            user_id=users[0].id,
            name="Tpl Repo",
            path=str(tmp_path),
            root_path=str(tmp_path),
            slug=f"tpl-{uuid.uuid4().hex[:6]}",
            capabilities={},
            meta={"managed": True},
        )
        db.add(ws)
        await db.commit()
        for row in [*users, ws]:
            await db.refresh(row)
        return SimpleNamespace(user=users[0], other=users[1], workspace=ws)


def test_template_crud_builtin_readonly_and_user_isolation(monkeypatch, tmp_path):
    async def run(factory):
        seed = await _seed(factory, tmp_path)
        async with factory() as db:
            user = await db.get(User, seed.user.id)
            other = await db.get(User, seed.other.id)
            listed = await pa_list_task_templates(user=user, db=db)
            builtin_ids = {item["id"] for item in listed["items"]}
            assert {"standard", "deep_research"} <= builtin_ids
            assert all(item["builtin"] for item in listed["items"] if item["id"] in ("standard", "deep_research"))

            created = await pa_create_task_template(
                TaskTemplateIn(
                    name="发版检查",
                    instructions="逐项检查清单并给出结论",
                    acceptance=["测试通过", "无阻塞项"],
                    default_dispatch_mode="new_session",
                    deliverable_preset="report",
                ),
                user=user,
                db=db,
            )
            assert created["name"] == "发版检查"
            assert created["builtin"] is False
            tpl_id = created["id"]
            assert any(item["id"] == tpl_id for item in (await pa_list_task_templates(user=user, db=db))["items"])
            # 其他用户看不到也改不了
            assert all(item["id"] != tpl_id for item in (await pa_list_task_templates(user=other, db=db))["items"])
            with pytest.raises(HTTPException) as denied:
                await pa_update_task_template(tpl_id, TaskTemplatePatchIn(name="偷改"), user=other, db=db)
            assert denied.value.status_code == 404
            with pytest.raises(HTTPException) as delete_denied:
                await pa_delete_task_template(tpl_id, user=other, db=db)
            assert delete_denied.value.status_code == 404
            # 内置模板只读
            with pytest.raises(HTTPException) as builtin_patch:
                await pa_update_task_template("standard", TaskTemplatePatchIn(name="改名"), user=user, db=db)
            assert builtin_patch.value.status_code == 403
            with pytest.raises(HTTPException) as builtin_delete:
                await pa_delete_task_template("deep_research", user=user, db=db)
            assert builtin_delete.value.status_code == 403
            # 更新自定义
            updated = await pa_update_task_template(
                tpl_id,
                TaskTemplatePatchIn(instructions="新指令", acceptance=["新验收"], default_dispatch_mode="new_worktree"),
                user=user,
                db=db,
            )
            assert updated["instructions"] == "新指令"
            assert updated["acceptance"] == ["新验收"]
            assert updated["default_dispatch_mode"] == "new_worktree"
            # 重名拒绝
            with pytest.raises(HTTPException) as dup:
                await pa_create_task_template(TaskTemplateIn(name="发版检查"), user=user, db=db)
            assert dup.value.status_code == 409
            user = await db.get(User, seed.user.id)
            # 删除后列表消失
            deleted = await pa_delete_task_template(tpl_id, user=user, db=db)
            assert deleted["ok"] is True
            assert all(item["id"] != tpl_id for item in (await pa_list_task_templates(user=user, db=db))["items"])

    _with_db(monkeypatch, run)


def test_dispatch_template_snapshot_prompt_and_delete_keeps_history(monkeypatch, tmp_path):
    monkeypatch.setenv("AMETRINE_PA_WORKER_SLOTS", "10")

    async def run(factory):
        seed = await _seed(factory, tmp_path)
        async with factory() as db:
            user = await db.get(User, seed.user.id)
            created = await pa_create_task_template(
                TaskTemplateIn(
                    name="报告模板",
                    instructions="使用固定分析框架输出",
                    acceptance=["列出结论", "列出证据"],
                    default_dispatch_mode="new_session",
                ),
                user=user,
                db=db,
            )
            tpl_id = created["id"]
            service = PaTaskService(db)
            sup = FakeSupervisor()
            task = await service._create_task(
                user,
                TaskSpecIn(
                    title="Tpl task",
                    goal="检查发版",
                    project_ref={"project_id": str(seed.workspace.id)},
                    template_id=tpl_id,
                ),
                start=True,
                supervisor=sup,
            )
            detail = await service.get_task(user, str(task.id))
            assert detail["acceptance"] == ["列出结论", "列出证据"]
            assert detail["meta"]["task_template"]["name"] == "报告模板"
            assert detail["meta"]["task_template"]["instructions"] == "使用固定分析框架输出"
            assert detail["meta"]["deliverable_preset"] == "standard"
            assert "任务模板：报告模板" in sup.started[-1]["prompt"]
            assert "使用固定分析框架输出" in sup.started[-1]["prompt"]
            # 编辑/删除模板不影响已创建任务快照与提示词
            await pa_update_task_template(tpl_id, TaskTemplatePatchIn(instructions="被改掉的指令"), user=user, db=db)
            await pa_delete_task_template(tpl_id, user=user, db=db)
            again = await service.get_task(user, str(task.id))
            assert again["meta"]["task_template"]["instructions"] == "使用固定分析框架输出"
            stored = await db.get(PaTask, task.id)
            assert (stored.meta or {})["task_template"]["instructions"] == "使用固定分析框架输出"
            assert "被改掉的指令" not in (stored.meta or {}).get("initial_prompt", "")
            # 删除后用旧 template_id 派发明确 404
            with pytest.raises(HTTPException) as gone:
                await service._create_task(
                    user,
                    TaskSpecIn(
                        title="gone",
                        goal="should fail",
                        project_ref={"project_id": str(seed.workspace.id)},
                        template_id=tpl_id,
                    ),
                    start=False,
                    supervisor=sup,
                )
            assert gone.value.status_code == 404
            # 内置 deep_research 模板通过 template_id 派发也写入提示词
            task2 = await service._create_task(
                user,
                TaskSpecIn(
                    title="deep",
                    goal="调研",
                    project_ref={"project_id": str(seed.workspace.id)},
                    template_id="deep_research",
                ),
                start=True,
                supervisor=sup,
            )
            d2 = await service.get_task(user, str(task2.id))
            assert d2["meta"]["task_template"]["id"] == "deep_research"
            assert "多来源检索" in sup.started[-1]["prompt"]
            # 内置模板只读且 get_template 返回独立副本
            builtin = await get_template(db, user, "standard")
            assert builtin["name"] == BUILTIN_TEMPLATES[0]["name"]

    _with_db(monkeypatch, run)
