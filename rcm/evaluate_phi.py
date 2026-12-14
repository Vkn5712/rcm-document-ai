"""Does any PHI survive de-identification? Checked on every document of a split.

For each document the known PHI values (from its truth file) are looked for in the redacted text
that would go to the model: the patient's first and last name, member ID, account number, claim
number and every service date, in each format the layouts print it. OCR can misspell a name, so
names are matched loosely (a word at least 85% similar counts as a leak), IDs exactly and loosely.

    python -m rcm.evaluate_phi --split test --max-leaks 0
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date
from pathlib import Path

from rapidfuzz import fuzz

from rcm import phi
from rcm.textract import pdf_text


def phi_values(eob: dict) -> list[tuple[str, str]]:
    first, _, last = eob["patient_name"].split(" ")
    values = [
        ("first_name", first),
        ("last_name", last),
        ("member_id", eob["member_id"]),
        ("patient_account", eob["patient_account"]),
        ("claim_number", eob["claim_number"]),
    ]
    for ln in eob["lines"]:
        d = date.fromisoformat(ln["date_of_service"])
        for fmt in ("%m/%d/%Y", "%Y-%m-%d", "%m/%d/%y", "%b %d, %Y"):
            values.append(("date_of_service", d.strftime(fmt)))
    return values


def leaks(redacted: str, values: list[tuple[str, str]]) -> list[tuple[str, str]]:
    words = re.findall(r"[A-Za-z0-9'\-/]+", redacted)
    found = []
    for kind, value in values:
        if kind.endswith("name"):
            if len(value) <= 3:
                hit = any(w.lower() == value.lower() for w in words)
            else:
                hit = any(fuzz.ratio(w.lower(), value.lower()) >= 85 for w in words)
        elif kind == "date_of_service":
            hit = value in redacted
        else:
            compact = redacted.replace(" ", "")
            hit = value in compact or any(len(w) >= 6 and fuzz.ratio(w, value) >= 90 for w in words)
        if hit:
            found.append((kind, value))
    return found


def run(split_dir: Path) -> dict:
    per_doc, total_values, total_leaks = [], 0, 0
    for truth_file in sorted(split_dir.glob("*.json")):
        truth = json.loads(truth_file.read_text())
        text = pdf_text(truth_file.with_suffix(".pdf").read_bytes()).text
        red = phi.deidentify(text)
        values = phi_values(truth["eob"])
        found = leaks(red.text, values)
        total_values += len({v for _, v in values})
        total_leaks += len(found)
        per_doc.append({"doc_id": truth["doc_id"], "leaks": found, "replaced": red.counts})
    return {
        "documents": len(per_doc),
        "phi_values_checked": total_values,
        "leaks": total_leaks,
        "leaky_documents": [d for d in per_doc if d["leaks"]],
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", default="data/generated")
    ap.add_argument("--split", default="test")
    ap.add_argument("--max-leaks", type=int, default=0)
    ap.add_argument("--json", help="also write the full result here")
    args = ap.parse_args()
    result = run(Path(args.data) / args.split)
    if args.json:
        Path(args.json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json).write_text(json.dumps(result, indent=2))
    print(f"### PHI leak check ({args.split} split)\n")
    print(
        f"{result['documents']} documents, {result['phi_values_checked']} PHI values looked for, "
        f"**{result['leaks']} found in text bound for the model**\n"
    )
    for d in result["leaky_documents"]:
        print(f"- {d['doc_id']}: {d['leaks']}")
    if result["leaks"] > args.max_leaks:
        print(f"\nFAILED: {result['leaks']} leaks, the limit is {args.max_leaks}")
        sys.exit(1)


if __name__ == "__main__":
    main()
