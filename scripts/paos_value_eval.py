#!/usr/bin/env python3
"""PAOS 价值评测门：固定场景集 + 可复现指标/阈值门（临时隔离 schema，自动清理）。

运行：
    apps/backend/.venv/bin/python scripts/paos_value_eval.py \
        --json-out docs/compat/paos_value_eval_baseline.json
离线自检（不连数据库，验证指标聚合与阈值门逻辑）：
    apps/backend/.venv/bin/python scripts/paos_value_eval.py --self-test

退出码：0 通过阈值；1 指标未过阈值；2 参数/环境错误。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "apps" / "backend"
sys.path.insert(0, str(BACKEND))

from src.paos.value_eval import (  # noqa: E402
    DEFAULT_GOLDEN,
    build_report,
    load_golden,
    run_cases,
)


async def _run_isolated(golden: dict) -> dict:
    from sqlalchemy import text
    from sqlalchemy.engine import make_url
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from src.config import postgre_addr
    from src.models import Base

    schema = f"test_paos_value_eval_{uuid.uuid4().hex[:8]}"
    base = make_url(postgre_addr)
    admin = create_async_engine(base)
    engine = create_async_engine(
        base,
        connect_args={"server_settings": {"search_path": f"{schema},public"}},
    )
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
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
            report = await run_cases(factory, golden)
        finally:
            await engine.dispose()
            async with admin.begin() as conn:
                await conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
    finally:
        await admin.dispose()
    report["mode"] = "isolated_schema"
    report["cleaned"] = True
    return report


def self_test(golden: dict) -> dict:
    ok_results = [
        {
            "id": case["id"],
            "category": case.get("category") or "general",
            "critical": bool(case.get("critical")),
            "description": case.get("description") or "",
            "passed": True,
            "duration_ms": 1.0,
            "checks": {"synthetic_pass": True},
            "detail": {},
            "error": None,
        }
        for case in golden["cases"]
    ]
    report = build_report(ok_results, golden)
    if not report["passed"] or report["problems"]:
        raise AssertionError("self-test: 全通过样例不应触发阈值问题")
    failed = [dict(item) for item in ok_results]
    failed[0]["passed"] = False
    failed[0]["error"] = "synthetic_failure"
    bad = build_report(failed, golden)
    if bad["passed"]:
        raise AssertionError("self-test: 失败样例不应通过阈值门")
    if bad["metrics"]["failed"] != 1 or not bad["problems"]:
        raise AssertionError("self-test: 失败指标/问题列表不正确")
    if any(case.get("critical") for case in golden["cases"]):
        if bad["metrics"]["critical_failures"] < 1:
            raise AssertionError("self-test: 关键场景失败应计入 critical_failures")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="PAOS 价值评测门")
    parser.add_argument("--golden", default=str(DEFAULT_GOLDEN))
    parser.add_argument("--json-out", default=None)
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="离线自检（不连数据库，验证聚合与阈值门逻辑）",
    )
    args = parser.parse_args()
    try:
        golden = load_golden(Path(args.golden))
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    if args.self_test:
        report = self_test(golden)
        print(
            json.dumps(
                {
                    "self_test": "ok",
                    "golden_count": len(golden["cases"]),
                    "cases": [case["id"] for case in golden["cases"]],
                },
                ensure_ascii=False,
            )
        )
        return 0
    try:
        report = asyncio.run(_run_isolated(golden))
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    if args.json_out:
        out = Path(args.json_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    print(
        json.dumps(
            {
                "passed": report["passed"],
                "metrics": report["metrics"],
                "problems": report["problems"],
                "cleaned": report.get("cleaned"),
            },
            ensure_ascii=False,
        )
    )
    for case in report["cases"]:
        if not case["passed"]:
            print(
                f"FAIL {case['id']} ({case['category']}): {case.get('error') or case.get('checks')}",
                file=sys.stderr,
            )
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
