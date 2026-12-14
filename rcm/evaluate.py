"""Measure extraction against the truth files before anything ships.

For each document: run the pipeline, compare every field with the truth, and note what happened.
The number that matters most is the silent error count: documents the pipeline accepted for
posting (no review) that still had a wrong field. A document sent to review with a wrong field is
the system working; a wrong one posted automatically is a billing error nobody looked at.

    python -m rcm.evaluate --split test --max-silent-errors 0 --min-field-accuracy 0.97 --json results/extraction.json
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

from rcm.models import HEADER_FIELDS, LINE_FIELDS, TOTAL_FIELDS
from rcm.pipeline import process


def _norm(field: str, v: Any) -> Any:
    if v is None or v == "":
        return None
    if isinstance(v, float) or field.startswith("total_") or field in ("billed", "allowed", "deductible", "coinsurance", "copay", "paid"):
        return round(float(v), 2)
    if field == "adjustment_codes":
        return sorted(v)
    if isinstance(v, str):
        s = " ".join(v.split()).casefold()
        if field in ("member_id", "claim_number", "patient_account", "check_number", "provider_npi"):
            s = s.replace(" ", "")
        return s
    return v


def compare(truth: dict, got: dict | None) -> list[str]:
    """Names of wrong fields (lines as lines[i].field). Missing extraction = every field wrong."""
    wrong = []
    got = got or {}
    for f in HEADER_FIELDS + TOTAL_FIELDS:
        if _norm(f, truth.get(f)) != _norm(f, got.get(f)):
            wrong.append(f)
    got_lines = got.get("lines") or []
    for i, tl in enumerate(truth["lines"]):
        gl = got_lines[i] if i < len(got_lines) else {}
        for f in LINE_FIELDS:
            if _norm(f, tl.get(f)) != _norm(f, gl.get(f)):
                wrong.append(f"lines[{i}].{f}")
    for i in range(len(truth["lines"]), len(got_lines)):
        wrong.append(f"lines[{i}] (extra line)")
    return wrong


def field_count(truth: dict) -> int:
    return len(HEADER_FIELDS) + len(TOTAL_FIELDS) + len(truth["lines"]) * len(LINE_FIELDS)


def run(split_dir: Path, use_llm: bool | None) -> dict:
    docs = []
    for truth_file in sorted(split_dir.glob("*.json")):
        truth = json.loads(truth_file.read_text())
        started = time.perf_counter()
        out = process(truth_file.with_suffix(".pdf").read_bytes(), use_llm=use_llm)
        wrong = compare(truth["eob"], out.eob)
        docs.append(
            {
                "doc_id": truth["doc_id"],
                "layout": truth["layout"],
                "scanned": truth["scanned"],
                "status": out.status,
                "method": out.method,
                "fields": field_count(truth["eob"]),
                "wrong": wrong,
                "issues": [i["rule"] for i in out.issues],
                "steps": out.steps,
                "ocr_confidence": out.ocr_confidence,
                "seconds": round(time.perf_counter() - started, 2),
                "llm_calls": out.llm_calls,
            }
        )
    return {"documents": docs, "summary": summarize(docs)}


def summarize(docs: list[dict]) -> dict:
    groups: dict[str, list[dict]] = defaultdict(list)
    for d in docs:
        groups[f"{d['layout']} ({'scanned' if d['scanned'] else 'digital'})"].append(d)
        groups["all"].append(d)
    out = {}
    for name, ds in groups.items():
        fields = sum(d["fields"] for d in ds)
        wrong = sum(min(len(d["wrong"]), d["fields"]) for d in ds)
        auto = [d for d in ds if d["status"] == "extracted"]
        out[name] = {
            "documents": len(ds),
            "field_accuracy": round(1 - wrong / fields, 4) if fields else None,
            "straight_through": len(auto),
            "by_rules": sum(d["method"] == "rules" for d in auto),
            "by_llm": sum(d["method"] == "llm" for d in auto),
            "to_review": len(ds) - len(auto),
            "review_with_errors": sum(1 for d in ds if d["status"] != "extracted" and d["wrong"]),
            "silent_errors": sum(1 for d in auto if d["wrong"]),
            "llm_calls": sum(len(d["llm_calls"]) for d in ds),
            "llm_cost_usd": round(sum(c["cost_usd"] for d in ds for c in d["llm_calls"]), 4),
            "seconds_p50": sorted(d["seconds"] for d in ds)[len(ds) // 2],
        }
    return out


def report(result: dict, split: str) -> str:
    s = result["summary"]
    lines = [
        f"### Extraction evaluation ({split} split)",
        "",
        "| Group | Docs | Field accuracy | Posted automatically (rules / LLM) | Sent to review | Silent errors | p50 s |",
        "|---|---|---|---|---|---|---|",
    ]
    for name in sorted(s, key=lambda n: (n == "all", n)):
        g = s[name]
        acc = f"{g['field_accuracy']:.1%}" if g["field_accuracy"] is not None else "-"
        lines.append(
            f"| {name} | {g['documents']} | {acc} | {g['straight_through']} ({g['by_rules']} / {g['by_llm']}) "
            f"| {g['to_review']} | {g['silent_errors']} | {g['seconds_p50']} |"
        )
    silent = [d for d in result["documents"] if d["status"] == "extracted" and d["wrong"]]
    if silent:
        lines += ["", "Posted automatically but wrong:"]
        lines += [f"- {d['doc_id']}: {', '.join(d['wrong'][:6])}" for d in silent]
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", default="data/generated")
    ap.add_argument("--split", default="test")
    ap.add_argument("--llm", choices=["auto", "on", "off"], default="auto", help="auto: use the LLM if ANTHROPIC_API_KEY is set")
    ap.add_argument("--max-silent-errors", type=int, default=None)
    ap.add_argument(
        "--min-field-accuracy",
        type=float,
        default=None,
        help="limit for the layouts the rules know (the held-out layout depends on the LLM)",
    )
    ap.add_argument("--json")
    args = ap.parse_args()
    use_llm = {"auto": None, "on": True, "off": False}[args.llm]
    result = run(Path(args.data) / args.split, use_llm)
    if args.json:
        Path(args.json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json).write_text(json.dumps(result, indent=2))
    print(report(result, args.split))

    failures = []
    total = result["summary"]["all"]
    if args.max_silent_errors is not None and total["silent_errors"] > args.max_silent_errors:
        failures.append(f"{total['silent_errors']} silent errors, the limit is {args.max_silent_errors}")
    if args.min_field_accuracy is not None:
        known = [d for d in result["documents"] if d["layout"] != "harbor"]
        acc = 1 - sum(min(len(d["wrong"]), d["fields"]) for d in known) / sum(d["fields"] for d in known)
        if acc < args.min_field_accuracy:
            failures.append(f"field accuracy on known layouts {acc:.2%} is under {args.min_field_accuracy:.0%}")
    if failures:
        print("\nFAILED: " + "; ".join(failures))
        sys.exit(1)


if __name__ == "__main__":
    main()
