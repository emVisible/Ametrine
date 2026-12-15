from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from src.client import get_relation_db
from src.middleware.tags import ControllerTag
from src.user.auth.service import get_admin_user, get_current_user
from src.models import User

from .service import ActivityService

route_activity = APIRouter(prefix="/activity", tags=[ControllerTag.activity])


def get_activity_service(
    relation_db: AsyncSession = Depends(get_relation_db),
) -> ActivityService:
    return ActivityService(relation_db)


@route_activity.get("", summary="[Activity] 我的最近动态")
async def activity_list(
    limit: int = Query(50, ge=1, le=200),
    before_id: Optional[int] = Query(None),
    kind: Optional[str] = Query(None, max_length=32),
    user: User = Depends(get_current_user),
    service: ActivityService = Depends(get_activity_service),
):
    return await service.list(user, limit=limit, before_id=before_id, kind=kind)


@route_activity.get("/today", summary="[Activity] 今日动态")
async def activity_today(
    day: Optional[date] = Query(None),
    user: User = Depends(get_current_user),
    service: ActivityService = Depends(get_activity_service),
):
    return await service.today(user, day)


@route_activity.get("/summary", summary="[Activity] 我的活动汇总")
async def activity_summary(
    days: int = Query(7, ge=1, le=90),
    user: User = Depends(get_current_user),
    service: ActivityService = Depends(get_activity_service),
):
    return await service.summary(user, days=days)


@route_activity.get("/all", summary="[Activity] 全站动态（管理员）")
async def activity_all(
    limit: int = Query(100, ge=1, le=300),
    before_id: Optional[int] = Query(None),
    user: User = Depends(get_admin_user),
    service: ActivityService = Depends(get_activity_service),
):
    return await service.list(user, limit=limit, before_id=before_id, include_all_users=True)
