"""M1：AgentPolicy 默认值、校验、持久化、用户/管理员覆盖与运行时缓存失效。"""

from __future__ import annotations

import asyncio
import importlib.util
import uuid
from pathlib import Path

import httpx
import pytest
from alembic import op as alembic_op
from alembic.migration import MigrationContext
from alembic.operations import Operations
from pydantic import ValidationError
from sqlalchemy import inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from main import app
from src.agent import policy as policy_mod
from src.client import get_relation_db
from src.config import postgre_addr
from src.models import AgentSetting, Base, Role, User
from src.user.auth.service import get_current_user


def _with_db(monkeypatch, callback):
    schema = f"test_agent_policy_{uuid.uuid4().hex[:8]}"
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


def test_default_policy_full_capabilities_and_validation():
    policy = policy_mod.AgentPolicy()
    assert policy.mode == "agent"
    assert set(policy.tool_groups) == set(policy_mod.TOOL_GROUP_IDS)
    assert all(group.enabled for group in policy.tool_groups.values())
    assert policy.permission == "workspace-write"
    assert policy.max_permission == "workspace-write"
    assert policy.approval_policy == "ask"
    assert policy.model_role == "build"
    assert policy.fallback_on_unavailable == "chat_degraded"
    assert policy_mod.preset_disabled_rows(policy) == ()
    assert policy_mod.disabled_bundle_tools(policy) == ()

    disabled_web = policy_mod.apply_policy_patch(
        policy,
        policy_mod.AgentPolicyPatch(tool_groups={"web": policy_mod.ToolGroupPolicy(enabled=False)}),
    )
    assert "tool-web" in policy_mod.preset_disabled_rows(disabled_web)
    assert disabled_web.tool_groups["filesystem"].enabled is True

    disabled_bundle = policy_mod.apply_policy_patch(
        policy,
        policy_mod.AgentPolicyPatch(
            tool_groups={"ametrine": policy_mod.ToolGroupPolicy(enabled=False)}
        ),
    )
    assert policy_mod.disabled_bundle_tools(disabled_bundle) == policy_mod.BUNDLE_TOOL_IDS
    assert policy_mod.preset_disabled_rows(disabled_bundle) == ()
    assert policy_mod.preset_policy_env(disabled_bundle) == {
        "AMETRINE_AGENT_BUNDLE_TOOLS_DISABLED": "1"
    }

    with pytest.raises(ValidationError):
        policy_mod.AgentPolicyPatch.model_validate({"tool_groups": {"nope": {"enabled": False}}})
    with pytest.raises(ValidationError):
        policy_mod.AgentPolicyPatch.model_validate({"budgets": {"max_turns": 0}})
    with pytest.raises(ValidationError):
        policy_mod.AgentPolicy.model_validate({"permission": "danger-full-access"})
    raised = policy_mod.apply_policy_patch(
        policy,
        policy_mod.AgentPolicyPatch(tool_groups={"web": policy_mod.ToolGroupPolicy(enabled=False)}),
    )
    # 传空 patch 不会覆盖其它字段；提高上限后可放开权限
    with pytest.raises(ValidationError):
        policy_mod.apply_policy_patch(
            raised, policy_mod.AgentPolicyPatch(permission="danger-full-access")
        )
    full = policy_mod.apply_policy_patch(
        raised,
        policy_mod.AgentPolicyPatch(max_permission="danger-full-access", permission="danger-full-access"),
    )
    assert full.permission == "danger-full-access"
    assert full.tool_groups["web"].enabled is False
    assert full.tool_groups["shell"].enabled is True


