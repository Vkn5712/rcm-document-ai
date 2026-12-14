"""Measure the policy assistant before it ships: retrieval accuracy per chunking strategy, and
whether it refuses questions the library cannot answer.

Each answerable question in data/kb_questions.jsonl names a passage of evidence; a retrieved
chunk is a hit when it contains that passage. Unanswerable questions (outside the library) should
be refused. The refusal threshold is chosen on the dev questions and reported on the test ones.

    python -m rcm.evaluate_rag --split test                     retrieval and refusal (no LLM needed)
    python -m rcm.evaluate_rag --split test --answers           also grade Claude's answers (needs a key)
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from rcm import db, kb

QUESTIONS = Path(__file__).resolve().parent.parent / "data" / "kb_questions.jsonl"


def load(split: str) -> list[dict]:
    qs = [json.loads(line) for line in QUESTIONS.read_text().splitlines() if line.strip()]
    return [q for q in qs if q["split"] == split]


def _hit(evidence: str, content: str) -> bool:
    return " ".join(evidence.split()) in " ".join(content.split())


def retrieval(conn, questions: list[dict], strategy: str, mode: str, k: int = 5) -> dict:
    answerable = [q for q in questions if q.get("answerable", True)]
    ranks, best_sims, context = [], {"answerable": [], "unanswerable": []}, []
    for q in questions:
        hits = kb.search(conn, q["q"], strategy=strategy, k=k, mode=mode)
        best = max((h.similarity for h in hits), default=0.0)
        context.append(sum(len(h.content) for h in hits))
        if q.get("answerable", True):
            best_sims["answerable"].append(best)
            rank = next((i + 1 for i, h in enumerate(hits) if _hit(q["evidence"], h.content)), None)
            ranks.append(rank)
        else:
            best_sims["unanswerable"].append(best)
    n = len(answerable)
    return {
        "strategy": strategy,
        "mode": mode,
        "questions": n,
        "hit@1": round(sum(r == 1 for r in ranks) / n, 3),
        "hit@3": round(sum(r is not None and r <= 3 for r in ranks) / n, 3),
        "hit@5": round(sum(r is not None for r in ranks) / n, 3),
        "mrr": round(sum(1 / r for r in ranks if r) / n, 3),
        "context_chars": int(sum(context) / len(context)),  # text the model would read per question
        "best_similarity": best_sims,
    }


def refusal(best_sims: dict, threshold: float) -> dict:
    a, u = best_sims["answerable"], best_sims["unanswerable"]
    return {
        "threshold": threshold,
        "answerable_refused": sum(s < threshold for s in a),
        "answerable": len(a),
        "unanswerable_refused": sum(s < threshold for s in u),
        "unanswerable": len(u),
    }


def grade_answers(conn, questions: list[dict]) -> dict:
    """With an LLM configured: an answerable question passes when the answer is not a refusal and
    cites a source containing the evidence; an unanswerable one passes when it is refused."""
    passed, cost, rows = 0, 0.0, []
    for q in questions:
        res = kb.answer(conn, q["q"])
        cost += (res.get("llm_call") or {}).get("cost_usd", 0.0)
        if q.get("answerable", True):
            cited = [s for s in res["sources"] if f"[{s['n']}]" in (res["answer"] or "")]
            ok = not res["abstained"] and any(_hit(q["evidence"], s["excerpt"]) for s in cited)
        else:
            ok = res["abstained"]
        passed += ok
        rows.append({"q": q["q"], "ok": ok, "answer": res["answer"]})
    return {"passed": passed, "questions": len(questions), "cost_usd": round(cost, 4), "rows": rows}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--split", default="test")
    ap.add_argument("--answers", action="store_true")
    ap.add_argument("--min-hit5", type=float, help="fail if the default strategy's hit@5 is lower")
    ap.add_argument("--json")
    args = ap.parse_args()
    conn = db.connect()
    questions = load(args.split)

    results = [retrieval(conn, questions, s, m) for s in kb.STRATEGIES for m in ("vector", "hybrid")]
    print(f"### Retrieval evaluation ({args.split} split, {results[0]['questions']} answerable questions)\n")
    print("| Chunking | Search | Hit@1 | Hit@3 | Hit@5 | MRR | Context sent to the model (chars) |\n|---|---|---|---|---|---|---|")
    for r in results:
        print(
            f"| {r['strategy']} | {r['mode']} | {r['hit@1']:.0%} | {r['hit@3']:.0%} | {r['hit@5']:.0%} | {r['mrr']:.2f} "
            f"| {r['context_chars']:,} |"
        )

    default = next(r for r in results if r["strategy"] == kb.DEFAULT_STRATEGY and r["mode"] == "hybrid")
    print(f"\n### Refusals ({kb.DEFAULT_STRATEGY} chunks, hybrid search)\n")
    print("| Similarity threshold | Answerable questions refused | Unanswerable questions refused |\n|---|---|---|")
    for t in (0.55, 0.58, 0.60, 0.62, 0.64, 0.66, 0.68):
        r = refusal(default["best_similarity"], t)
        mark = " (in use)" if abs(t - kb.MIN_SIMILARITY) < 1e-9 else ""
        print(f"| {t:.2f}{mark} | {r['answerable_refused']} of {r['answerable']} | {r['unanswerable_refused']} of {r['unanswerable']} |")

    out = {"retrieval": results, "refusal": refusal(default["best_similarity"], kb.MIN_SIMILARITY)}
    if args.answers:
        graded = grade_answers(conn, questions)
        out["answers"] = graded
        print(f"\n### Answers graded: {graded['passed']} of {graded['questions']} passed (cost ${graded['cost_usd']})")
    if args.json:
        Path(args.json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json).write_text(json.dumps(out, indent=2))
    if args.min_hit5 is not None and default["hit@5"] < args.min_hit5:
        print(f"\nFAILED: hit@5 {default['hit@5']:.0%} is under {args.min_hit5:.0%}")
        sys.exit(1)


if __name__ == "__main__":
    main()
