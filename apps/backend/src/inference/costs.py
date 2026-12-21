"""推理成本核算与月度预算护栏。

口径（与 docs/research/2026-12-21-hertz-to-ametrine/REPORT.md §4.1 一致）：
* token 事实只来自 inference_usage；价格表 inference_price 是唯一价格源，
  查询时按「当前单价」估算（不抄价格进用量），所以改价会重算历史报表。
* 单价按每百万 token，同一币种（inference_setting.currency）；不做汇率换算。
* `input_tokens` 是总输入（Ametrine 当前 OpenAI 兼容口径，包含缓存命中）；
  配置了 cache_read_price 时，把 min(cache_read_tokens, input_tokens) 从输入价
  里拆出按缓存价计；未配置缓存价则全部按 input_price。
* 未配价 → cost=None（不是 0）；有价但缺 input/output token → 该次不计入
  成本，显式记 missing_usage/partial；预算状态也把这类缺失呈现为 partial。
* 月度预算只统计远端 Provider（provider_kind != "xinference"）的已定价成本；
  本地模型的主要成本是时间，不计入金额预算。预算在本地自然月内累计。
* 预算档用于 UI 提醒与 PA 自动派发的保护：>=80% warning，>=95% critical，
  >=100% exceeded；不拦截用户手动对话与手动派发。
"""

from __future__ import annotations

import math
import re
from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import HTTPException
from sqlalchemy import case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.middleware.logger import config_logger
from src.models import (
    InferencePrice,
    InferenceProvider,
    InferenceSetting,
    InferenceUsage,
    PluginAudit,
    User,
)

PRICE_PER_TOKENS = 1_000_000
DEFAULT_CURRENCY = "USD"
LOCAL_PROVIDER_KIND = "xinference"
BUDGET_WARNING_RATIO = 0.8
BUDGET_CRITICAL_RATIO = 0.95
BUDGET_EXCEEDED_RATIO = 1.0
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")


def line_cost(
    price: Optional[dict[str, Any]],
    input_tokens: Optional[int],
    output_tokens: Optional[int],
    cache_read_tokens: Optional[int],
) -> Optional[float]:
    """按每百万 token 估算一次/一组调用的成本；缺价或缺 token 返回 None。"""
    if not price or input_tokens is None or output_tokens is None:
        return None
    input_price = float(price.get("input_price") or 0.0)
    output_price = float(price.get("output_price") or 0.0)
    cache_price = price.get("cache_read_price")
    inp = max(int(input_tokens), 0)
    out = max(int(output_tokens), 0)
    cache = max(int(cache_read_tokens or 0), 0)
    if cache_price is not None:
        cache_used = min(cache, inp)
        input_cost = (inp - cache_used) * input_price + cache_used * float(cache_price)
    else:
        input_cost = inp * input_price
    total = (input_cost + out * output_price) / PRICE_PER_TOKENS
    return round(total, 6)


def budget_level(ratio: Optional[float]) -> str:
    if ratio is None:
        return "disabled"
    if ratio >= BUDGET_EXCEEDED_RATIO:
        return "exceeded"
    if ratio >= BUDGET_CRITICAL_RATIO:
        return "critical"
    if ratio >= BUDGET_WARNING_RATIO:
        return "warning"
    return "ok"


def month_window(now: Optional[datetime] = None) -> tuple[datetime, datetime]:
    """当前本地自然月的 [start, end)，返回 UTC aware datetime。"""
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    local = current.astimezone()
    start_local = local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if start_local.month == 12:
        next_local = start_local.replace(year=start_local.year + 1, month=1)
    else:
        next_local = start_local.replace(month=start_local.month + 1)
    return start_local.astimezone(timezone.utc), next_local.astimezone(timezone.utc)


def _iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() if value else None


def _clean_price(name: str, value: Any, *, allow_none: bool = False) -> Optional[float]:
    if value is None:
        if allow_none:
            return None
        raise HTTPException(status_code=422, detail=f"{name} 不能为空")
    if isinstance(value, bool):
        raise HTTPException(status_code=422, detail=f"{name} 必须是非负数字")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail=f"{name} 必须是非负数字") from None
    if not math.isfinite(number) or number < 0:
        raise HTTPException(status_code=422, detail=f"{name} 必须是非负有限数字")
    return round(number, 6)


def serialize_price(row: InferencePrice, provider_name: str = "") -> dict[str, Any]:
    return {
        "id": row.id,
        "provider_id": row.provider_id,
        "provider_name": provider_name,
        "model": row.model,
        "input_price": float(row.input_price),
        "output_price": float(row.output_price),
        "cache_read_price": (
            float(row.cache_read_price) if row.cache_read_price is not None else None
        ),
        "updated_at": _iso(row.updated_at),
    }


