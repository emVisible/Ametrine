"""PAOS 评测基线 API（只读）。"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from src.client import get_relation_db
from src.middleware.tags import ControllerTag
from src.models import User
from src.user.auth.service import get_current_user

from .eval import build_baseline

route_paos = APIRouter(prefix="/paos", tags=[ControllerTag.user])


@route_paos.get("/eval/baseline", summary="[PAOS] 评测基线（只读 scorecard）")
async def paos_eval_baseline(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    return await build_baseline(db, current_user)