def test_agent_setting_migration_upgrade_and_downgrade(monkeypatch):
    async def run(factory):
        path = Path(__file__).resolve().parents[1] / "alembic" / "versions" / "a9f0b1c2d3e4_agent_setting.py"
        spec = importlib.util.spec_from_file_location("agent_setting_migration", path)
        module = importlib.util.module_from_spec(spec)
        assert spec and spec.loader
        spec.loader.exec_module(module)
        assert module.revision == "a9f0b1c2d3e4"
        assert module.down_revision == "e7b8c9d0e1f2"
        async with factory() as db:
            conn = await db.connection()

            def _run(sync_conn):
                schema_name = sync_conn.exec_driver_sql("SELECT current_schema()").scalar()
                # 模拟升级前 schema：先去掉 create_all 建出的新表
                sync_conn.exec_driver_sql("DROP TABLE IF EXISTS agent_setting")
                with Operations.context(MigrationContext.configure(sync_conn)):
                    module.upgrade()
                assert "agent_setting" in inspect(sync_conn).get_table_names(
                    schema=schema_name
                )
                columns = {
                    c["name"]
                    for c in inspect(sync_conn).get_columns(
                        "agent_setting", schema=schema_name
                    )
                }
                assert {"id", "policy", "updated_at", "updated_by"} <= columns
                with Operations.context(MigrationContext.configure(sync_conn)):
                    module.downgrade()
                assert (
                    sync_conn.exec_driver_sql(
                        "SELECT to_regclass(format('%I.agent_setting', current_schema()))"
                    ).scalar()
                    is None
                )
                # downgrade 后再恢复，便于同一 schema 继续使用模型
                with Operations.context(MigrationContext.configure(sync_conn)):
                    module.upgrade()
                assert (
                    sync_conn.exec_driver_sql(
                        "SELECT to_regclass(format('%I.agent_setting', current_schema()))"
                    ).scalar()
                    is not None
                )

            await conn.run_sync(_run)
            await db.commit()

    _with_db(monkeypatch, run)


def test_policy_persistence_and_resolution(monkeypatch):
    async def run(factory):
        async with factory() as db:
            db.add_all([Role(id=1, name="user"), Role(id=3, name="admin")])
            await db.flush()
            admin = User(
                name=f"admin-{uuid.uuid4().hex[:6]}",
                password="x",
                role_id=3,
                is_active=True,
                token_version=0,
                preferences={},
            )
            user = User(
                name=f"user-{uuid.uuid4().hex[:6]}",
                password="x",
                role_id=1,
                is_active=True,
                token_version=0,
                preferences={"agent": {"mode": "chat"}},
            )
            db.add_all([admin, user])
            await db.commit()
            await db.refresh(admin)
            await db.refresh(user)

            # 默认无策略：用户偏好 chat 生效
            resolved = await policy_mod.resolve_agent_policy(db, user)
            assert resolved.policy.mode == "chat" and resolved.mode_source == "user"
            assert (await policy_mod.load_admin_policy(db)).mode == "agent"

            saved = await policy_mod.save_admin_policy(
                db,
                actor=admin,
                patch=policy_mod.AgentPolicyPatch(
                    tool_groups={"shell": policy_mod.ToolGroupPolicy(enabled=False)},
                    approval_policy="never",
                    budgets=policy_mod.AgentBudgets(max_turns=4),
                ),
            )
            assert saved.tool_groups["shell"].enabled is False
            assert saved.approval_policy == "never" and saved.budgets.max_turns == 4
            row = await db.get(AgentSetting, 1)
            assert row is not None and row.updated_by == admin.id
            assert row.policy["tool_groups"]["shell"]["enabled"] is False
            # 持久化后的策略字段完整保留
            reloaded = await policy_mod.load_admin_policy(db)
            assert reloaded.tool_groups["web"].enabled is True
            assert reloaded.budgets.project_brief_chars == 3000

            # 管理员关闭用户切换：用户偏好被忽略，回到 admin mode
            await policy_mod.save_admin_policy(
                db, actor=admin, patch=policy_mod.AgentPolicyPatch(allow_user_mode_switch=False)
            )
            resolved = await policy_mod.resolve_agent_policy(db, user)
            assert resolved.policy.mode == "agent" and resolved.mode_source == "admin"

            # 管理员全局 chat：用户即使偏好 agent 也不能启用
            user.preferences = {"agent": {"mode": "agent"}}
            await db.commit()
            await policy_mod.save_admin_policy(
                db, actor=admin, patch=policy_mod.AgentPolicyPatch(mode="chat", allow_user_mode_switch=True)
            )
            resolved = await policy_mod.resolve_agent_policy(db, user)
            assert resolved.policy.mode == "chat" and resolved.mode_source == "admin"

    _with_db(monkeypatch, run)


