"""Extraction eval harness — the CI gate.

Scores the extraction engine field-by-field against eval/gold.py.
Exit code 1 if overall field accuracy < threshold (default 0.90), so CI
fails on extraction regressions exactly like a failing unit test.

Usage: python -m eval.run_eval [--threshold 0.90] [--json report.json]
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from eval.gold import GOLD  # noqa: E402
from extraction.parser import extract_invoice  # noqa: E402


def run(extract_fn=extract_invoice) -> dict:
    per_field: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    failures = []
    for case in GOLD:
        got = extract_fn(case["text"])
        for field, expected in case["expected"].items():
            per_field[field][1] += 1
            if got.get(field) == expected:
                per_field[field][0] += 1
            else:
                failures.append({"case": case["id"], "field": field,
                                 "expected": expected,
                                 "got": got.get(field)})
    total = sum(v[1] for v in per_field.values())
    correct = sum(v[0] for v in per_field.values())
    return {
        "cases": len(GOLD),
        "fields_scored": total,
        "fields_correct": correct,
        "overall_accuracy": round(correct / total, 4) if total else 0.0,
        "per_field": {k: {"correct": v[0], "total": v[1],
                          "accuracy": round(v[0] / v[1], 4)}
                      for k, v in sorted(per_field.items())},
        "failures": failures,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--threshold", type=float, default=0.90)
    ap.add_argument("--json", type=Path)
    args = ap.parse_args()
    report = run()
    print(f"Eval: {report['cases']} gold invoices, "
          f"{report['fields_scored']} fields scored")
    for field, stats in report["per_field"].items():
        print(f"  {field:<16} {stats['correct']}/{stats['total']} "
              f"= {stats['accuracy']:.1%}")
    print(f"Overall field accuracy: {report['overall_accuracy']:.2%} "
          f"(gate: {args.threshold:.0%})")
    for failure in report["failures"]:
        print(f"  FAIL {failure['case']}.{failure['field']}: "
              f"expected {failure['expected']!r}, got {failure['got']!r}")
    if args.json:
        args.json.write_text(json.dumps(report, indent=2))
    if report["overall_accuracy"] < args.threshold:
        print("EVAL GATE FAILED")
        return 1
    print("EVAL GATE PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
