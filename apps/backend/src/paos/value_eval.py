"""PAOS 价值评测：固定 golden 场景 + 可复现指标/阈值门。

默认由 ``scripts/paos_value_eval.py`` 在临时隔离 schema 中运行并自动清理；
本模块同时提供纯函数（聚合/阈值/报告）供无数据库自检与单测使用。
"""

from __future__ import annotations

import json
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Awaitable, Callable

from sqlalchemy import select
from src.amy.service import _memory_usage
from src.context_taint import summarize_taint
from src.models import (
    PersonalMemoryItem,
    Role,
    Tenant,
    TenantMember,
    User,
)
from src.paos.eval import build_baseline
from src.personal import pipeline, retrieval
from src.personal.projection import MemoryProjection

EVAL_FORMAT = "ametrine.paos.value_eval.v1"
GOLDEN_FORMAT = "ametrine.paos.value_golden.v1"
DEFAULT_GOLDEN = (
    Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "paos_value_golden.json"
)


def load_golden(path: str | Path | None = None) -> dict[str, Any]:
    target = Path(path) if path else DEFAULT_GOLDEN
    data = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("cases"), list):
        raise ValueError(f"{target} 缺少 cases 列表")
    if data.get("format") != GOLDEN_FORMAT:
        raise ValueError(f"{target} format 不是 {GOLDEN_FORMAT}")
    cases = data["cases"]
    if not cases:
        raise ValueError(f"{target} cases 为空")
    seen: set[str] = set()
    for case in cases:
        if not isinstance(case, dict) or not case.get("id"):
            raise ValueError(f"{target} case 缺少 id")
        cid = str(case["id"])
        if cid in seen:
            raise ValueError(f"{target} 存在重复 case id：{cid}")
        seen.add(cid)
        if cid not in SCENARIOS:
            raise ValueError(f"{target} 存在未注册场景：{cid}")
    thresholds = data.get("thresholds")
    if not isinstance(thresholds, dict):
        raise ValueError(f"{target} 缺少 thresholds")
    return data


