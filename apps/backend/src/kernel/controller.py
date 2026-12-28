"""dsh 内核管理 API（仅管理员）：版本状态、检查更新、手动更新/回滚与自动更新开关。"""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from src.kernel.service import KernelError, KernelService, get_kernel
from src.middleware.tags import ControllerTag
from src.models import User
from src.user.auth.service import get_admin_user

route_kernel = APIRouter(prefix="/kernel/dsh", tags=[ControllerTag.kernel])


class UpdateIn(BaseModel):
    version: Optional[str] = Field(None, max_length=64)
    confirm: bool = False


class RollbackIn(BaseModel):
    version: Optional[str] = Field(None, max_length=64)
    confirm: bool = False


class KernelSettingsIn(BaseModel):
    auto_update: bool


def _require_confirm(confirm: bool, action: str) -> None:
    if confirm is not True:
        raise HTTPException(status_code=422, detail=f"{action} 需要 confirm=true 二次确认")


@route_kernel.get("", summary="[Kernel] dsh 内核版本与更新状态")
async def kernel_status(
    _user: User = Depends(get_admin_user),
    kernel: KernelService = Depends(get_kernel),
) -> dict[str, Any]:
    return await kernel.status()


@route_kernel.post("/check", summary="[Kernel] 检查 dsh 内核最新版本")
async def kernel_check(
    _user: User = Depends(get_admin_user),
    kernel: KernelService = Depends(get_kernel),
) -> dict[str, Any]:
    try:
        await kernel.check_latest(force=True)
    except KernelError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return await kernel.status()


@route_kernel.post("/update", summary="[Kernel] 安装并切换到指定/最新 dsh 版本")
async def kernel_update(
    body: UpdateIn,
    _user: User = Depends(get_admin_user),
    kernel: KernelService = Depends(get_kernel),
) -> dict[str, Any]:
    _require_confirm(body.confirm, "更新 dsh 内核")
    try:
        return await kernel.start_update(body.version)
    except KernelError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@route_kernel.post("/rollback", summary="[Kernel] 回滚到上一/指定已安装 dsh 版本")
async def kernel_rollback(
    body: RollbackIn,
    _user: User = Depends(get_admin_user),
    kernel: KernelService = Depends(get_kernel),
) -> dict[str, Any]:
    _require_confirm(body.confirm, "回滚 dsh 内核")
    try:
        return await kernel.rollback(body.version)
    except KernelError as exc:
        status_code = 409 if "进行中" in str(exc) else 422
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc


@route_kernel.put("/settings", summary="[Kernel] 自动更新 dsh 内核开关")
async def kernel_settings(
    body: KernelSettingsIn,
    _user: User = Depends(get_admin_user),
    kernel: KernelService = Depends(get_kernel),
) -> dict[str, Any]:
    return await kernel.set_auto_update(body.auto_update)
