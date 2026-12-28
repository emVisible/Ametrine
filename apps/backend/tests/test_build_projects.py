"""S1-T1: 项目工作区/能力白名单/会话绑定 与 迁移链。"""

from __future__ import annotations

import asyncio
import importlib.util
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from src.build import capabilities, controller as build_controller, lock
from src.build.service import BuildService
from src.models import BuildWorkspace, PluginAudit

ROOT = Path(__file__).resolve().parents[3]


def _user(user_id: int = 7):
    return SimpleNamespace(id=user_id, role_id=1, tenant_id=1)


@pytest.fixture()
def allowed_root(tmp_path, monkeypatch):
    root = tmp_path / "host-root"
    root.mkdir()
    monkeypatch.setenv("AMETRINE_BUILD_PROJECT_ROOTS", str(root))
    monkeypatch.setenv("AMETRINE_BUILD_PROJECTS_ROOT", str(root / "managed"))
    return root


def test_capabilities_defaults_and_validation(allowed_root, tmp_path):
    default = capabilities.default_capabilities()
    assert default["network"] == {"mode": "off", "hosts": []}
    assert default["git"]["enabled"] is False
    assert default["write"] is True

    extra = allowed_root / "shared"
    extra.mkdir()
    caps = capabilities.normalize_capabilities(
        {
            "network": {"mode": "allowlist", "hosts": ["registry.npmjs.org", "Registry.NPMJS.org", "*.github.com:443"]},
            "extra_read_roots": [str(extra)],
            "git": {"enabled": True, "provider": "github", "scopes": ["repo"]},
            "write": False,
        },
        allowed_project_roots=[str(allowed_root)],
    )
    assert caps["network"]["hosts"] == [
        "registry.npmjs.org",
        "*.github.com:443",
    ]
    assert caps["extra_read_roots"] == [str(extra.resolve())]
    assert caps["git"] == {"enabled": True, "provider": "github", "scopes": ["repo"]}
    assert caps["write"] is False

    for bad in (
        {"network": {"mode": "open", "hosts": []}},
        {"network": {"mode": "allowlist", "hosts": ["https://example.com/x"]}},
        {"network": {"mode": "allowlist", "hosts": ["10.0.0.1:99999"]}},
        {"git": {"provider": "gitlab"}},
        {"unknown": 1},
        {"write": "yes"},
    ):
        with pytest.raises(ValueError):
            capabilities.normalize_capabilities(bad, allowed_project_roots=[str(allowed_root)])

    with pytest.raises(ValueError):
        capabilities.normalize_capabilities(
            {"extra_read_roots": [str(tmp_path / "outside")]},
            allowed_project_roots=[str(allowed_root)],
        )


def test_effective_capabilities_merges_session_override():
    project = {
        "network": {"mode": "allowlist", "hosts": ["registry.npmjs.org"]},
        "extra_read_roots": [],
        "git": {"enabled": True, "provider": "github", "scopes": ["repo"]},
        "write": True,
    }
    effective = capabilities.effective_capabilities(
        project,
        {"network": {"mode": "off", "hosts": []}},
        allowed_project_roots=[],
    )
    assert effective["network"]["mode"] == "off"
    # 未在会话覆盖里出现的键保留项目默认
    assert effective["git"]["enabled"] is True
    assert effective["write"] is True

    # partial 覆盖只记录显式字段，不会把项目能力重置成默认
    partial = capabilities.normalize_capabilities(
        {"write": False}, partial=True, allowed_project_roots=[]
    )
    assert partial == {"write": False}


def test_validate_project_root_allows_subdir_and_rejects_root_and_outside(allowed_root, tmp_path):
    repo = allowed_root / "repo"
    repo.mkdir()
    assert lock.validate_project_root(str(repo)) == repo.resolve()
    assert str(allowed_root.resolve()) in lock.describe_project_roots()

    with pytest.raises(ValueError, match="白名单根目录本身"):
        lock.validate_project_root(str(allowed_root))
    outside = tmp_path / "outside"
    outside.mkdir()
    with pytest.raises(ValueError, match="不在允许根白名单内"):
        lock.validate_project_root(str(outside))
    with pytest.raises(ValueError, match="不存在"):
        lock.validate_project_root(str(allowed_root / "missing"))
    with pytest.raises(ValueError, match="绝对路径"):
        lock.validate_project_root("relative/repo")


