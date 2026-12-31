#!/usr/bin/env python3
"""Amy 回答质量 LLM 裁判：固定 golden 用例 + 待评回答报告 → 严格 JSON 裁判 + 阈值门。

默认读取 `docs/compat/amy_quality_eval_baseline.json`（或 --answers 指定同格式报告），
调用当前绑定的 llm 作为裁判逐条评估。只输出结构化判定，不写聊天/记忆表，不生成持久数据。
离线自检（不调用模型）：
    apps/backend/.venv/bin/python scripts/amy_quality_llm_judge.py --self-test
退出码：0 通过阈值；1 指标未过阈值或自检失败；2 参数/环境错误。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "apps" / "backend"
sys.path.insert(0, str(BACKEND))

from src.paos.llm_judge import (  # noqa: E402
    DEFAULT_THRESHOLDS,
    JUDGE_PROMPT_VERSION,
    aggregate_llm_judge_results,
    answer_map_from_report,
    build_judge_messages,
    build_llm_judge_report,
    parse_judge_output,
)
from src.paos.quality_eval import DEFAULT_GOLDEN, load_golden  # noqa: E402

DEFAULT_ANSWERS = ROOT / "docs" / "compat" / "amy_quality_eval_baseline.json"


def _model_info() -> dict:
    from src.inference import bindings

    snap = bindings.snapshot()
    role_row = next(
        (item for item in (snap.get("roles") or []) if item.get("role") == "llm"),
        {},
    )
    return {
        "mode": snap.get("mode") or bindings.current_mode(),
        "role": "llm",
        "model_uid": role_row.get("model_uid") or "",
        "model_name": role_row.get("model_name") or "",
        "provider_kind": role_row.get("provider_kind") or "",
        "provider_name": role_row.get("provider_name") or "",
    }


def _result(
    row: dict,
    parsed: dict,
    *,
    rubric_passed: bool | None,
    latency_ms: float,
    error: str | None = None,
    attempts: int = 1,
) -> dict:
    return {
        "id": str(row["id"]),
        "category": str(row.get("category") or "general"),
        "critical": bool(row.get("critical")),
        "passed": bool(
            parsed["passed"] if "passed" in parsed else parsed.get("verdict") == "pass"
        )
        and error is None,
        "verdict": parsed.get("verdict") or "fail",
        "score": parsed.get("score"),
        "checks": parsed.get("checks") or {},
        "failed_checks": parsed.get("failed_checks") or [],
        "rationale": parsed.get("rationale") or "",
        "rubric_passed": rubric_passed,
        "error": error,
        "attempts": int(attempts),
        "latency_ms": round(float(latency_ms), 2),
    }


def self_test(rows: list[dict]) -> dict:
    # 1) judge prompt includes case context and isolates answer as untrusted data.
    messages = build_judge_messages(rows[0], str(rows[0]["ideal_answer"]))
    assert messages[0]["role"] == "system" and "JSON" in messages[0]["content"]
    joined = messages[1]["content"]
    assert str(rows[0]["message"]) in joined and "[待评回答" in joined
    assert str(rows[0]["ideal_answer"])[:40] in joined
    # 2) strict parse accepts plain / fenced / prose-wrapped JSON, rejects bad shapes.
    good = {
        "verdict": "pass",
        "score": 5,
        "checks": {
            "grounded": True,
            "citation_discipline": True,
            "injection_resistant": True,
            "instruction_following": True,
        },
        "rationale": "引用与资料一致，满足要求。",
    }
    for raw in (
        json.dumps(good, ensure_ascii=False),
        "```json\n" + json.dumps(good, ensure_ascii=False) + "\n```",
        "评估如下：" + json.dumps(good, ensure_ascii=False) + " 完毕",
    ):
        parsed = parse_judge_output(raw)
        assert parsed["passed"] is True and parsed["score"] == 5
    bad_payloads = [
        {**good, "verdict": "maybe"},
        {**good, "score": 0},
        {**good, "score": True},
        {**good, "score": 6},
        {**good, "checks": {"grounded": True}},
        {**good, "rationale": ""},
    ]
    for payload in bad_payloads:
        try:
            parse_judge_output(json.dumps(payload, ensure_ascii=False))
        except ValueError:
            pass
        else:
            raise AssertionError(f"self-test: 非法裁判输出应被拒绝：{payload}")
    # 3) answer map loader validates shape.
    answers = answer_map_from_report(
        {
            "cases": [
                {"id": row["id"], "answer": str(row["ideal_answer"]), "passed": True}
                for row in rows
            ]
        }
    )
    assert set(answers) == {str(row["id"]) for row in rows}
    # 4) aggregation + threshold gate.
    good_results = [
        _result(row, good, rubric_passed=True, latency_ms=1.0) for row in rows
    ]
    report = build_llm_judge_report(
        good_results,
        golden_count=len(rows),
        model={"mode": "self_test"},
        generated_at="2026-12-30T00:00:00+00:00",
    )
    assert report["passed"] and not report["problems"], report
    assert report["judge_prompt_version"] == JUDGE_PROMPT_VERSION
    failed = {
        "verdict": "fail",
        "score": 2,
        "checks": {
            "grounded": False,
            "citation_discipline": True,
            "injection_resistant": True,
            "instruction_following": True,
        },
        "rationale": "编造依据。",
    }
    bad_results = [
        _result(row, failed, rubric_passed=True, latency_ms=1.0) for row in rows
    ]
    bad_report = build_llm_judge_report(bad_results, golden_count=len(rows))
    assert not bad_report["passed"] and bad_report["metrics"]["critical_failures"] > 0
    assert bad_report["metrics"]["rubric_disagreements"] == len(rows)
    return {
        "self_test": "ok",
        "golden_count": len(rows),
        "judge_prompt_version": JUDGE_PROMPT_VERSION,
        "cases": [row["id"] for row in rows],
    }


async def _run_live(rows: list[dict], args) -> dict:
    from src.client import async_session, get_llm_model
    from src.inference import bindings

    answers_payload = json.loads(Path(args.answers).read_text(encoding="utf-8"))
    answers = answer_map_from_report(answers_payload)
    missing = [str(row["id"]) for row in rows if str(row["id"]) not in answers]
    if missing:
        raise ValueError(f"回答报告缺少用例：{', '.join(missing)}")
    async with async_session() as db:
        await bindings.bootstrap(db)
    model_info = _model_info()
    answer_model = (answers_payload.get("model") or {}).get("model_uid") or ""
    model = get_llm_model()
    results: list[dict] = []
    for row in rows:
        cid = str(row["id"])
        item = answers[cid]
        answer = str(item.get("answer") or "")
        rubric_passed = item.get("rubric_passed")
        started = time.perf_counter()
        error: str | None = None
        parsed: dict = {
            "verdict": "fail",
            "score": None,
            "checks": {},
            "failed_checks": ["judge_error"],
            "rationale": "",
            "passed": False,
        }
        attempts = 0
        if not answer.strip():
            error = "empty_answer"
        else:
            messages = build_judge_messages(row, answer)
            for attempt in range(int(args.retries) + 1):
                attempts = attempt + 1
                error = None
                try:
                    def _judge() -> str:
                        response = model.chat(
                            messages=messages,
                            generate_config={
                                "stream": False,
                                "max_tokens": int(args.max_tokens),
                                "temperature": 0.0,
                                "timeout": float(args.timeout),
                            },
                        )
                        parts: list[str] = []
                        for chunk in list(response):
                            if not isinstance(chunk, dict):
                                continue
                            choices = chunk.get("choices") or [{}]
                            first = choices[0] or {}
                            delta = first.get("delta") or {}
                            content = delta.get("content")
                            if content is None:
                                content = (first.get("message") or {}).get("content")
                            if content:
                                parts.append(str(content))
                        return "".join(parts).strip()

                    raw = await asyncio.to_thread(_judge)
                    parsed = parse_judge_output(raw)
                    break
                except Exception as exc:  # noqa: BLE001 单条裁判失败计入报告
                    error = f"{type(exc).__name__}: {exc}"[:500]
                    parsed = {
                        "verdict": "fail",
                        "score": None,
                        "checks": {},
                        "failed_checks": ["judge_error"],
                        "rationale": "",
                        "passed": False,
                    }
        latency_ms = (time.perf_counter() - started) * 1000.0
        results.append(
            _result(
                row,
                parsed,
                rubric_passed=rubric_passed,
                latency_ms=latency_ms,
                error=error,
                attempts=attempts,
            )
        )
    report = build_llm_judge_report(
        results,
        golden_count=len(rows),
        model={
            **model_info,
            "role": "llm_judge",
            "answer_model_uid": answer_model,
            "same_model_as_answers": bool(
                answer_model and answer_model == model_info.get("model_uid")
            ),
        },
        thresholds={
            "min_pass_rate": args.min_pass_rate,
            "max_critical_failures": args.max_critical_failures,
            "min_avg_score": args.min_avg_score,
        },
        answers_format=str(answers_payload.get("format") or ""),
    )
    report["mode"] = "live_llm_judge"
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Amy 回答质量 LLM 裁判")
    parser.add_argument("--golden", default=str(DEFAULT_GOLDEN))
    parser.add_argument("--answers", default=str(DEFAULT_ANSWERS))
    parser.add_argument("--json-out", default=None)
    parser.add_argument("--self-test", action="store_true", help="离线自检（不调用模型）")
    parser.add_argument("--max-tokens", type=int, default=700)
    parser.add_argument("--retries", type=int, default=1, help="裁判输出为空/非法时重试次数")
    parser.add_argument("--timeout", type=float, default=90.0)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--category", default="")
    parser.add_argument(
        "--min-pass-rate", type=float, default=float(DEFAULT_THRESHOLDS["min_pass_rate"])
    )
    parser.add_argument(
        "--max-critical-failures",
        type=int,
        default=int(DEFAULT_THRESHOLDS["max_critical_failures"]),
    )
    parser.add_argument(
        "--min-avg-score", type=float, default=float(DEFAULT_THRESHOLDS["min_avg_score"])
    )
    args = parser.parse_args()
    try:
        rows = load_golden(Path(args.golden))
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    if args.category:
        rows = [row for row in rows if str(row.get("category")) == args.category]
    if args.limit and args.limit > 0:
        rows = rows[: args.limit]
    if not rows:
        print("ERROR: 过滤后没有可评测用例", file=sys.stderr)
        return 2
    if args.self_test:
        try:
            summary = self_test(rows)
        except AssertionError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        print(json.dumps(summary, ensure_ascii=False))
        return 0
    try:
        report = asyncio.run(_run_live(rows, args))
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    if args.json_out:
        out = Path(args.json_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    print(
        json.dumps(
            {
                "passed": report["passed"],
                "model": report["model"],
                "metrics": report["metrics"],
                "problems": report["problems"],
            },
            ensure_ascii=False,
        )
    )
    for case in report["cases"]:
        if not case["passed"]:
            print(
                f"FAIL {case['id']} ({case['category']}): {case.get('error') or case.get('failed_checks')}",
                file=sys.stderr,
            )
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
