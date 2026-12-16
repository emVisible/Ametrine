"""构建模式安全加固的回归测试。

这些用例刻意不依赖数据库与真实 dsh runtime：它们锁定「权限闸门、参数校验、
沙箱策略生成、审批详情解析」这些纯逻辑，真实进程边界由
`scripts/probe_build_sandbox.py` 与 `scripts/selfcheck_dsh.py` 覆盖。
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from src.build.controller import SessionCreateIn, build_session_create
from src.build.service import BuildService


def _user(role_id: int = 1, user_id: int = 7):
    return SimpleNamespace(id=user_id, role_id=role_id, tenant_id=1)


def test_non_admin_cannot_create_creator_session():
    async def run():
        await BuildService(None).create_session(_user(), kind="creator")

    with pytest.raises(HTTPException) as exc:
        asyncio.run(run())
    assert exc.value.status_code == 403


def test_create_session_route_rejects_creator_for_non_admin():
    called = False

    class _Service:
        async def create_session(self, *_args, **_kwargs):
            nonlocal called
            called = True
            raise AssertionError("非管理员请求不应到达 service")

    async def run():
        await build_session_create(
            SessionCreateIn(kind="creator"),
            user=_user(),
            service=_Service(),
        )

    with pytest.raises(HTTPException) as exc:
        asyncio.run(run())
    assert exc.value.status_code == 403
    assert called is False
