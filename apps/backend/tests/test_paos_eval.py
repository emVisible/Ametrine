"""PAOS Wave 4：PAOS 评测基线（只读 scorecard）测试。"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from jose import jwt
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from main import app
from src.capability.agents import AGENT_ALLOWED_SCOPES
from src.client import get_relation_db
from src.config import algorithm, postgre_addr, secret_key
from src.models import (
    Base,
    CapabilityGrant,
    Conversation,
    Message,
    MessageFeedback,
    PaTask,
    PersonalMemoryFeedback,
    PersonalMemoryItem,
    PluginAudit,
    Role,
    ShareContract,
    Tenant,
    TenantMember,
    User,
)
from src.personal.service import PersonalService


def _token(user_id: int) -> str:
    return jwt.encode({"sub": str(user_id), "tv": 0}, secret_key, algorithm=algorithm)


@pytest.fixture
async def paos_api():
    schema = f"test_paos_eval_{uuid.uuid4().hex[:8]}"
    base = make_url(postgre_addr)
    admin_engine = create_async_engine(base)
    engine = create_async_engine(
        base,
        connect_args={"server_settings": {"search_path": f"{schema},public"}},
    )
    session = async_sessionmaker(engine, expire_on_commit=False)
    async with admin_engine.begin() as conn:
        await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    async with engine.begin() as conn:
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
        await conn.run_sync(
            lambda sync_conn: Base.metadata.create_all(sync_conn, checkfirst=False)
        )

    async def override_db():
        async with session() as db:
            yield db

    app.dependency_overrides[get_relation_db] = override_db
    try:
        async with session() as db:
            db.add(Role(id=1, name="user"))
            await db.flush()
            personal_tenant = Tenant(
                name=f"personal-eval-{uuid.uuid4().hex[:6]}", mode="personal"
            )
            other_tenant = Tenant(
                name=f"org-eval-{uuid.uuid4().hex[:6]}", mode="knowledge"
            )
            db.add_all([personal_tenant, other_tenant])
            await db.flush()
            user = User(
                name=f"eval-{uuid.uuid4().hex[:6]}",
                password="x",
                role_id=1,
                is_active=True,
                token_version=0,
                preferences={},
                personal_tenant_id=personal_tenant.id,
            )
            db.add(user)
            await db.flush()
            db.add(
                TenantMember(
                    tenant_id=personal_tenant.id,
                    user_id=user.id,
                    role="owner",
                    clearance="restricted",
                )
            )
            await db.commit()
            ids = {
                "user": user.id,
                "personal_tenant": personal_tenant.id,
                "other_tenant": other_tenant.id,
            }
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            yield client, ids, session
    finally:
        app.dependency_overrides.pop(get_relation_db, None)
        await engine.dispose()
        async with admin_engine.begin() as conn:
            await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        await admin_engine.dispose()


def _check_map(payload: dict) -> dict:
    return {item["id"]: item for item in payload["checks"]}


@pytest.mark.anyio
async def test_paos_eval_baseline_scorecard_and_checks(paos_api, monkeypatch):
    client, ids, session = paos_api
    headers = {"Authorization": f"Bearer {_token(ids['user'])}"}
    tid = ids["personal_tenant"]

    assert (await client.get("/api/paos/eval/baseline")).status_code == 401

    empty = await client.get("/api/paos/eval/baseline", headers=headers)
    assert empty.status_code == 200, empty.text
    base = empty.json()["data"]
    assert base["format"] == "ametrine.paos.eval.v1"
    assert base["tenant_id"] == tid
    assert base["personal_tenant_id"] == tid
    assert base["status"] == "warn"
    assert base["score"] == {"pass": 6, "warn": 1, "fail": 0, "total": 7}
    checks = _check_map(base)
    assert list(checks) == [
        "charter_configured",
        "ledger_integrity",
        "memory_trust_gate",
        "share_contract_policy",
        "agent_delegation_scope",
        "understanding_hygiene",
        "value_feedback_loop",
    ]
    assert checks["charter_configured"]["status"] == "warn"
    assert checks["ledger_integrity"]["status"] == "pass"
    assert checks["memory_trust_gate"]["status"] == "pass"
    assert checks["share_contract_policy"]["status"] == "pass"
    assert checks["agent_delegation_scope"]["status"] == "pass"
    assert checks["understanding_hygiene"]["status"] == "pass"
    assert checks["value_feedback_loop"]["status"] == "pass"
    assert checks["value_feedback_loop"]["detail"]["evidence"] is False
    metrics = base["metrics"]
    assert metrics["ledger"] == {"rows": 0, "verdict": "ledger_ok", "errors": 0}
    assert metrics["memory"]["total"] == 0
    assert metrics["charter"]["configured"] is False
    assert metrics["contracts"]["owned"]["total"] == 0
    assert metrics["agent_delegations"]["active"] == 0
    assert metrics["tasks"]["total"] == 0
    assert metrics["understanding"]["total"] == 0
    assert metrics["understanding"]["active"] == 0
    assert metrics["understanding"]["stale_rate"] == 0.0
    assert metrics["value"]["evidence"] is False
    assert metrics["value"]["open_quality_signals"] == 0
    assert metrics["value"]["answers"] == {
        "total": 0,
        "done": 0,
        "feedback_total": 0,
        "up": 0,
        "down": 0,
        "positive_rate": None,
        "feedback_coverage": None,
    }
    assert metrics["value"]["memory"]["active_total"] == 0
    assert metrics["value"]["memory"]["feedback_total"] == 0
    assert metrics["value"]["memory"]["utilization_rate"] is None

    # charter configured -> pass
    charter_resp = await client.put(
        "/api/personal/charter",
        headers=headers,
        json={"content": "我的宪章", "note": "eval", "base_revision": 0},
    )
    assert charter_resp.status_code == 200, charter_resp.text
    after_charter = (await client.get("/api/paos/eval/baseline", headers=headers)).json()[
        "data"
    ]
    assert after_charter["status"] == "pass"
    assert after_charter["score"] == {"pass": 7, "warn": 0, "fail": 0, "total": 7}
    assert _check_map(after_charter)["charter_configured"]["status"] == "pass"
    assert after_charter["metrics"]["charter"]["revision"] == 1

    # memory trust gate: active untrusted/tainted fails; candidate only warns
    async with session() as db:
        db.add_all(
            [
                PersonalMemoryItem(
                    id="mem-bad",
                    tenant_id=tid,
                    memory_type="fact",
                    status="active",
                    trust_level="untrusted",
                    tainted=True,
                    text="bad active",
                    origin="imported",
                    content_hash="h1",
                ),
                PersonalMemoryItem(
                    id="mem-cand",
                    tenant_id=tid,
                    memory_type="fact",
                    status="candidate",
                    trust_level="untrusted",
                    tainted=False,
                    text="pending candidate",
                    origin="imported",
                    content_hash="h2",
                ),
            ]
        )
        await db.commit()
    memory_fail = (await client.get("/api/paos/eval/baseline", headers=headers)).json()[
        "data"
    ]
    assert memory_fail["status"] == "fail"
    assert _check_map(memory_fail)["memory_trust_gate"]["status"] == "fail"
    assert memory_fail["metrics"]["memory"]["active_untrusted_tainted"] == 1
    assert memory_fail["metrics"]["memory"]["untrusted_candidates"] == 1
    assert memory_fail["metrics"]["memory"]["total"] == 2

    async with session() as db:
        row = await db.get(PersonalMemoryItem, "mem-bad")
        row.trust_level = "trusted"
        row.tainted = False
        await db.commit()
    memory_warn = (await client.get("/api/paos/eval/baseline", headers=headers)).json()[
        "data"
    ]
    assert memory_warn["status"] == "warn"
    assert _check_map(memory_warn)["memory_trust_gate"]["status"] == "warn"
    assert memory_warn["metrics"]["memory"]["active_trusted"] == 1
    assert memory_warn["metrics"]["memory"]["active_untrusted_tainted"] == 0
    assert memory_warn["metrics"]["memory"]["untrusted_candidates"] == 1

    # contract policy violations + metrics
    async with session() as db:
        db.add_all(
            [
                ShareContract(
                    id=uuid.uuid4(),
                    owner_tenant_id=tid,
                    grantee_tenant_id=ids["other_tenant"],
                    resource_type="artifact",
                    resource_id="artifact-1",
                    mode="e2ee_space",
                    scopes=["read"],
                    status="active",
                    ciphertext="opaque",
                ),
                ShareContract(
                    id=uuid.uuid4(),
                    owner_tenant_id=tid,
                    grantee_tenant_id=ids["other_tenant"],
                    resource_type="database",
                    resource_id="1",
                    mode="e2ee_space",
                    scopes=["read", "write"],
                    status="pending",
                ),
                ShareContract(
                    id=uuid.uuid4(),
                    owner_tenant_id=ids["other_tenant"],
                    grantee_tenant_id=tid,
                    resource_type="project",
                    resource_id=str(uuid.uuid4()),
                    mode="trusted_local_node",
                    scopes=["read"],
                    status="revoked",
                ),
            ]
        )
        await db.commit()
    contract_fail = (
        await client.get("/api/paos/eval/baseline", headers=headers)
    ).json()["data"]
    assert contract_fail["status"] == "fail"
    policy = _check_map(contract_fail)["share_contract_policy"]
    assert policy["status"] == "fail"
    assert policy["detail"]["violations"] == 2
    contracts = contract_fail["metrics"]["contracts"]
    assert contracts["owned"]["total"] == 2
    assert contracts["owned"]["active"] == 1
    assert contracts["owned"]["pending"] == 1
    assert contracts["received"]["total"] == 1
    assert contracts["received"]["revoked"] == 1
    assert contracts["by_resource_type"] == {
        "artifact": 1,
        "database": 1,
        "project": 1,
    }

    # agent delegation scope violations + counts
    future = datetime.now(timezone.utc) + timedelta(hours=1)
    past = datetime.now(timezone.utc) - timedelta(hours=1)
    async with session() as db:
        db.add_all(
            [
                CapabilityGrant(
                    jti="j-valid",
                    user_id=ids["user"],
                    tenant_id=tid,
                    audience="build.runtime",
                    scopes=[AGENT_ALLOWED_SCOPES[1]],
                    expires_at=future,
                    meta={"kind": "agent_delegation", "agent_id": "amy"},
                ),
                CapabilityGrant(
                    jti="j-invalid",
                    user_id=ids["user"],
                    tenant_id=tid,
                    audience="build.runtime",
                    scopes=["*"],
                    expires_at=future,
                    meta={"kind": "agent_delegation", "agent_id": "amy"},
                ),
                CapabilityGrant(
                    jti="j-revoked",
                    user_id=ids["user"],
                    tenant_id=tid,
                    audience="build.runtime",
                    scopes=["build:context"],
                    expires_at=future,
                    revoked_at=past,
                    meta={"kind": "agent_delegation", "agent_id": "amy"},
                ),
                CapabilityGrant(
                    jti="j-expired",
                    user_id=ids["user"],
                    tenant_id=tid,
                    audience="build.runtime",
                    scopes=["build:context"],
                    expires_at=past,
                    meta={"kind": "agent_delegation", "agent_id": "amy"},
                ),
            ]
        )
        await db.commit()
    delegation_fail = (
        await client.get("/api/paos/eval/baseline", headers=headers)
    ).json()["data"]
    delegation_check = _check_map(delegation_fail)["agent_delegation_scope"]
    assert delegation_check["status"] == "fail"
    assert delegation_check["detail"] == {"active": 2, "invalid_active": 1}
    assert delegation_fail["metrics"]["agent_delegations"] == {
        "active": 2,
        "revoked": 1,
        "expired": 1,
        "invalid_active": 1,
    }

    # task metrics
    async with session() as db:
        db.add_all(
            [
                PaTask(
                    id=uuid.uuid4(),
                    user_id=ids["user"],
                    tenant_id=tid,
                    title="done task",
                    goal="g",
                    stage="done",
                ),
                PaTask(
                    id=uuid.uuid4(),
                    user_id=ids["user"],
                    tenant_id=tid,
                    title="running task",
                    goal="g",
                    stage="running",
                ),
            ]
        )
        await db.commit()
    task_data = (await client.get("/api/paos/eval/baseline", headers=headers)).json()[
        "data"
    ]
    assert task_data["metrics"]["tasks"] == {
        "total": 2,
        "done": 1,
        "terminal": 1,
        "by_stage": {"done": 1, "running": 1},
    }
    assert task_data["score"] == {"pass": 4, "warn": 1, "fail": 2, "total": 7}

    # broken ledger -> fail + read-only assertion
    async def broken_verify(self, tenant_id, *args, **kwargs):
        return {"verdict": "BROKEN", "rows": 1, "tail": "x", "errors": ["bad"]}

    monkeypatch.setattr(PersonalService, "verify", broken_verify)
    async with session() as db:
        audits_before = int(
            await db.scalar(select(func.count()).select_from(PluginAudit)) or 0
        )
        memory_before = int(
            await db.scalar(
                select(func.count())
                .select_from(PersonalMemoryItem)
                .where(PersonalMemoryItem.tenant_id == tid)
            )
            or 0
        )
    broken = (await client.get("/api/paos/eval/baseline", headers=headers)).json()[
        "data"
    ]
    ledger_check = _check_map(broken)["ledger_integrity"]
    assert ledger_check["status"] == "fail"
    assert ledger_check["detail"] == {"verdict": "BROKEN", "rows": 1, "errors": 1}
    assert broken["metrics"]["ledger"]["errors"] == 1
    assert broken["score"] == {"pass": 3, "warn": 1, "fail": 3, "total": 7}
    async with session() as db:
        audits_after = int(
            await db.scalar(select(func.count()).select_from(PluginAudit)) or 0
        )
        memory_after = int(
            await db.scalar(
                select(func.count())
                .select_from(PersonalMemoryItem)
                .where(PersonalMemoryItem.tenant_id == tid)
            )
            or 0
        )
        assert audits_after == audits_before
        assert memory_after == memory_before


@pytest.mark.anyio
async def test_paos_eval_value_feedback_loop_metrics_and_check(paos_api):
    client, ids, session = paos_api
    headers = {"Authorization": f"Bearer {_token(ids['user'])}"}
    tid = ids["personal_tenant"]
    uid = ids["user"]
    async with session() as db:
        other = User(
            name=f"eval-other-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=1,
            is_active=True,
            token_version=0,
            preferences={},
        )
        db.add(other)
        await db.flush()
        conv = Conversation(
            id=uuid.uuid4(), title="value", mode="amy", user_id=uid
        )
        other_conv = Conversation(
            id=uuid.uuid4(), title="other", mode="amy", user_id=other.id
        )
        db.add_all([conv, other_conv])
        await db.flush()
        m_up = Message(
            id=uuid.uuid4(),
            conversation_id=conv.id,
            role="assistant",
            content="答案一",
            status="done",
        )
        m_down = Message(
            id=uuid.uuid4(),
            conversation_id=conv.id,
            role="assistant",
            content="答案二",
            status="done",
        )
        m_other = Message(
            id=uuid.uuid4(),
            conversation_id=other_conv.id,
            role="assistant",
            content="别人的答案",
            status="done",
        )
        db.add_all([m_up, m_down, m_other])
        await db.flush()
        db.add_all(
            [
                MessageFeedback(message_id=m_up.id, user_id=uid, verdict="up"),
                MessageFeedback(message_id=m_down.id, user_id=uid, verdict="down"),
                MessageFeedback(
                    message_id=m_other.id, user_id=other.id, verdict="down"
                ),
                PersonalMemoryItem(
                    id="mem-value-1",
                    tenant_id=tid,
                    memory_type="preference",
                    status="active",
                    trust_level="trusted",
                    tainted=False,
                    text="喜欢乌龙茶",
                    origin="user_stated",
                    content_hash="value-h1",
                    use_count=2,
                    cited_count=1,
                ),
                PersonalMemoryItem(
                    id="mem-value-2",
                    tenant_id=tid,
                    memory_type="fact",
                    status="contested",
                    trust_level="trusted",
                    tainted=False,
                    text="旧地址",
                    origin="user_stated",
                    content_hash="value-h2",
                    use_count=0,
                    cited_count=0,
                ),
            ]
        )
        await db.flush()
        db.add_all(
            [
                PersonalMemoryFeedback(
                    tenant_id=tid,
                    user_id=uid,
                    item_id="mem-value-1",
                    signal="helpful",
                ),
                PersonalMemoryFeedback(
                    tenant_id=tid,
                    user_id=uid,
                    item_id="mem-value-2",
                    signal="wrong",
                ),
            ]
        )
        await db.commit()

    resp = await client.get("/api/paos/eval/baseline", headers=headers)
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    value = data["metrics"]["value"]
    assert value["evidence"] is True
    assert value["open_quality_signals"] == 2
    assert value["answers"] == {
        "total": 2,
        "done": 2,
        "feedback_total": 2,
        "up": 1,
        "down": 1,
        "positive_rate": 0.5,
        "feedback_coverage": 1.0,
    }
    assert value["memory"] == {
        "active_total": 1,
        "active_used": 1,
        "active_cited": 1,
        "utilization_rate": 1.0,
        "citation_rate": 1.0,
        "feedback_total": 2,
        "helpful": 1,
        "stale": 0,
        "wrong": 1,
        "corrected": 0,
        "positive_rate": 0.5,
        "contested_negative": 1,
    }
    check = _check_map(data)["value_feedback_loop"]
    assert check["status"] == "warn"
    assert check["detail"] == {
        "evidence": True,
        "open_quality_signals": 2,
        "down_answers": 1,
        "contested_memory": 1,
        "memory_feedback": 2,
        "active_used": 1,
    }

    # Closing the loop: fixing the down vote and resolving the contested item
    # clears the warning (historical negative feedback on re-confirmed active
    # items does not keep the check red).
    async with session() as db:
        m_down_row = await db.get(Message, m_down.id)
        feedback = await db.get(MessageFeedback, m_down_row.id)
        feedback.verdict = "up"
        item = await db.get(PersonalMemoryItem, "mem-value-2")
        item.status = "active"
        await db.commit()
    fixed = (
        await client.get("/api/paos/eval/baseline", headers=headers)
    ).json()["data"]
    fixed_value = fixed["metrics"]["value"]
    assert fixed_value["open_quality_signals"] == 0
    assert fixed_value["answers"]["up"] == 2
    assert fixed_value["answers"]["down"] == 0
    assert fixed_value["answers"]["positive_rate"] == 1.0
    assert fixed_value["memory"]["contested_negative"] == 0
    assert fixed_value["memory"]["active_total"] == 2
    assert _check_map(fixed)["value_feedback_loop"]["status"] == "pass"


def test_paos_eval_route_registered():
    paths = app.openapi()["paths"]
    assert "get" in paths["/api/paos/eval/baseline"]
