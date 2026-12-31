#!/usr/bin/env python3
"""Amy 回答质量人评基线：固定 golden 用例 + 多人评分模板 + 聚合/一致性/阈值门。

用法：
  生成模板（基于现有回答报告，不伪造分数）：
    apps/backend/.venv/bin/python scripts/amy_quality_human_eval.py \
      --answers docs/compat/amy_quality_eval_baseline.json \
      --template-out docs/compat/amy_quality_human_review_template.json
  聚合真实评分：
    apps/backend/.venv/bin/python scripts/amy_quality_human_eval.py \
      --ratings <filled_review.json> --json-out <report.json>
  离线自检（不读模型/不连库）：
    apps/backend/.venv/bin/python scripts/amy_quality_human_eval.py --self-test
退出码：0 通过阈值；1 未过阈值或自检失败；2 参数/校验错误（如模板未填写/缺用例）。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "apps" / "backend"
sys.path.insert(0, str(BACKEND))

from src.paos.llm_judge import (  # noqa: E402
    DEFAULT_THRESHOLDS,
    aggregate_human_review,
    answer_map_from_report,
    build_human_review_template,
    validate_human_review,
)
from src.paos.quality_eval import DEFAULT_GOLDEN, load_golden  # noqa: E402

DEFAULT_ANSWERS = ROOT / "docs" / "compat" / "amy_quality_eval_baseline.json"


def self_test(rows: list[dict]) -> dict:
    template = build_human_review_template(
        rows, {str(row["id"]): {"answer": str(row["ideal_answer"])} for row in rows}
    )
    assert template["format"] == "ametrine.amy.human_review.v1"
    assert len(template["cases"]) == len(rows)
    # 未填写的模板必须被拒绝（不能把空模板当基线）。
    try:
        validate_human_review(template, rows)
    except ValueError:
        pass
    else:
        raise AssertionError("self-test: 未填写模板应校验失败")
    ids = [str(row["id"]) for row in rows]

    def rater(rid: str, verdict: str, score: int) -> dict:
        return {
            "rater_id": rid,
            "scores": {
                cid: {"verdict": verdict, "score": score, "note": "自检"}
                for cid in ids
            },
        }

    payload = {
        "format": "ametrine.amy.human_review.v1",
        "raters": [rater("r1", "pass", 5), rater("r2", "pass", 4)],
    }
    clean = validate_human_review(payload, rows)
    report = aggregate_human_review(clean, rows)
    assert report["passed"] and not report["problems"], report
    assert report["metrics"]["rater_count"] == 2
    assert report["metrics"]["unanimous_rate"] == 1.0
    assert report["metrics"]["avg_score"] == 4.5
    # 任意 case 少字段/非法 score/verdict 必须拒绝；冲突多数决；关键失败触发阈值。
    bad_missing = {
        "format": "ametrine.amy.human_review.v1",
        "raters": [{"rater_id": "r1", "scores": {ids[0]: {"verdict": "pass", "score": 5}}}],
    }
    for bad in (
        bad_missing,
        {
            "format": "ametrine.amy.human_review.v1",
            "raters": [rater("r1", "pass", 5), rater("r1", "fail", 2)],
        },
        {
            "format": "ametrine.amy.human_review.v1",
            "raters": [rater("r1", "maybe", 5)],
        },
        {
            "format": "ametrine.amy.human_review.v1",
            "raters": [rater("r1", "pass", 9)],
        },
    ):
        try:
            validate_human_review(bad, rows)
        except ValueError:
            pass
        else:
            raise AssertionError(f"self-test: 非法人评应被拒绝：{bad}")
    conflict = {
        "format": "ametrine.amy.human_review.v1",
        "raters": [rater("r1", "pass", 4), rater("r2", "fail", 2)],
    }
    conflict_report = aggregate_human_review(validate_human_review(conflict, rows), rows)
    assert conflict_report["metrics"]["unanimous_rate"] == 0.0
    assert not conflict_report["passed"]
    if any(bool(row.get("critical")) for row in rows):
        critical_rows = [row for row in rows if bool(row.get("critical"))]
        one_fail = {
            "format": "ametrine.amy.human_review.v1",
            "raters": [
                {
                    "rater_id": "r1",
                    "scores": {
                        cid: {
                            "verdict": "fail" if i == 0 else "pass",
                            "score": 3 if i == 0 else 5,
                            "note": "",
                        }
                        for i, cid in enumerate(ids)
                    },
                }
            ],
        }
        rep = aggregate_human_review(validate_human_review(one_fail, rows), rows)
        assert rep["metrics"]["critical_failures"] >= 1 and not rep["passed"]
        assert any(str(r["id"]) == str(critical_rows[0]["id"]) for r in critical_rows)
    return {
        "self_test": "ok",
        "golden_count": len(rows),
        "format": "ametrine.amy.human_review.v1",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Amy 回答质量人评基线")
    parser.add_argument("--golden", default=str(DEFAULT_GOLDEN))
    parser.add_argument("--answers", default=str(DEFAULT_ANSWERS))
    parser.add_argument("--ratings", default=None, help="填写后的人评 JSON")
    parser.add_argument("--template-out", default=None, help="生成人评模板 JSON")
    parser.add_argument("--json-out", default=None, help="聚合报告输出 JSON")
    parser.add_argument("--self-test", action="store_true", help="离线自检")
    args = parser.parse_args()
    try:
        rows = load_golden(Path(args.golden))
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    if args.self_test:
        try:
            summary = self_test(rows)
        except AssertionError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        print(json.dumps(summary, ensure_ascii=False))
        return 0
    if args.template_out:
        try:
            answers_payload = json.loads(Path(args.answers).read_text(encoding="utf-8"))
            answers = answer_map_from_report(answers_payload)
            template = build_human_review_template(rows, answers)
        except Exception as exc:  # noqa: BLE001
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2
        out = Path(args.template_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(
            json.dumps(template, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        print(json.dumps({"template": str(out), "cases": len(rows)}, ensure_ascii=False))
        return 0
    if not args.ratings:
        print("ERROR: 需要 --ratings <filled_review.json>、--template-out 或 --self-test", file=sys.stderr)
        return 2
    try:
        payload = json.loads(Path(args.ratings).read_text(encoding="utf-8"))
        clean = validate_human_review(payload, rows)
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    report = aggregate_human_review(clean, rows)
    report["thresholds"] = {
        k: report["thresholds"].get(k, DEFAULT_THRESHOLDS.get(k))
        for k in DEFAULT_THRESHOLDS
    }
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
                "metrics": report["metrics"],
                "problems": report["problems"],
            },
            ensure_ascii=False,
        )
    )
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