def test_asset_roots_default_to_stoa_skills_only(monkeypatch, tmp_path):
    skills = tmp_path / "Stoa" / "skills"
    skills.mkdir(parents=True)
    monkeypatch.setenv("AMETRINE_BUILD_ASSET_ROOTS", str(skills))
    assert lock.asset_roots() == [skills.resolve()]


class _Result:
    def __init__(self, value=None):
        self.value = value

    def scalar_one_or_none(self):
        return self.value


class _WorkspaceDb:
    def __init__(self) -> None:
        self.added: list = []
        self.commits = 0
        self.execute_results: list = []

    async def execute(self, stmt):
        return _Result(self.execute_results.pop(0) if self.execute_results else None)

    def add(self, row):
        self.added.append(row)

    async def commit(self):
        self.commits += 1

    async def rollback(self):
        return None

    async def refresh(self, row):
        if getattr(row, "id", None) is None:
            row.id = uuid.uuid4()


async def _noop_record(**kwargs):
    return None


def test_create_workspace_binds_existing_repo_and_rejects_outside(allowed_root, tmp_path, monkeypatch):
    from src.build import service as service_module

    monkeypatch.setattr(service_module.activity, "record", _noop_record)
    repo = allowed_root / "real-repo"
    repo.mkdir()
    (repo / ".git").mkdir()
    db = _WorkspaceDb()
    row = asyncio.run(
        BuildService(db).create_workspace(_user(), name="Real Repo", path=str(repo))
    )
    assert row.path == str(repo.resolve())
    assert row.root_path == str(repo.resolve())
    assert row.slug == "Real-Repo" or row.slug == "real-repo"
    assert row.capabilities["network"]["mode"] == "off"
    serialized = BuildService.serialize_workspace(row)
    assert serialized["root_path"] == str(repo.resolve())
    assert serialized["capabilities"]["write"] is True
    assert serialized["managed"] is False

    outside = tmp_path / "outside-repo"
    outside.mkdir()
    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            BuildService(_WorkspaceDb()).create_workspace(
                _user(), name="bad", path=str(outside)
            )
        )
    assert exc.value.status_code == 422

    # 重复路径 409（第一次 execute 是租户允许根策略查询）
    dup_db = _WorkspaceDb()
    dup_db.execute_results = [None, SimpleNamespace()]
    with pytest.raises(HTTPException) as exc2:
        asyncio.run(
            BuildService(dup_db).create_workspace(_user(), name="dup", path=str(repo))
        )
    assert exc2.value.status_code == 409


def test_create_workspace_managed_uses_projects_root(allowed_root, monkeypatch):
    from src.build import service as service_module

    monkeypatch.setattr(service_module.activity, "record", _noop_record)
    db = _WorkspaceDb()
    row = asyncio.run(
        BuildService(db).create_workspace(_user(), name="My App", slug="my-app")
    )
    expected = (allowed_root / "managed" / "u7" / "t1" / "my-app").resolve()
    assert row.path == str(expected)
    assert expected.is_dir()
    assert row.meta["managed"] is True
    assert row.slug == "my-app"
    assert row.root_path == str(expected)


def test_pick_visible_workspace_ignores_internal_worktrees():
    from src.build.projects import pick_visible_workspace

    worktree = SimpleNamespace(meta={"worktree_of": "parent-id"})
    project = SimpleNamespace(meta={})
    other = SimpleNamespace(meta={"managed": True})
    assert pick_visible_workspace([worktree, project, other]) is project
    assert pick_visible_workspace([worktree]) is None
    assert pick_visible_workspace([]) is None


def test_update_workspace_capabilities_requires_confirm_and_audits(allowed_root, monkeypatch):
    from src.build import service as service_module

    monkeypatch.setattr(service_module.activity, "record", _noop_record)
    workspace = BuildWorkspace(
        user_id=7,
        tenant_id=1,
        name="Repo",
        path=str(allowed_root / "repo"),
        root_path=str(allowed_root / "repo"),
        slug="repo",
        capabilities=capabilities.default_capabilities(),
    )
    workspace.id = uuid.uuid4()

    class _Db(_WorkspaceDb):
        async def get(self, model, key):
            return workspace

    extra = allowed_root / "shared"
    extra.mkdir()
    payload = {
        "network": {"mode": "allowlist", "hosts": ["registry.npmjs.org"]},
        "extra_read_roots": [str(extra)],
        "git": {"enabled": True, "provider": "github", "scopes": ["repo"]},
        "write": True,
    }
    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            BuildService(_Db()).update_workspace(
                _user(), str(workspace.id), capabilities_raw=payload
            )
        )
    assert exc.value.status_code == 422

    db = _Db()
    row = asyncio.run(
        BuildService(db).update_workspace(
            _user(), str(workspace.id), capabilities_raw=payload, confirm=True
        )
    )
    assert row.capabilities["network"]["hosts"] == ["registry.npmjs.org"]
    audits = [item for item in db.added if isinstance(item, PluginAudit)]
    assert audits and audits[0].action == "project_capabilities"
    assert audits[0].detail["confirm"] is True
    assert "https://" not in str(audits[0].detail)


