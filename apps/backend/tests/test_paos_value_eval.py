"""PAOS 价值评测闭环：纯指标/阈值门 + 临时隔离 schema 的固定 golden 场景。"""

from __future__ import annotations

import asyncio
import uuid

from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.config import postgre_addr
from src.models import Base
from src.paos.value_eval import (
    aggregate_results,
    build_report,
    load_golden,
    run_cases,
    threshold_problems,
)


def _with_db(callback):
    schema = f"test_paos_value_eval_{uuid.uuid4().hex[:8]}"
    base = make_url(postgre_addr)
    admin = create_async_engine(base)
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
                await conn.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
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


def _case(cid: str, category: str, *, passed: bool, critical: bool = False) -> dict:
    return {
        "id": cid,
        "category": category,
        "critical": critical,
        "passed": passed,
        "duration_ms": 2.0,
        "checks": {"synthetic": passed},
        "detail": {},
        "error": None if passed else "synthetic_failure",
    }


def test_value_eval_aggregation_thresholds_and_golden_validation():
    golden = load_golden()
    assert golden["format"] == "ametrine.paos.value_golden.v1"
    ids = [case["id"] for case in golden["cases"]]
    assert ids == [
        "memory_trust_gate",
        "memory_injection_quarantine",
        "memory_audience_isolation",
        "memory_feedback_loop",
        "memory_correction_recall",
        "memory_forget_withhold",
        "memory_usage_attribution",
    ]

    results = [
        _case("a", "trust", passed=True, critical=True),
        _case("b", "value", passed=True),
        _case("c", "value", passed=False),
    ]
    metrics = aggregate_results(results)
    assert metrics["total"] == 3
    assert metrics["passed"] == 2
    assert metrics["failed"] == 1
    assert metrics["pass_rate"] == 0.6667
    assert metrics["critical_failures"] == 0
    assert metrics["by_category"]["value"] == {
        "total": 2,
        "passed": 1,
        "failed": 1,
        "pass_rate": 0.5,
    }
    assert threshold_problems(
        metrics, {"min_pass_rate": 0.6, "max_critical_failures": 0}
    ) == []
    problems = threshold_problems(
        metrics, {"min_pass_rate": 1.0, "max_critical_failures": 0}
    )
    assert len(problems) == 1 and "pass_rate" in problems[0]

    critical_fail = aggregate_results(
        results + [_case("d", "trust", passed=False, critical=True)]
    )
    assert critical_fail["critical_failures"] == 1
    crit_problems = threshold_problems(
        critical_fail, {"min_pass_rate": 0.5, "max_critical_failures": 0}
    )
    assert len(crit_problems) == 1 and "critical_failures" in crit_problems[0]

    ok_report = build_report(
        results[:2],
        {
            "format": golden["format"],
            "version": "test",
            "cases": golden["cases"],
            "thresholds": {"min_pass_rate": 1.0, "max_critical_failures": 0},
        },
        generated_at="2026-12-30T00:00:00+00:00",
    )
    assert ok_report["passed"] is True and ok_report["problems"] == []
    assert ok_report["format"] == "ametrine.paos.value_eval.v1"
    assert ok_report["thresholds"] == {
        "min_pass_rate": 1.0,
        "max_critical_failures": 0,
    }


def test_value_eval_live_golden_cases_all_pass_in_isolated_schema():
    async def run(factory):
        golden = load_golden()
        report = await run_cases(factory, golden)
        assert report["golden_count"] == len(golden["cases"])
        assert report["passed"] is True, report["problems"]
        assert report["metrics"]["pass_rate"] == 1.0
        assert report["metrics"]["critical_failures"] == 0
        for case in report["cases"]:
            assert case["passed"] is True, (
                case["id"],
                case.get("error"),
                case.get("checks"),
            )
            assert case["error"] is None
        by_id = {case["id"]: case for case in report["cases"]}
        assert by_id["memory_feedback_loop"]["detail"]["value_check_before"] == "warn"
        assert by_id["memory_feedback_loop"]["detail"]["value_check_after"] == "pass"
        assert by_id["memory_usage_attribution"]["detail"]["value_check"] == "pass"
        assert all(
            case["category"] in {"trust", "sovereignty", "value", "loop"}
            for case in report["cases"]
        )

    _with_db(run)