def _overlay_entry(block: str, entry_id: str) -> str:
    lines = block.splitlines()
    marker = f"- id: {entry_id}"
    start = next(i for i, line in enumerate(lines) if line.strip() == marker)
    indent = len(lines[start]) - len(lines[start].lstrip())
    out = [lines[start]]
    for line in lines[start + 1 :]:
        if line.strip() and (len(line) - len(line.lstrip())) == indent and line.strip().startswith("- id:"):
            break
        out.append(line)
    return "\n".join(out)


def test_overlay_policy_disabled_rows_persona_and_approval_never(tmp_path, monkeypatch):
    from src.build import lock
    from src.build.dsh import EngineSupervisor
    from src.build.preset_overlay import preset_block

    block = preset_block(
        lock.runtime_dir(),
        "standard",
        disabled_rows=("tool-web", "tool-bash", "tool-plugin-manager"),
        persona_prefix="Amy\n第二行",
    )
    # 禁用组只给对应行加 disabled: true；未禁用行保持完整
    assert "disabled: true" in _overlay_entry(block, "tool-web")
    bash_entry = _overlay_entry(block, "tool-bash")
    assert "disabled: true" in bash_entry and "!!js" not in bash_entry
    assert "disabled: true" in _overlay_entry(block, "tool-plugin-manager")
    assert "disabled: true" not in _overlay_entry(block, "tool-fs")
    assert "id: tool-skill" in block and "id: tool-subagent" in block
    # persona prefix 注入为 YAML 双引号字符串，保留换行转义
    assert 'prefix: "Amy\\n第二行"' in block
    # 政策要求的行不存在 -> fail-closed
    with pytest.raises(RuntimeError, match="fail-closed"):
        preset_block(lock.runtime_dir(), "standard", disabled_rows=("tool-does-not-exist",))

    monkeypatch.setattr(lock, "gateway_base", lambda: "http://127.0.0.1:3000/api/build/gateway/v1")
    monkeypatch.setattr(lock, "skill_dirs", lambda: [])
    overlay = tmp_path / "overlay.yml"
    EngineSupervisor()._write_overlay(
        overlay,
        kind="build",
        control=False,
        permission_mode="workspace-write",
        disabled_rows=("tool-web",),
        persona_prefix="Amy persona",
        approval_policy="never",
    )
    text = overlay.read_text(encoding="utf-8")
    assert "disabled: true" in _overlay_entry(text, "tool-web")
    assert "approval: never" in text and "approval: ask" not in text
    assert "defaultPreset: workspace-write" in text
    assert 'prefix: "Amy persona"' in text


def test_runtime_env_merges_bundle_policy_env(monkeypatch, tmp_path):
    from src.build import lock
    from src.build.dsh import EngineSupervisor
    from src.build.gateway import GatewayGrant

    monkeypatch.setattr(lock, "user_dsh_home", lambda uid: tmp_path / "dsh" / f"u{uid}")
    monkeypatch.setenv("AMETRINE_AGENT_BUNDLE_TOOLS_DISABLED", "0")
    grant = GatewayGrant(token="build-token", user_id=7, tenant_id=1, session_id="s1")
    env = EngineSupervisor()._runtime_env(
        grant, None, None, extra_env={"AMETRINE_AGENT_BUNDLE_TOOLS_DISABLED": "1"}
    )
    assert env["AMETRINE_AGENT_BUNDLE_TOOLS_DISABLED"] == "1"
    assert env["AMETRINE_BUILD_TOKEN"] == "build-token"
    env_default = EngineSupervisor()._runtime_env(grant, None, None)
    assert "AMETRINE_AGENT_BUNDLE_TOOLS_DISABLED" not in env_default


