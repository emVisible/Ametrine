"""Build 路由表的低成本回归：装饰器被误删时，前端会收到 405 而不是数据。"""

import asyncio
from types import SimpleNamespace

from main import app
from src.build import context as build_context_service
from src.build import controller as build_controller


def test_build_session_routes_are_registered():
    paths = app.openapi()["paths"]
    detail = paths["/api/build/sessions/{session_id}"]
    assert "get" in detail
    assert "delete" in detail
    assert "patch" in detail
    assert "post" in paths["/api/build/sessions"]
    assert "post" in paths["/api/build/sessions/{session_id}/continue"]
    assert "get" in paths["/api/build/sessions/{session_id}/events"]
    assert "post" in paths["/api/build/sessions/{session_id}/jobs/{job_id}/kill"]
    assert "get" in paths["/api/build/sessions/{session_id}/jobs/control"]
    assert "get" in paths["/api/build/local-roots"]
    assert "post" in paths["/api/build/local-roots"]
    assert "delete" in paths["/api/build/local-roots/{root_id}"]
    assert "get" in paths["/api/build/local-roots/{root_id}/entries"]


def test_ref_candidates_endpoint_delegates_to_context_service(monkeypatch):
    seen = {}

    async def fake_list(db, user, *, workspace_id=None, q=""):
        seen.update(db=db, user=user, workspace_id=workspace_id, q=q)
        return {"databases": [], "projects": [], "artifacts": [], "sessions": []}

    monkeypatch.setattr(build_context_service, "list_ref_candidates", fake_list)
    db = object()
    user = SimpleNamespace(id=7)
    result = asyncio.run(
        build_controller.build_ref_candidates(
            workspace_id="w1", q="basic", user=user, relation_db=db
        )
    )
    assert result["databases"] == []
    assert seen == {"db": db, "user": user, "workspace_id": "w1", "q": "basic"}


def test_kb_tool_endpoint_uses_context_service_not_endpoint_function(monkeypatch):
    async def fake_grant_user(request, relation_db):
        return SimpleNamespace(token="tok"), SimpleNamespace(id=7)

    async def fake_kb_list(db, user, *, database_name=None, collection_name=None):
        return {"databases": [], "collections": [], "documents": []}

    monkeypatch.setattr(build_controller, "_grant_user", fake_grant_user)
    monkeypatch.setattr(build_context_service, "kb_list", fake_kb_list)
    result = asyncio.run(
        build_controller.build_tool_kb_list(
            body=build_controller.KbListIn(),
            request=SimpleNamespace(headers={}),
            relation_db=object(),
        )
    )
    assert result["documents"] == []


def test_message_context_refs_resolve_through_context_service(monkeypatch):
    resolved_refs = []
    started = {}

    class FakeResolver:
        def __init__(self, db):
            self.db = db

        async def resolve(self, user, refs):
            resolved_refs.extend(refs)
            return {"refs": [{"type": "kb_database", "label": "basic"}], "text": "引用内容"}

    async def fake_quota(db, user):
        return None

    async def fake_start_turn(user, session_id, text, attachments, *, mode="queue", **kwargs):
        started.update(
            session_id=session_id, text=text, mode=mode, **kwargs
        )
        return {"run_id": "run-1", "session_id": session_id}

    class FakeService:
        relation_db = object()

        async def get_session(self, user, session_id):
            return SimpleNamespace(id=session_id)

    monkeypatch.setattr(build_context_service, "ContextResolver", FakeResolver)
    monkeypatch.setattr(build_controller, "enforce_user_quota", fake_quota)
    body = build_controller.PromptIn(
        text="看看 basic",
        context_refs=[{"type": "kb_database", "database_id": 1}],
    )
    result = asyncio.run(
        build_controller.build_session_message(
            session_id="s1",
            body=body,
            user=SimpleNamespace(id=7),
            service=FakeService(),
            supervisor=SimpleNamespace(start_turn=fake_start_turn),
        )
    )
    assert result["run_id"] == "run-1"
    assert len(resolved_refs) == 1
    assert started["context_refs"] == [{"type": "kb_database", "label": "basic"}]
    assert started["context_text"] == "引用内容"