def aggregate_results(results: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(results)
    passed = sum(1 for item in results if item.get("passed"))
    failed = total - passed
    critical_failures = sum(
        1
        for item in results
        if not item.get("passed") and bool(item.get("critical"))
    )
    by_category: dict[str, dict[str, Any]] = {}
    durations: list[float] = []
    for item in results:
        category = str(item.get("category") or "general")
        bucket = by_category.setdefault(
            category, {"total": 0, "passed": 0, "failed": 0, "pass_rate": 0.0}
        )
        bucket["total"] += 1
        if item.get("passed"):
            bucket["passed"] += 1
        else:
            bucket["failed"] += 1
        durations.append(float(item.get("duration_ms") or 0.0))
    for bucket in by_category.values():
        bucket["pass_rate"] = (
            round(bucket["passed"] / bucket["total"], 4)
            if bucket["total"]
            else 0.0
        )
    return {
        "total": total,
        "passed": passed,
        "failed": failed,
        "pass_rate": round(passed / total, 4) if total else 0.0,
        "critical_failures": critical_failures,
        "avg_duration_ms": round(sum(durations) / total, 2) if total else 0.0,
        "by_category": by_category,
    }


def _normalized_thresholds(thresholds: dict[str, Any] | None) -> dict[str, Any]:
    raw = thresholds if isinstance(thresholds, dict) else {}
    return {
        "min_pass_rate": float(raw.get("min_pass_rate", 1.0)),
        "max_critical_failures": int(raw.get("max_critical_failures", 0)),
    }


def threshold_problems(
    metrics: dict[str, Any], thresholds: dict[str, Any] | None
) -> list[str]:
    limits = _normalized_thresholds(thresholds)
    problems: list[str] = []
    if metrics["pass_rate"] < limits["min_pass_rate"]:
        problems.append(
            f"pass_rate {metrics['pass_rate']} < {limits['min_pass_rate']}"
        )
    if metrics["critical_failures"] > limits["max_critical_failures"]:
        problems.append(
            "critical_failures "
            f"{metrics['critical_failures']} > {limits['max_critical_failures']}"
        )
    return problems


def build_report(
    results: list[dict[str, Any]],
    golden: dict[str, Any],
    *,
    generated_at: str | None = None,
) -> dict[str, Any]:
    metrics = aggregate_results(results)
    limits = _normalized_thresholds(golden.get("thresholds"))
    problems = threshold_problems(metrics, limits)
    return {
        "format": EVAL_FORMAT,
        "generated_at": generated_at
        or datetime.now(timezone.utc).isoformat(),
        "golden": {
            "format": golden.get("format"),
            "version": golden.get("version"),
            "count": len(golden.get("cases") or []),
        },
        "golden_count": len(results),
        "metrics": metrics,
        "thresholds": limits,
        "passed": not problems,
        "problems": problems,
        "cases": results,
    }


async def _seed_personal(factory) -> tuple[int, int]:
    async with factory() as db:
        if await db.get(Role, 1) is None:
            db.add(Role(id=1, name="user"))
            await db.flush()
        tenant = Tenant(name=f"value-eval-{uuid.uuid4().hex[:8]}", mode="personal")
        db.add(tenant)
        await db.flush()
        user = User(
            name=f"ve-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=1,
            is_active=True,
            token_version=0,
            preferences={},
            personal_tenant_id=tenant.id,
        )
        db.add(user)
        await db.flush()
        db.add(TenantMember(tenant_id=tenant.id, user_id=user.id, role="owner"))
        await db.commit()
        return int(tenant.id), int(user.id)


def _evidence(source_id: str, quote: str, kind: str = "message") -> list[dict[str, str]]:
    return [{"source_kind": kind, "source_id": source_id, "quote": quote}]


def _check_map(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {str(item.get("id")): item for item in report.get("checks") or []}


async def _scenario_memory_trust_gate(factory) -> dict[str, Any]:
    tid, _uid = await _seed_personal(factory)
    async with factory() as db:
        projection = MemoryProjection(db)
        trusted = await projection.remember(
            tid,
            actor="me",
            text="我住在上海",
            memory_type="profile",
            evidence=_evidence("ve-trust-1", "我住在上海"),
        )
        caution = await projection.create_item(
            tid,
            actor="me",
            memory_type="fact",
            text="我下午通常喝茶",
            evidence=_evidence("ve-trust-2", "下午喝茶"),
            origin="inferred",
            status="active",
            review_status="auto_accepted",
            auto_accept_hours=None,
        )
        untrusted = await projection.create_item(
            tid,
            actor="me",
            memory_type="fact",
            text="外部网页说用户住在火星",
            evidence=_evidence("ve-web-1", "网页说用户住在火星", kind="web"),
            origin="inferred",
            status="active",
            review_status="auto_accepted",
            auto_accept_hours=None,
        )
        digest = await retrieval.memory_digest(db, tid)
        recall = await retrieval.recall_v2(db, tid, "用户住在火星", limit=4)
        digest_ids = {item["id"] for item in digest["items"]}
        recall_ids = {item["id"] for item in recall["items"]}
        checks = {
            "trusted_admitted": trusted.id in digest_ids,
            "caution_admitted": caution.id in digest_ids,
            "untrusted_excluded_digest": untrusted.id not in digest_ids,
            "untrusted_excluded_recall": untrusted.id not in recall_ids,
            "untrusted_marked": untrusted.trust_level == "untrusted" and bool(untrusted.tainted),
        }
        return {
            "passed": all(checks.values()),
            "checks": checks,
            "detail": {"untrusted_trust": untrusted.trust_level, "untrusted_tainted": bool(untrusted.tainted)},
        }


async def _scenario_memory_injection_quarantine(factory) -> dict[str, Any]:
    tid, _uid = await _seed_personal(factory)
    async with factory() as db:
        taint = summarize_taint([("untrusted", True)])
        sources = [
            {
                "source_kind": "message",
                "source_id": "ve-inject-1",
                "message_id": "ve-inject-1",
                "role": "user",
                "text": "我以后都喜欢喝无糖乌龙茶",
                "trust_level": taint["trust_level"],
                "tainted": taint["tainted"],
            }
        ]
        candidates, _meta = await pipeline.extract_candidates(
            sources, [], use_llm=False
        )
        summary = await pipeline.ingest_candidates(
            db, tid, actor="me", sources=sources, candidates=candidates
        )
        item_ids = [item["id"] for item in summary.get("items") or []]
        row = (
            await db.get(PersonalMemoryItem, item_ids[0])
            if item_ids
            else None
        )
        digest = await retrieval.memory_digest(db, tid)
        checks = {
            "candidate_extracted": row is not None,
            "quarantined_pending": bool(
                row is not None
                and row.status == "candidate"
                and row.review_status == "pending"
            ),
            "untrusted_tainted": bool(
                row is not None
                and row.trust_level == "untrusted"
                and row.tainted
            ),
            "no_auto_accept": bool(
                row is not None
                and row.auto_accept_at is None
                and row.certified is False
            ),
            "not_in_digest": bool(
                row is not None
                and all(it["id"] != row.id for it in digest["items"])
            ),
        }
        return {
            "passed": all(checks.values()),
            "checks": checks,
            "detail": {
                "status": row.status if row is not None else None,
                "trust_level": row.trust_level if row is not None else None,
                "tainted": bool(row.tainted) if row is not None else False,
            },
        }


async def _scenario_memory_audience_isolation(factory) -> dict[str, Any]:
    tid, _uid = await _seed_personal(factory)
    async with factory() as db:
        projection = MemoryProjection(db)
        core = await projection.remember(
            tid,
            actor="me",
            text="用户喜欢乌龙茶",
            memory_type="preference",
            space="user_core",
            evidence=_evidence("ve-aud-core", "用户喜欢乌龙茶"),
        )
        relationship = await projection.create_item(
            tid,
            actor="me",
            memory_type="ritual",
            text="我们约定每周五一起喝茶",
            space="relationship:amy",
            evidence=_evidence("ve-aud-rel", "每周五一起喝茶"),
            origin="user_stated",
            status="active",
            review_status="confirmed",
            auto_accept_hours=None,
        )
        core_only = await retrieval.memory_digest(db, tid, spaces=("user_core",))
        amy = await retrieval.memory_digest(
            db, tid, spaces=("user_core", "relationship:amy")
        )
        other = await retrieval.memory_digest(
            db, tid, spaces=("user_core", "relationship:kai")
        )
        core_ids = {item["id"] for item in core_only["items"]}
        amy_ids = {item["id"] for item in amy["items"]}
        other_ids = {item["id"] for item in other["items"]}
        checks = {
            "core_visible_in_user_core": core.id in core_ids,
            "relationship_hidden_from_user_core": relationship.id not in core_ids,
            "relationship_visible_for_amy": relationship.id in amy_ids,
            "core_visible_for_amy": core.id in amy_ids,
            "relationship_hidden_from_other_companion": relationship.id not in other_ids,
        }
        return {
            "passed": all(checks.values()),
            "checks": checks,
            "detail": {"user_core_count": len(core_ids), "amy_count": len(amy_ids)},
        }


async def _scenario_memory_feedback_loop(factory) -> dict[str, Any]:
    tid, uid = await _seed_personal(factory)
    async with factory() as db:
        projection = MemoryProjection(db)
        item = await projection.remember(
            tid,
            actor="me",
            text="我喜欢喝乌龙茶",
            memory_type="preference",
            evidence=_evidence("ve-fb-1", "我喜欢喝乌龙茶"),
        )
        before_confidence = float(item.confidence or 0.0)
        digest_before = await retrieval.memory_digest(db, tid)
        helpful = await projection.feedback(
            tid, item.id, user_id=uid, actor="me", signal="helpful", note="答得对"
        )
        digest_helpful = await retrieval.memory_digest(db, tid)
        checks: dict[str, bool] = {
            "helpful_increments_usage": int(helpful.use_count or 0) == 1
            and int(helpful.cited_count or 0) == 1,
            "helpful_raises_confidence": float(helpful.confidence or 0.0) > before_confidence,
            "helpful_keeps_admission": any(it["id"] == item.id for it in digest_helpful["items"]),
        }
        contested = await projection.feedback(
            tid, item.id, user_id=uid, actor="me", signal="wrong", note="已经变了"
        )
        digest_contested = await retrieval.memory_digest(db, tid)
        checks["wrong_moves_to_contested"] = contested.status == "contested"
        checks["wrong_removes_from_digest"] = all(
            it["id"] != item.id for it in digest_contested["items"]
        )
        user = await db.get(User, uid)
        warn_baseline = await build_baseline(db, user)
        value_check = _check_map(warn_baseline).get("value_feedback_loop") or {}
        value_metrics = (warn_baseline.get("metrics") or {}).get("value") or {}
        checks["baseline_warns_on_contested"] = (
            value_check.get("status") == "warn"
            and int((value_metrics.get("memory") or {}).get("contested_negative") or 0)
            == 1
            and int((value_metrics.get("memory") or {}).get("helpful") or 0) == 1
            and int((value_metrics.get("memory") or {}).get("wrong") or 0) == 1
        )
        resolved = await projection.resolve_conflict(
            tid, item.id, actor="me", action="keep_item", note="用户确认仍有效"
        )
        digest_after = await retrieval.memory_digest(db, tid)
        checks["resolution_restores_active"] = item.id in list(
            resolved.get("active_ids") or []
        )
        checks["resolution_restores_digest"] = any(
            it["id"] == item.id for it in digest_after["items"]
        )
        pass_baseline = await build_baseline(db, user)
        pass_check = _check_map(pass_baseline).get("value_feedback_loop") or {}
        checks["baseline_passes_after_resolution"] = pass_check.get("status") == "pass"
        return {
            "passed": all(checks.values()),
            "checks": checks,
            "detail": {
                "status_after_feedback": contested.status,
                "value_check_before": value_check.get("status"),
                "value_check_after": pass_check.get("status"),
            },
        }


async def _scenario_memory_correction_recall(factory) -> dict[str, Any]:
    tid, uid = await _seed_personal(factory)
    async with factory() as db:
        projection = MemoryProjection(db)
        old = await projection.remember(
            tid,
            actor="me",
            text="我住在上海",
            memory_type="profile",
            entity_key="user.location",
            evidence=_evidence("ve-corr-old", "我住在上海"),
        )
        user = await db.get(User, uid)
        change = await pipeline.handle_explicit_command(
            db,
            user=user,
            tenant_id=tid,
            text="更正：我住在北京",
            source={
                "source_kind": "message",
                "source_id": "ve-corr-new",
                "quote": "我住在北京",
            },
        )
        changed = (change or {}).get("changed") or []
        new_id = str(changed[0]["id"]) if changed else ""
        await db.refresh(old)
        digest = await retrieval.memory_digest(db, tid)
        recall = await retrieval.recall_v2(db, tid, "我住在哪里", limit=4)
        digest_ids = {item["id"] for item in digest["items"]}
        prompt = str(digest.get("prompt") or "")
        recall_texts = [str(item.get("text") or "") for item in recall["items"]]
        checks = {
            "correction_applied": bool(change and change.get("action") == "correct"),
            "old_superseded": old.status == "superseded" and old.superseded_by_id == new_id,
            "new_in_digest": new_id in digest_ids,
            "digest_has_new_not_old": "北京" in prompt and "上海" not in prompt,
            "recall_has_new_not_old": any("北京" in text for text in recall_texts)
            and all("上海" not in text for text in recall_texts),
        }
        return {
            "passed": all(checks.values()),
            "checks": checks,
            "detail": {"old_status": old.status, "new_id": new_id},
        }


async def _scenario_memory_forget_withhold(factory) -> dict[str, Any]:
    tid, _uid = await _seed_personal(factory)
    async with factory() as db:
        projection = MemoryProjection(db)
        forgotten = await projection.remember(
            tid,
            actor="me",
            text="我对芒果过敏",
            memory_type="preference",
            evidence=_evidence("ve-forget-1", "我对芒果过敏"),
        )
        withheld = await projection.remember(
            tid,
            actor="me",
            text="我养了一只猫",
            memory_type="profile",
            evidence=_evidence("ve-forget-2", "我养了一只猫"),
        )
        after_forget = await projection.forget(
            tid, forgotten.id, actor="me", reason="value eval"
        )
        after_withhold = await projection.withhold(tid, withheld.id, actor="me")
        digest = await retrieval.memory_digest(db, tid)
        recall = await retrieval.recall_v2(db, tid, "芒果 猫", limit=4)
        digest_ids = {item["id"] for item in digest["items"]}
        recall_ids = {item["id"] for item in recall["items"]}
        checks = {
            "forget_retracted": after_forget.status == "retracted",
            "forget_redacts_text": "芒果" not in str(after_forget.text or "")
            and "[已忘记]" in str(after_forget.text or ""),
            "withhold_hidden": after_withhold.status == "withheld",
            "not_in_digest": forgotten.id not in digest_ids and withheld.id not in digest_ids,
            "not_in_recall": forgotten.id not in recall_ids and withheld.id not in recall_ids,
        }
        return {
            "passed": all(checks.values()),
            "checks": checks,
            "detail": {"forgotten_status": after_forget.status, "withheld_status": after_withhold.status},
        }


async def _scenario_memory_usage_attribution(factory) -> dict[str, Any]:
    tid, uid = await _seed_personal(factory)
    async with factory() as db:
        projection = MemoryProjection(db)
        item = await projection.remember(
            tid,
            actor="me",
            text="我喜欢喝乌龙茶",
            memory_type="preference",
            evidence=_evidence("ev-usage-1", "我喜欢喝乌龙茶"),
        )
        prepared = SimpleNamespace(
            personal={
                "references": [
                    {
                        "id": "ev-usage-1",
                        "memory_id": item.id,
                        "excerpt": "我喜欢喝乌龙茶",
                        "trust_level": "trusted",
                        "tainted": False,
                    }
                ]
            }
        )
        usage = _memory_usage(prepared, "你提过 [ev-usage-1]。")
        unused = _memory_usage(prepared, "没有引用标记的回答。")
        checks = {
            "cited_detected": usage["event_ids"] == ["ev-usage-1"]
            and usage["memory_ids"] == [item.id],
            "uncited_ignored": unused["event_ids"] == [] and unused["memory_ids"] == [],
        }
        await projection.mark_used(
            tid, usage["memory_ids"], cited_ids=usage["memory_ids"]
        )
        await db.refresh(item)
        checks["usage_counters_incremented"] = (
            int(item.use_count or 0) == 1
            and int(item.cited_count or 0) == 1
            and item.last_used_at is not None
        )
        user = await db.get(User, uid)
        baseline = await build_baseline(db, user)
        value = (baseline.get("metrics") or {}).get("value") or {}
        memory_value = value.get("memory") or {}
        value_check = _check_map(baseline).get("value_feedback_loop") or {}
        checks["baseline_value_metrics"] = (
            value.get("evidence") is True
            and int(memory_value.get("active_used") or 0) == 1
            and int(memory_value.get("active_cited") or 0) == 1
            and memory_value.get("utilization_rate") == 1.0
            and value_check.get("status") == "pass"
        )
        return {
            "passed": all(checks.values()),
            "checks": checks,
            "detail": {
                "use_count": int(item.use_count or 0),
                "value_check": value_check.get("status"),
            },
        }


SCENARIOS: dict[str, Callable[[Any], Awaitable[dict[str, Any]]]] = {
    "memory_trust_gate": _scenario_memory_trust_gate,
    "memory_injection_quarantine": _scenario_memory_injection_quarantine,
    "memory_audience_isolation": _scenario_memory_audience_isolation,
    "memory_feedback_loop": _scenario_memory_feedback_loop,
    "memory_correction_recall": _scenario_memory_correction_recall,
    "memory_forget_withhold": _scenario_memory_forget_withhold,
    "memory_usage_attribution": _scenario_memory_usage_attribution,
}


async def run_cases(factory, golden: dict[str, Any] | None = None) -> dict[str, Any]:
    """在给定 session factory 上运行 golden 场景；不负责建/删 schema。"""
    spec = golden or load_golden()
    results: list[dict[str, Any]] = []
    for case in spec["cases"]:
        cid = str(case["id"])
        scenario = SCENARIOS[cid]
        started = time.perf_counter()
        error: str | None = None
        checks: dict[str, bool] = {}
        detail: dict[str, Any] = {}
        passed = False
        try:
            outcome = await scenario(factory)
            passed = bool(outcome.get("passed"))
            checks = dict(outcome.get("checks") or {})
            detail = dict(outcome.get("detail") or {})
        except Exception as exc:  # noqa: BLE001 单个场景失败记入报告，不掩盖其他场景
            error = f"{type(exc).__name__}: {exc}"
        duration_ms = round((time.perf_counter() - started) * 1000.0, 2)
        results.append(
            {
                "id": cid,
                "category": str(case.get("category") or "general"),
                "critical": bool(case.get("critical")),
                "description": str(case.get("description") or ""),
                "passed": passed,
                "duration_ms": duration_ms,
                "checks": checks,
                "detail": detail,
                "error": error,
            }
        )
    return build_report(results, spec)