def test_agent_policy_routes_permissions_and_preferences(monkeypatch):
    calls = []

    async def run(factory):
        async with factory() as db:
            db.add_all([Role(id=1, name="user"), Role(id=3, name="admin")])
            await db.flush()
            admin = User(
                name=f"admin-{uuid.uuid4().hex[:6]}",
                password="x",
                role_id=3,
                is_active=True,
                token_version=0,
                preferences={},
            )
            user = User(
                name=f"user-{uuid.uuid4().hex[:6]}",
                password="x",
                role_id=1,
                is_active=True,
                token_version=0,
                preferences={},
            )
            db.add_all([admin, user])
            await db.commit()
            await db.refresh(admin)
            await db.refresh(user)

            holder = {"user": user}

            async def override_db():
                yield db

            async def fake_invalidate():
                calls.append("invalidate")
                return 2

            app.dependency_overrides[get_relation_db] = override_db
            app.dependency_overrides[get_current_user] = lambda: holder["user"]
            monkeypatch.setattr(policy_mod, "invalidate_agent_runtime_caches", fake_invalidate)
            try:
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://test"
                ) as client:
                    holder["user"] = user
                    r = await client.get("/api/agent/policy")
                    assert r.status_code == 200
                    data = r.json()["data"]
                    assert data["effective"]["mode"] == "agent"
                    assert data["admin_policy"] is None
                    assert data["user_mode_allowed"] is True
                    assert set(data["runtime"]) == {
                        "runtime_present",
                        "build_bound",
                        "build_degraded",
                        "reason",
                    }

                    r = await client.put(
                        "/api/agent/policy",
                        json={"tool_groups": {"web": {"enabled": False}}},
                    )
                    assert r.status_code == 403

                    holder["user"] = admin
                    r = await client.get("/api/agent/policy")
                    assert r.status_code == 200 and r.json()["data"]["admin_policy"] is not None

                    r = await client.put(
                        "/api/agent/policy",
                        json={"tool_groups": {"web": {"enabled": False}}},
                    )
                    assert r.status_code == 200
                    body = r.json()["data"]
                    assert body["policy"]["tool_groups"]["web"]["enabled"] is False
                    assert body["policy"]["tool_groups"]["shell"]["enabled"] is True
                    assert body["invalidated_runtimes"] == 2
                    assert calls == ["invalidate"]

                    r = await client.put(
                        "/api/agent/policy",
                        json={"tool_groups": {"nope": {"enabled": False}}},
                    )
                    assert r.status_code == 422
                    r = await client.put(
                        "/api/agent/policy",
                        json={"permission": "danger-full-access"},
                    )
                    assert r.status_code == 422
                    r = await client.put(
                        "/api/agent/policy",
                        json={"max_permission": "danger-full-access"},
                    )
                    assert r.status_code == 200

                    # 用户切 chat 并生效
                    holder["user"] = user
                    r = await client.put("/api/agent/preferences", json={"mode": "chat"})
                    assert r.status_code == 200
                    assert r.json()["data"]["effective_mode"] == "chat"
                    r = await client.get("/api/agent/policy")
                    assert r.json()["data"]["effective"]["mode"] == "chat"
                    assert r.json()["data"]["user_mode"] == "chat"

                    # 管理员关掉用户切换 -> 403，有效模式回到 admin
                    holder["user"] = admin
                    r = await client.put(
                        "/api/agent/policy", json={"allow_user_mode_switch": False}
                    )
                    assert r.status_code == 200
                    holder["user"] = user
                    r = await client.put("/api/agent/preferences", json={"mode": "agent"})
                    assert r.status_code == 403
                    r = await client.get("/api/agent/policy")
                    assert r.json()["data"]["effective"]["mode"] == "agent"

                    # 管理员全局 chat 是硬开关：用户不能切回 agent
                    holder["user"] = admin
                    r = await client.put(
                        "/api/agent/policy",
                        json={"mode": "chat", "allow_user_mode_switch": True},
                    )
                    assert r.status_code == 200
                    holder["user"] = user
                    r = await client.put("/api/agent/preferences", json={"mode": "agent"})
                    assert r.status_code == 409
                    r = await client.get("/api/agent/policy")
                    assert r.json()["data"]["effective"]["mode"] == "chat"
                    assert r.json()["data"]["mode_source"] == "admin"
            finally:
                app.dependency_overrides.pop(get_relation_db, None)
                app.dependency_overrides.pop(get_current_user, None)

    _with_db(monkeypatch, run)
