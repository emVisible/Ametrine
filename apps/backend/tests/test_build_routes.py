"""Build 路由表的低成本回归：装饰器被误删时，前端会收到 405 而不是数据。"""

from main import app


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