def test_create_session_binds_selected_workspace(monkeypatch):
    from src.build import service as service_module

    captured = {}

    class _Db(_WorkspaceDb):
        async def scalar(self, stmt):
            return 0

    async def fake_get_workspace(self, user, workspace_id, **kwargs):
        captured["workspace_id"] = workspace_id
        return SimpleNamespace(id=uuid.uuid4(), path="/tmp/project", tenant_id=1, user_id=7)

    monkeypatch.setattr(BuildService, "get_workspace", fake_get_workspace)
    monkeypatch.setattr(service_module.bindings, "current", lambda role: "bound")
    monkeypatch.setattr(service_module.activity, "record", _noop_record)
    db = _Db()
    row = asyncio.run(
        BuildService(db).create_session(
            _user(), title="t", workspace_id="11111111-1111-1111-1111-111111111111"
        )
    )
    assert captured["workspace_id"] == "11111111-1111-1111-1111-111111111111"
    assert row.meta == {}
    assert any(isinstance(item, type(row)) for item in db.added)


def test_project_routes_registered():
    from main import app

    paths = app.openapi()["paths"]
    assert "get" in paths["/api/build/project-roots"]
    assert "post" in paths["/api/build/workspaces"]
    assert "patch" in paths["/api/build/workspaces/{workspace_id}"]
    assert "delete" in paths["/api/build/workspaces/{workspace_id}"]
    assert "patch" in paths["/api/build/sessions/{session_id}/capabilities"]
    assert "post" in paths["/api/build/sessions/{session_id}/command"]
    assert "get" in paths["/api/build/workspaces/{workspace_id}/files/tree"]
    assert "get" in paths["/api/build/workspaces/{workspace_id}/files/content"]
    assert "get" in paths["/api/build/workspaces/{workspace_id}/git/status"]
    assert "get" in paths["/api/build/workspaces/{workspace_id}/git/diff"]
    assert "post" in paths["/api/build/workspaces/{workspace_id}/git/commit"]
    assert "get" in paths["/api/build/refs/candidates"]
    assert "post" in paths["/api/build/sessions/{session_id}/artifacts/{artifact_id}/import-kb"]
    assert "post" in paths["/api/build/sessions/{session_id}/artifacts/{artifact_id}/reveal"]
    assert "get" in paths["/api/build/sessions/{session_id}/artifacts/{artifact_id}/versions"]
    assert "post" in paths["/api/build/sessions/{session_id}/artifacts/{artifact_id}/restore"]
    assert "delete" in paths["/api/build/sessions/{session_id}/artifacts/{artifact_id}"]
    assert "post" in paths["/api/build/tools/kb_list"]
    assert "post" in paths["/api/build/tools/kb_search"]
    assert "post" in paths["/api/build/tools/kb_import"]
    assert "/api/build/tools/memory_write" not in paths
    assert "/api/build/tools/personal_ledger" not in paths
    assert "post" in paths["/api/pa/tasks"]
    assert "get" in paths["/api/pa/tasks"]
    assert "get" in paths["/api/pa/tasks/{task_id}"]
    assert "post" in paths["/api/pa/tasks/{task_id}/control"]
    assert "get" in paths["/api/pa/tasks/{task_id}/timeline"]
    assert "get" in paths["/api/pa/deliverable-presets"]
    assert "post" in paths["/api/pa/amy/propose"]
    assert "post" in paths["/api/pa/amy/memory"]
    assert "get" in paths["/api/pa/attention"]
    assert "post" in paths["/api/pa/attention/{attention_id}/respond"]
    assert "post" in paths["/api/pa/tasks/{task_id}/inputs"]
    assert "get" in paths["/api/pa/effects"]
    assert "get" in paths["/api/pa/health"]
    assert "get" in paths["/api/pa/prompts"]
    assert "post" in paths["/api/pa/prompts"]
    assert "post" in paths["/api/pa/prompts/preview"]
    assert "post" in paths["/api/pa/prompts/rollback"]
    assert "get" in paths["/api/pa/prompts/diff"]
    assert "get" in paths["/api/pa/sources"]
    assert "post" in paths["/api/pa/sources"]
    assert "post" in paths["/api/pa/sources/{source_id}/poll"]
    assert "get" in paths["/api/pa/triggers"]
    assert "post" in paths["/api/pa/triggers/{trigger_id}/{action}"]
    assert "get" in paths["/api/pa/policy"]
    assert "post" in paths["/api/pa/policy"]
    assert "get" in paths["/api/pa/tasks/{task_id}/export"]
    assert "delete" in paths["/api/pa/tasks/{task_id}/data"]
    assert "post" in paths["/api/pa/tools/task_report"]
    assert "post" in paths["/api/pa/tools/attention"]
    assert "post" in paths["/api/pa/tools/context_read"]
    assert "post" in paths["/api/pa/tools/evidence"]