class InferenceCostService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def _setting(self) -> Optional[InferenceSetting]:
        return await self.db.get(InferenceSetting, 1)

    async def _ensure_setting(self) -> InferenceSetting:
        row = await self._setting()
        if row is None:
            row = InferenceSetting(
                id=1, mode="local", currency=DEFAULT_CURRENCY, monthly_budget=None
            )
            self.db.add(row)
            await self.db.flush()
        return row

    @staticmethod
    def _settings_values(row: Optional[InferenceSetting]) -> tuple[str, Optional[float]]:
        currency = str(getattr(row, "currency", None) or DEFAULT_CURRENCY).upper()
        raw_budget = getattr(row, "monthly_budget", None)
        budget = float(raw_budget) if raw_budget is not None and raw_budget > 0 else None
        return currency, budget

    async def _price_map(self) -> dict[tuple[int, str], dict[str, Any]]:
        rows = (await self.db.execute(select(InferencePrice))).scalars().all()
        return {
            (int(row.provider_id), str(row.model)): {
                "input_price": float(row.input_price),
                "output_price": float(row.output_price),
                "cache_read_price": (
                    float(row.cache_read_price)
                    if row.cache_read_price is not None
                    else None
                ),
            }
            for row in rows
        }

    async def _list_prices(self) -> list[dict[str, Any]]:
        rows = (
            await self.db.execute(
                select(InferencePrice, InferenceProvider.name)
                .join(InferenceProvider, InferenceProvider.id == InferencePrice.provider_id)
                .order_by(InferencePrice.provider_id, InferencePrice.model, InferencePrice.id)
            )
        ).all()
        return [serialize_price(row, name or "") for row, name in rows]

    async def _audit(
        self,
        user: User,
        *,
        action: str,
        target: str,
        detail: dict[str, Any],
    ) -> None:
        self.db.add(
            PluginAudit(
                tenant_id=getattr(user, "tenant_id", None),
                user_id=user.id,
                profile="inference-cost",
                action=action,
                target=target[:255],
                status="ok",
                detail=detail,
            )
        )

    async def config(self) -> dict[str, Any]:
        row = await self._setting()
        currency, budget = self._settings_values(row)
        return {
            "currency": currency,
            "monthly_budget": budget,
            "budget": await self.budget_state(),
            "prices": await self._list_prices(),
        }

    async def update_settings(
        self, user: User, *, currency: str, monthly_budget: Optional[float]
    ) -> dict[str, Any]:
        code = str(currency or "").strip().upper()
        if not _CURRENCY_RE.fullmatch(code):
            raise HTTPException(status_code=422, detail="币种必须是 3 位字母代码（如 USD、CNY）")
        if monthly_budget is None:
            budget = None
        else:
            budget = _clean_price("月度预算", monthly_budget)
            if budget <= 0:
                raise HTTPException(status_code=422, detail="月度预算必须大于 0；留空表示不设预算")
        row = await self._ensure_setting()
        row.currency = code
        row.monthly_budget = budget
        row.updated_by = user.id
        await self._audit(
            user,
            action="cost_settings",
            target="settings",
            detail={"currency": code, "monthly_budget": budget},
        )
        await self.db.commit()
        config_logger.info(
            "inference cost settings updated currency=%s monthly_budget=%s by=%s",
            code,
            budget,
            user.id,
        )
        return await self.config()

    async def upsert_price(
        self,
        user: User,
        *,
        provider_id: int,
        model: str,
        input_price: float,
        output_price: float,
        cache_read_price: Optional[float] = None,
    ) -> dict[str, Any]:
        provider = await self.db.get(InferenceProvider, int(provider_id))
        if provider is None:
            raise HTTPException(status_code=404, detail="Provider 不存在")
        if provider.kind == LOCAL_PROVIDER_KIND:
            raise HTTPException(
                status_code=422,
                detail="本地 Xinference 不配置金额单价，只统计远端 Provider",
            )
        name = str(model or "").strip()
        if not name:
            raise HTTPException(status_code=422, detail="模型名不能为空")
        if len(name) > 160:
            raise HTTPException(status_code=422, detail="模型名最长 160 字符")
        inp = _clean_price("输入单价", input_price)
        out = _clean_price("输出单价", output_price)
        cache = _clean_price("缓存命中单价", cache_read_price, allow_none=True)
        row = (
            await self.db.execute(
                select(InferencePrice).where(
                    InferencePrice.provider_id == provider.id,
                    InferencePrice.model == name,
                )
            )
        ).scalar_one_or_none()
        if row is None:
            row = InferencePrice(provider_id=provider.id, model=name)
            self.db.add(row)
        row.input_price = inp
        row.output_price = out
        row.cache_read_price = cache
        await self.db.flush()
        await self._audit(
            user,
            action="price_set",
            target=f"{provider.name}:{name}",
            detail={
                "provider_id": provider.id,
                "provider_name": provider.name,
                "model": name,
                "input_price": inp,
                "output_price": out,
                "cache_read_price": cache,
            },
        )
        await self.db.commit()
        await self.db.refresh(row)
        config_logger.info(
            "inference price set provider_id=%s provider=%s model=%s in=%s out=%s cache=%s by=%s",
            provider.id,
            provider.name,
            name,
            inp,
            out,
            cache,
            user.id,
        )
        return serialize_price(row, provider.name or "")

    async def delete_price(self, user: User, price_id: int) -> dict[str, Any]:
        row = await self.db.get(InferencePrice, int(price_id))
        if row is None:
            raise HTTPException(status_code=404, detail="单价不存在")
        provider = await self.db.get(InferenceProvider, row.provider_id)
        target = f"{(provider.name if provider else row.provider_id)}:{row.model}"
        detail = {
            "provider_id": row.provider_id,
            "model": row.model,
            "input_price": float(row.input_price),
            "output_price": float(row.output_price),
        }
        await self.db.delete(row)
        await self._audit(user, action="price_delete", target=target, detail=detail)
        await self.db.commit()
        config_logger.info(
            "inference price deleted price_id=%s provider_id=%s model=%s by=%s",
            price_id,
            detail["provider_id"],
            detail["model"],
            user.id,
        )
        return {"ok": True}

    async def _month_remote_totals(
        self, start: datetime, end: datetime, price_map: dict[tuple[int, str], dict[str, Any]]
    ) -> tuple[float, int, int]:
        missing_case = or_(
            InferenceUsage.input_tokens.is_(None),
            InferenceUsage.output_tokens.is_(None),
        )
        rows = (
            await self.db.execute(
                select(
                    InferenceUsage.provider_id,
                    InferenceUsage.model,
                    func.count().label("requests"),
                    func.sum(
                        case((missing_case, 1), else_=0)
                    ).label("missing_requests"),
                    func.sum(InferenceUsage.input_tokens).label("input_tokens"),
                    func.sum(InferenceUsage.output_tokens).label("output_tokens"),
                    func.sum(InferenceUsage.cache_read_tokens).label("cache_read_tokens"),
                )
                .where(
                    InferenceUsage.created_at >= start,
                    InferenceUsage.created_at < end,
                    InferenceUsage.provider_kind != LOCAL_PROVIDER_KIND,
                )
                .group_by(InferenceUsage.provider_id, InferenceUsage.model)
            )
        ).all()
        used = 0.0
        unpriced = 0
        missing_usage = 0
        for row in rows:
            requests = int(row.requests or 0)
            missing = int(row.missing_requests or 0)
            price = (
                price_map.get((int(row.provider_id), str(row.model)))
                if row.provider_id is not None
                else None
            )
            if price is None:
                unpriced += requests
                continue
            missing_usage += missing
            if missing == requests and requests > 0:
                continue
            cost = line_cost(
                price,
                row.input_tokens,
                row.output_tokens,
                row.cache_read_tokens,
            )
            if cost is not None:
                used += cost
        return round(used, 6), unpriced, missing_usage

    async def budget_state(self, *, now: Optional[datetime] = None) -> dict[str, Any]:
        row = await self._setting()
        currency, budget = self._settings_values(row)
        enabled = budget is not None and budget > 0
        start, end = month_window(now)
        used, unpriced, missing = await self._month_remote_totals(
            start, end, await self._price_map()
        )
        ratio = round(used / budget, 6) if enabled and budget else None
        return {
            "enabled": enabled,
            "currency": currency,
            "monthly_budget": budget,
            "used": used,
            "ratio": ratio,
            "level": budget_level(ratio),
            "partial": bool(unpriced or missing),
            "unpriced_requests": unpriced,
            "missing_usage_requests": missing,
            "month_start": start.astimezone().strftime("%Y-%m-%d"),
        }

    async def enrich_usage_summary(self, summary: dict[str, Any]) -> dict[str, Any]:
        row = await self._setting()
        currency, _budget = self._settings_values(row)
        price_map = await self._price_map()
        items: list[dict[str, Any]] = []
        total_cost = 0.0
        priced_requests = 0
        unpriced_requests = 0
        missing_usage_requests = 0
        total_requests = 0
        for raw in summary.get("items") or []:
            item = dict(raw)
            requests = int(item.get("requests") or 0)
            missing = int(item.get("missing_requests") or 0)
            total_requests += requests
            provider_id = item.get("provider_id")
            price = (
                price_map.get((int(provider_id), str(item.get("model") or "")))
                if provider_id is not None
                else None
            )
            if price is None:
                cost = None
                status = "unpriced"
                unpriced_requests += requests
            else:
                status = "missing_usage" if missing > 0 else "priced"
                priced_requests += max(requests - missing, 0)
                missing_usage_requests += missing
                if missing == requests and requests > 0:
                    cost = None
                else:
                    cost = line_cost(
                        price,
                        item.get("input_tokens"),
                        item.get("output_tokens"),
                        item.get("cache_read_tokens"),
                    )
                    if cost is not None:
                        total_cost += cost
            item["cost"] = cost
            item["cost_status"] = status
            items.append(item)
        return {
            **summary,
            "currency": currency,
            "items": items,
            "totals": {
                "requests": total_requests,
                "cost": round(total_cost, 6),
                "priced_requests": priced_requests,
                "unpriced_requests": unpriced_requests,
                "missing_usage_requests": missing_usage_requests,
            },
        }
