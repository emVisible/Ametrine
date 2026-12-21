"""推理成本核算与月度预算护栏：纯函数、服务、API 与 PA auto 护栏测试。"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from main import app
from src.build import service as build_service_module
from src.client import get_relation_db
from src.config import postgre_addr
from src.inference import costs, usage
from src.inference.costs import InferenceCostService, budget_level, line_cost
from src.models import (
    Base,
    BuildWorkspace,
    InferencePrice,
    InferenceProvider,
    InferenceSetting,
    InferenceUsage,
    PaPolicy,
    PaTask,
    PaTrigger,
    PluginAudit,
    Role,
    User,
)
from src.pa.dto import PolicyIn, SourceIn
from src.pa.proactive import PaSourceService
from src.user.auth.service import get_admin_user


def _with_db(monkeypatch, callback):
    async def _noop_record(**kwargs):
        return None

    monkeypatch.setattr(build_service_module.activity, "record", _noop_record)
    schema = f"test_inf_cost_{uuid.uuid4().hex[:8]}"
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


async def _seed_users(db):
    db.add_all([Role(id=1, name="user"), Role(id=3, name="admin")])
    await db.flush()
    admin = User(
        name=f"admin-{uuid.uuid4().hex[:6]}",
        password="x",
        role_id=3,
        is_active=True,
        token_version=0,
    )
    user = User(
        name=f"user-{uuid.uuid4().hex[:6]}",
        password="x",
        role_id=1,
        is_active=True,
        token_version=0,
    )
    db.add_all([admin, user])
    await db.commit()
    await db.refresh(admin)
    await db.refresh(user)
    return admin, user


def _usage(
    *,
    user_id: int,
    provider: InferenceProvider,
    model: str,
    input_tokens: int | None,
    output_tokens: int | None,
    cache_read_tokens: int | None = 0,
    role: str = "llm",
    origin: str = "chat",
    created_at: datetime | None = None,
) -> InferenceUsage:
    return InferenceUsage(
        request_id=uuid.uuid4().hex,
        user_id=user_id,
        origin=origin,
        role=role,
        provider_id=provider.id,
        provider_kind=provider.kind,
        model=model,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_read_tokens=cache_read_tokens,
        usage_source="reported" if input_tokens is not None else "missing",
        status="ok",
        **({"created_at": created_at} if created_at else {}),
    )


# ── 纯函数 ────────────────────────────────────────────────────────────


def test_line_cost_prices_input_output_and_cache_split():
    price = {"input_price": 2.0, "output_price": 10.0, "cache_read_price": 0.5}
    # 1M input 中 200k 是缓存命中；500k output：0.8M*2 + 0.2M*0.5 + 0.5M*10 = 6.7
    assert line_cost(price, 1_000_000, 500_000, 200_000) == 6.7
    # 未配置缓存价：全部输入按 input_price
    assert line_cost(
        {"input_price": 2.0, "output_price": 10.0, "cache_read_price": None},
        1_000_000,
        500_000,
        200_000,
    ) == 7.0
    # 缓存数异常大于输入：不超过输入总量
    assert line_cost(price, 100, 0, 999) == 0.00005
    # 无价 / 缺任一 token → None（不得当 0）
    assert line_cost(None, 100, 100, 0) is None
    assert line_cost(price, None, 100, 0) is None
    assert line_cost(price, 100, None, 0) is None
    # 明确为 0 的用量是合法的 0 元
    assert line_cost(price, 0, 0, 0) == 0.0


def test_budget_level_threshold_boundaries():
    assert budget_level(None) == "disabled"
    assert budget_level(0.0) == "ok"
    assert budget_level(0.799999) == "ok"
    assert budget_level(0.8) == "warning"
    assert budget_level(0.949999) == "warning"
    assert budget_level(0.95) == "critical"
    assert budget_level(0.999999) == "critical"
    assert budget_level(1.0) == "exceeded"
    assert budget_level(1.7) == "exceeded"


def test_month_window_uses_local_month_boundaries():
    now = datetime(2026, 12, 21, 8, 30, tzinfo=timezone.utc)
    start, end = costs.month_window(now)
    local = now.astimezone()
    expected_start = local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if expected_start.month == 12:
        expected_next = expected_start.replace(year=expected_start.year + 1, month=1)
    else:
        expected_next = expected_start.replace(month=expected_start.month + 1)
    assert start == expected_start.astimezone(timezone.utc)
    assert end == expected_next.astimezone(timezone.utc)
    assert start < now < end


# ── 服务：价格/设置/审计/预算状态与用量汇总 ────────────────────────────


def test_cost_service_settings_price_crud_audit_and_budget_states(monkeypatch):
    async def run(factory):
        async with factory() as db:
            admin, _user = await _seed_users(db)
            remote = InferenceProvider(
                name="Remote One", kind="openai_compatible", base_url="https://api.example/v1"
            )
            local = InferenceProvider(
                name="本地 Xinference", kind="xinference", base_url=""
            )
            db.add_all([remote, local])
            await db.commit()
            await db.refresh(remote)
            await db.refresh(local)

            svc = InferenceCostService(db)
            initial = await svc.config()
            assert initial["currency"] == "USD"
            assert initial["monthly_budget"] is None
            assert initial["prices"] == []
            assert initial["budget"]["enabled"] is False
            assert initial["budget"]["level"] == "disabled"

            # 保存设置（币种大写归一，预算数值化）并写审计
            saved = await svc.update_settings(
                admin, currency="cny", monthly_budget=100.0
            )
            assert saved["currency"] == "CNY"
            assert saved["monthly_budget"] == 100.0
            assert saved["budget"]["enabled"] is True
            assert saved["budget"]["level"] == "ok"
            rows = (
                await db.execute(
                    select(PluginAudit).where(PluginAudit.profile == "inference-cost")
                )
            ).scalars().all()
            assert [r.action for r in rows] == ["cost_settings"]
            assert rows[0].user_id == admin.id

            # 价格新增、同键更新不重复、不同模型新增
            p1 = await svc.upsert_price(
                admin,
                provider_id=remote.id,
                model="m-large",
                input_price=2.0,
                output_price=10.0,
                cache_read_price=0.5,
            )
            assert p1["provider_name"] == "Remote One"
            assert p1["model"] == "m-large"
            assert p1["input_price"] == 2.0 and p1["output_price"] == 10.0
            p1_updated = await svc.upsert_price(
                admin,
                provider_id=remote.id,
                model="m-large",
                input_price=2.0,
                output_price=8.0,
                cache_read_price=0.5,
            )
            assert p1_updated["id"] == p1["id"]
            assert p1_updated["output_price"] == 8.0
            p2 = await svc.upsert_price(
                admin,
                provider_id=remote.id,
                model="m-unpriced",
                input_price=1.0,
                output_price=1.0,
                cache_read_price=None,
            )
            assert p2["id"] != p1["id"]
            prices = (
                await db.execute(select(InferencePrice))
            ).scalars().all()
            assert len(prices) == 2

            # 删除价格 + 再次删除 404 + 审计
            assert await svc.delete_price(admin, p2["id"]) == {"ok": True}
            with pytest.raises(HTTPException) as gone:
                await svc.delete_price(admin, p2["id"])
            assert gone.value.status_code == 404
            actions = [
                r.action
                for r in (
                    await db.execute(
                        select(PluginAudit)
                        .where(PluginAudit.profile == "inference-cost")
                        .order_by(PluginAudit.id)
                    )
                ).scalars().all()
            ]
            assert actions == [
                "cost_settings",
                "price_set",
                "price_set",
                "price_set",
                "price_delete",
            ]

            # 不存在的 provider / 空模型拒绝
            with pytest.raises(HTTPException) as no_provider:
                await svc.upsert_price(
                    admin,
                    provider_id=99999,
                    model="x",
                    input_price=1.0,
                    output_price=1.0,
                    cache_read_price=None,
                )
            assert no_provider.value.status_code == 404
            with pytest.raises(HTTPException) as local_price:
                await svc.upsert_price(
                    admin,
                    provider_id=local.id,
                    model="local-model",
                    input_price=1.0,
                    output_price=1.0,
                    cache_read_price=None,
                )
            assert local_price.value.status_code == 422
            with pytest.raises(HTTPException) as blank_model:
                await svc.upsert_price(
                    admin,
                    provider_id=remote.id,
                    model="   ",
                    input_price=1.0,
                    output_price=1.0,
                    cache_read_price=None,
                )
            assert blank_model.value.status_code == 422

            # 用量：priced（带缓存）+ unpriced + missing_usage + local（不计入金额预算）
            now = datetime.now(timezone.utc)
            # p1_updated now output 8.0：0.8M*2 + 0.2M*0.5 + 0.5M*8 = 5.7
            rows_to_add = [
                _usage(
                    user_id=admin.id,
                    provider=remote,
                    model="m-large",
                    input_tokens=1_000_000,
                    output_tokens=500_000,
                    cache_read_tokens=200_000,
                ),
                _usage(
                    user_id=admin.id,
                    provider=remote,
                    model="m-large",
                    input_tokens=None,
                    output_tokens=None,
                    cache_read_tokens=None,
                ),
                _usage(
                    user_id=admin.id,
                    provider=remote,
                    model="m-other",
                    input_tokens=1_000_000,
                    output_tokens=1_000_000,
                ),
                _usage(
                    user_id=admin.id,
                    provider=local,
                    model="local-model",
                    input_tokens=1_000_000,
                    output_tokens=1_000_000,
                ),
                _usage(
                    user_id=admin.id,
                    provider=remote,
                    model="m-large",
                    input_tokens=1_000_000,
                    output_tokens=0,
                    cache_read_tokens=0,
                ),
            ]
            for r in rows_to_add:
                r.created_at = now
            db.add_all(rows_to_add)
            await db.commit()

            # 汇总附加成本：m-large 两次已知 5.7+2=7.7；m-other unpriced；local 也在汇总中但 budget 排除
            summary = await usage.summary(db, days=7)
            enriched = await svc.enrich_usage_summary(summary)
            assert enriched["currency"] == "CNY"
            by_key = {(i["provider_id"], i["model"]): i for i in enriched["items"]}
            large = by_key[(remote.id, "m-large")]
            assert large["cost"] == 7.7
            assert large["cost_status"] == "missing_usage"
            assert large["missing_requests"] == 1
            other = by_key[(remote.id, "m-other")]
            assert other["cost"] is None and other["cost_status"] == "unpriced"
            local_item = by_key[(local.id, "local-model")]
            assert local_item["cost"] is None and local_item["cost_status"] == "unpriced"
            totals = enriched["totals"]
            assert totals["cost"] == 7.7
            assert totals["unpriced_requests"] == 2
            assert totals["missing_usage_requests"] == 1
            assert totals["priced_requests"] == 2

            # 预算状态：只算远端；used=7.7；partial（unpriced + missing）；预算 100 -> ok
            state = await svc.budget_state(now=now)
            assert state["enabled"] is True
            assert state["currency"] == "CNY"
            assert state["monthly_budget"] == 100.0
            assert state["used"] == 7.7
            assert state["ratio"] == 0.077
            assert state["level"] == "ok"
            assert state["partial"] is True
            assert state["unpriced_requests"] == 1
            assert state["missing_usage_requests"] == 1
            assert state["month_start"]

            # 80% warning / 95% critical / 100% exceeded 边界（金额 7.7）
            for budget, expected in ((9.0, "warning"), (8.0, "critical"), (7.0, "exceeded")):
                await svc.update_settings(admin, currency="CNY", monthly_budget=budget)
                st = await svc.budget_state(now=now)
                assert st["level"] == expected, (budget, st)

            # 撤销预算 = 禁用品但本月已用与 partial 仍保留
            off = await svc.update_settings(admin, currency="CNY", monthly_budget=None)
            assert off["budget"]["enabled"] is False
            assert off["budget"]["level"] == "disabled"
            assert off["budget"]["used"] == 7.7
            assert off["budget"]["ratio"] is None

    _with_db(monkeypatch, run)


def test_usage_summary_and_cost_routes(monkeypatch):
    async def run(factory):
        async with factory() as db:
            admin, _user = await _seed_users(db)
            remote = InferenceProvider(
                name="Remote API", kind="openai_compatible", base_url="https://api.example/v1"
            )
            db.add(remote)
            await db.commit()
            await db.refresh(remote)

            async def override_db():
                yield db

            app.dependency_overrides[get_relation_db] = override_db
            app.dependency_overrides[get_admin_user] = lambda: admin
            try:
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://test"
                ) as client:
                    r = await client.get("/api/inference/costs")
                    assert r.status_code == 200
                    cfg = r.json()["data"]
                    assert cfg["currency"] == "USD" and cfg["prices"] == []

                    r = await client.put(
                        "/api/inference/costs/settings",
                        json={"currency": "usd", "monthly_budget": 25.0},
                    )
                    assert r.status_code == 200
                    assert r.json()["data"]["currency"] == "USD"
                    assert r.json()["data"]["monthly_budget"] == 25.0

                    r = await client.put(
                        "/api/inference/costs/settings",
                        json={"currency": "USD", "monthly_budget": 0},
                    )
                    assert r.status_code == 422

                    r = await client.put(
                        "/api/inference/costs/prices",
                        json={
                            "provider_id": remote.id,
                            "model": "m1",
                            "input_price": 1.5,
                            "output_price": 3.0,
                            "cache_read_price": None,
                        },
                    )
                    assert r.status_code == 200
                    price = r.json()["data"]
                    assert price["model"] == "m1" and price["provider_name"] == "Remote API"

                    r = await client.put(
                        "/api/inference/costs/prices",
                        json={
                            "provider_id": remote.id,
                            "model": "   ",
                            "input_price": 1.0,
                            "output_price": 1.0,
                        },
                    )
                    assert r.status_code == 422

                    r = await client.put(
                        "/api/inference/costs/prices",
                        json={
                            "provider_id": remote.id,
                            "model": "bad",
                            "input_price": -1,
                            "output_price": 1.0,
                        },
                    )
                    assert r.status_code == 422

                    r = await client.put(
                        "/api/inference/costs/prices",
                        json={
                            "provider_id": 99999,
                            "model": "nope",
                            "input_price": 1.0,
                            "output_price": 1.0,
                        },
                    )
                    assert r.status_code == 404

                    # 用量汇总：m1 计价（1M input + 1M output = 4.5 USD）
                    db.add(
                        _usage(
                            user_id=admin.id,
                            provider=remote,
                            model="m1",
                            input_tokens=1_000_000,
                            output_tokens=1_000_000,
                        )
                    )
                    await db.commit()
                    r = await client.get("/api/inference/usage/summary?days=7")
                    assert r.status_code == 200
                    data = r.json()["data"]
                    assert data["currency"] == "USD"
                    item = data["items"][0]
                    assert item["cost"] == 4.5 and item["cost_status"] == "priced"
                    assert data["totals"]["cost"] == 4.5
                    assert data["totals"]["priced_requests"] == 1

                    r = await client.delete(f"/api/inference/costs/prices/{price['id']}")
                    assert r.status_code == 200
                    r = await client.delete(f"/api/inference/costs/prices/{price['id']}")
                    assert r.status_code == 404

                    # 删价后同一用量变 unpriced，不冒充 0；删 Provider 级联清剩余价格
                    await client.put(
                        "/api/inference/costs/prices",
                        json={
                            "provider_id": remote.id,
                            "model": "keep",
                            "input_price": 1.0,
                            "output_price": 1.0,
                        },
                    )
                    r = await client.delete(f"/api/inference/providers/{remote.id}")
                    assert r.status_code == 200
                    left = (
                        await db.execute(select(InferencePrice))
                    ).scalars().all()
                    assert left == []
            finally:
                app.dependency_overrides.pop(get_relation_db, None)
                app.dependency_overrides.pop(get_admin_user, None)

    _with_db(monkeypatch, run)


# ── PA auto 派发预算护栏 ─────────────────────────────────────────────


class _FakeSupervisor:
    def __init__(self):
        self.started = []

    async def start_turn(self, user, session_id, prompt, attachments=None, *, mode="queue", **kwargs):
        self.started.append((session_id, prompt))
        return {"run_id": str(uuid.uuid4()), "session_id": session_id}

    async def cancel_session(self, user, session_id):
        return {"ok": True, "cancelled": True}


def test_pa_auto_dispatch_budget_guard_blocks_critical_but_allows_manual(monkeypatch, tmp_path):
    monkeypatch.setenv("AMETRINE_PA_WORKER_SLOTS", "10")

    async def run(factory):
        async with factory() as db:
            admin, user = await _seed_users(db)
            ws = BuildWorkspace(
                user_id=user.id,
                name="Guard Repo",
                path=str(tmp_path / "repo"),
                root_path=str(tmp_path / "repo"),
                slug=f"guard-{uuid.uuid4().hex[:6]}",
                capabilities={},
                meta={"managed": True},
            )
            (tmp_path / "repo").mkdir(parents=True, exist_ok=True)
            provider = InferenceProvider(
                name="Remote API", kind="openai_compatible", base_url="https://api.example/v1"
            )
            db.add_all([ws, provider])
            db.add(InferenceSetting(id=1, mode="remote", currency="USD"))
            await db.commit()
            await db.refresh(ws)
            await db.refresh(provider)

            svc = PaSourceService(db)
            sup = _FakeSupervisor()
            rule = {
                "id": "auth-rule",
                "name": "认证修复",
                "enabled": True,
                "keywords": ["auth"],
                "project_id": str(ws.id),
                "task_title": "修复认证问题",
                "goal_template": "来自来源的任务：{text}",
                "acceptance": ["补测试"],
            }
            await svc.update_policy(
                user,
                PolicyIn(
                    accept_mode="auto",
                    rules=[rule],
                    note="auto",
                    base_revision=0,
                    confirm=True,
                ),
            )
            cost_svc = InferenceCostService(db)
            await cost_svc.upsert_price(
                admin,
                provider_id=provider.id,
                model="m",
                input_price=1.0,
                output_price=0.0,
                cache_read_price=None,
            )
            await cost_svc.update_settings(admin, currency="USD", monthly_budget=100.0)

            async def add_trigger(label: str) -> str:
                tid = f"manual:{label}:{uuid.uuid4().hex[:6]}"
                db.add(
                    PaTrigger(
                        id=tid,
                        user_id=user.id,
                        kind="file",
                        title=label,
                        text=f"Please fix auth {label}",
                        actor="manual",
                        refs=[],
                        meta={"intent_evidence": True},
                        status="new",
                    )
                )
                await db.commit()
                return tid

            now = datetime.now(timezone.utc)

            async def add_cost(tokens_million: int):
                db.add(
                    _usage(
                        user_id=user.id,
                        provider=provider,
                        model="m",
                        input_tokens=tokens_million * 1_000_000,
                        output_tokens=0,
                        cache_read_tokens=0,
                        created_at=now,
                    )
                )
                await db.commit()

            # 无消费：auto 正常派发（建立对照）
            t0 = await add_trigger("ok")
            res = await svc.evaluate_trigger(
                user, await db.get(PaTrigger, t0), (await svc.get_policy(user))["active"], supervisor=sup
            )
            assert res["decision"] == "dispatched"
            assert len(sup.started) == 1

            # 80% warning（critical threshold 95% 未到）仍放行
            await add_cost(80)
            t1 = await add_trigger("warn")
            res = await svc.evaluate_trigger(
                user, await db.get(PaTrigger, t1), (await svc.get_policy(user))["active"], supervisor=sup
            )
            assert res["decision"] == "dispatched"
            assert len(sup.started) == 2

            # 95% critical：auto 拒绝，不创建任务、不启动 supervisor
            await add_cost(15)
            t2 = await add_trigger("critical")
            res = await svc.evaluate_trigger(
                user, await db.get(PaTrigger, t2), (await svc.get_policy(user))["active"], supervisor=sup
            )
            assert res["decision"] == "rejected"
            trigger = await db.get(PaTrigger, t2)
            assert trigger.status == "observed"
            meta = trigger.meta
            assert meta["reason"] == "budget_guard"
            assert meta["would_create_task"] is False
            assert "预算" in meta["why"] and "95" in meta["why"]
            assert meta["budget_level"] == "critical"
            assert meta["proposed_spec"]["title"] == "修复认证问题"
            assert trigger.task_id is None
            assert len(sup.started) == 2
            user_tasks = (
                await db.execute(select(PaTask).where(PaTask.user_id == user.id))
            ).scalars().all()
            assert len(user_tasks) == 2

            # 手动派发同一被护栏挡下的触发仍可用
            dispatched = await svc.dispatch_trigger(user, t2, supervisor=sup)
            assert dispatched["trigger"]["status"] == "dispatched"
            assert dispatched["trigger"]["meta"]["dispatched_by"] == "human"
            assert dispatched["task"]["title"] == "修复认证问题"
            assert len(sup.started) == 3

            # exceeded（>=100%）：仍然拒绝 auto
            await add_cost(5)
            t3 = await add_trigger("exceeded")
            res = await svc.evaluate_trigger(
                user, await db.get(PaTrigger, t3), (await svc.get_policy(user))["active"], supervisor=sup
            )
            assert res["decision"] == "rejected"
            meta3 = (await db.get(PaTrigger, t3)).meta
            assert meta3["budget_level"] == "exceeded"
            assert len(sup.started) == 3

            # observe 模式不受预算护栏影响（只记录 would_create）
            # 用新策略版本切回 observe（旧 auto 规则保留在 v1；v2 为 observe）
            p = (await svc.get_policy(user))["active"]
            await svc.update_policy(
                user,
                PolicyIn(
                    accept_mode="observe",
                    rules=[rule],
                    note="observe",
                    base_revision=p["version"],
                    confirm=True,
                ),
            )
            t4 = await add_trigger("observe")
            res = await svc.evaluate_trigger(
                user, await db.get(PaTrigger, t4), (await svc.get_policy(user))["active"], supervisor=sup
            )
            assert res["decision"] == "would_create"
            assert (await db.get(PaTrigger, t4)).status == "would_create"

    _with_db(monkeypatch, run)