def test_m1_migrations_single_head_and_revises_previous_head():
    versions = ROOT / "apps" / "backend" / "alembic" / "versions"
    revisions: dict[str, str | None] = {}
    for path in versions.glob("*.py"):
        spec = importlib.util.spec_from_file_location(path.stem, path)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        revisions[module.revision] = module.down_revision
    heads = [rev for rev in revisions if rev not in set(revisions.values())]
    assert heads == ["d6a7b8c9d0e1"]
    assert revisions["d6a7b8c9d0e1"] == "c5f6a7b8c9d0"
    assert revisions["a3d4e5f6a7b8"] == "z2c3d4e5f6a7"
    assert revisions["z2c3d4e5f6a7"] == "y1b2c3d4e5f6"
    assert revisions["y1b2c3d4e5f6"] == "x0a1b2c3d4e5"
    assert revisions["w9f0a1b2c3d4"] == "v8e9f0a1b2c3"
    assert revisions["v8e9f0a1b2c3"] == "u7d8e9f0a1b2"
    assert revisions["u7d8e9f0a1b2"] == "t6c7d8e9f0a1"
    assert revisions["t6c7d8e9f0a1"] == "s5b6c7d8e9f0"
    assert revisions["s5b6c7d8e9f0"] == "r4a5b6c7d8e9"
    assert revisions["m9b0c1d2e3f4"] == "l8a9b0c1d2e3"
    assert revisions["l8a9b0c1d2e3"] == "k7f8a9b0c1d2"
    assert revisions["k7f8a9b0c1d2"] == "j6e7f8a9b0c1"
    assert revisions["j6e7f8a9b0c1"] == "i5d6e7f8a9b0"
    assert revisions["i5d6e7f8a9b0"] == "h4c5d6e7f8a9"
    assert revisions["g3b4c5d6e7f8"] == "f2a3b4c5d6e7"
    assert revisions["f2a3b4c5d6e7"] == "e1f2a3b4c5d6"
    assert revisions["e1f2a3b4c5d6"] == "d9e4f6a1b3c5"
    assert revisions["d9e4f6a1b3c5"] == "c8f3d5e9a2b4"
    assert revisions["c8f3d5e9a2b4"] == "b7e2c4d8f1a3"
    assert revisions["b7e2c4d8f1a3"] == "a9b0c1d2e3f4"
    assert revisions["a9b0c1d2e3f4"] == "e1c2d3f4a5b6"


def test_empty_session_capabilities_clear_override(monkeypatch):
    from src.build import service as service_module

    async def noop_record(**kwargs):
        return None

    monkeypatch.setattr(service_module.activity, "record", noop_record)

    async def fake_allowed_roots(*args, **kwargs):
        return []

    monkeypatch.setattr(service_module.root_policy, "allowed_roots_for_db", fake_allowed_roots)
    session = SimpleNamespace(
        id=uuid.uuid4(),
        title="s",
        meta={"capabilities": {"network": {"mode": "full", "hosts": []}}},
        updated_at=None,
    )

    async def fake_get_session(self, user, session_id):
        return session

    monkeypatch.setattr(BuildService, "get_session", fake_get_session)

    class _Db:
        def __init__(self):
            self.added = []

        def add(self, item):
            self.added.append(item)

        async def commit(self):
            return None

        async def refresh(self, item):
            return None

    db = _Db()
    row = asyncio.run(
        BuildService(db).update_session_capabilities(
            _user(), str(session.id), {}, confirm=True
        )
    )
    assert "capabilities" not in row.meta
    audits = [item for item in db.added if isinstance(item, PluginAudit)]
    assert audits and audits[0].action == "session_capabilities"
    assert audits[0].detail.get("cleared") is True
