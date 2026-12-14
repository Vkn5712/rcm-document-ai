"""Keep protected health information (PHI) away from the language model.

Before any document text goes to an LLM, every patient identifier is replaced with a token such as
<PERSON_1> or <ID_2>, and the token-to-value map stays in this process. The model reads and returns
tokens; restore() puts the real values back after the response comes home.

What counts as an identifier here follows the HIPAA Safe Harbor list as it applies to a remittance:
names, all dates, and any member, claim or account number. Presidio (with spaCy) finds names in
text of any layout; pattern recognizers catch the IDs and dates, which do not need a model.
Amounts, procedure codes, reason codes and the provider's NPI are not about the patient and stay
in clear text, because the model needs them to do the work.

The test that matters is in rcm/evaluate_phi.py: across every test document, no known PHI value
may survive into the text the model would see.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

ENTITY_TOKEN = {
    "PERSON": "PERSON",
    "MEMBER_ID": "ID",
    "CLAIM_NUMBER": "ID",
    "ACCOUNT_NUMBER": "ID",
    "TRACE_NUMBER": "ID",
    "DATE": "DATE",
    "US_SSN": "ID",
    "PHONE_NUMBER": "PHONE",
    "EMAIL_ADDRESS": "EMAIL",
    "LOCATION": "LOCATION",
}
TOKEN_RE = re.compile(r"<(PERSON|ID|DATE|PHONE|EMAIL|LOCATION)_(\d+)>")

MONTHS = (
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?"
    r"|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
)
# Patterns for things no NER model is needed for. Scores are high: a match is an identifier.
PATTERNS: dict[str, list[tuple[str, str]]] = {
    "DATE": [
        ("mdy", r"\b\d{1,2}/\d{1,2}/\d{2,4}\b"),
        ("iso", r"\b\d{4}-\d{2}-\d{2}\b"),
        ("long", rf"\b{MONTHS}\.? \d{{1,2}},? \d{{4}}\b"),
    ],
    # Letters then digits (NWH123456789), or prefix-digits (LFM-12345): member and account numbers.
    # OCR often breaks a long number in two ("BPM9681 12954"), so one space inside is allowed.
    "MEMBER_ID": [("alnum", r"\b[A-Z]{2,4}\d{6,12}\b"), ("alnum_split", r"\b[A-Z]{2,4}\d{2,10} \d{2,10}\b")],
    "ACCOUNT_NUMBER": [("dash", r"\b[A-Z]{2,4}-\d{4,6}\b")],
    # Long digit runs: claim numbers and check/EFT traces. A 10-digit run next to "NPI" is the
    # provider's NPI, which is not patient data; the recognizer below skips those.
    "CLAIM_NUMBER": [("digits", r"\b\d{11,15}\b"), ("digits_split", r"\b(?=[\d ]{12,16}\b)\d{3,12} \d{3,12}\b")],
    "TRACE_NUMBER": [("eft", r"\bEFT ?\d{6,14}(?: \d{2,8})?\b")],
}
# Names printed after these labels are the patient's, whatever the NER model thinks of them.
NAME_LABELS = re.compile(
    r"(?:Patient|Member Name|SUBSCRIBER|our member|Patient Name|Insured|Subscriber Name)\s*:?\s+"
    r"((?:[A-Z][A-Za-z'\-]*,?[ \t]+){1,3}[A-Z][A-Za-z'\-]*)",
    re.M,
)


@dataclass
class Redaction:
    text: str
    mapping: dict[str, str] = field(default_factory=dict)  # token -> original value
    counts: dict[str, int] = field(default_factory=dict)  # entity type -> how many replaced


@lru_cache(maxsize=1)
def _analyzer():
    from presidio_analyzer import AnalyzerEngine, Pattern, PatternRecognizer, RecognizerRegistry
    from presidio_analyzer.nlp_engine import NlpEngineProvider

    nlp = NlpEngineProvider(
        nlp_configuration={
            "nlp_engine_name": "spacy",
            "models": [{"lang_code": "en", "model_name": "en_core_web_sm"}],
        }
    ).create_engine()
    registry = RecognizerRegistry()
    registry.load_predefined_recognizers(nlp_engine=nlp, languages=["en"])
    # Presidio's own DATE_TIME recognizer also tags durations and words like "today"; ours are exact.
    registry.remove_recognizer("DateRecognizer")
    for entity, pats in PATTERNS.items():
        registry.add_recognizer(
            PatternRecognizer(
                supported_entity=entity, name=f"{entity.lower()}_recognizer", patterns=[Pattern(name, regex, 0.9) for name, regex in pats]
            )
        )
    return AnalyzerEngine(registry=registry, nlp_engine=nlp, supported_languages=["en"])


def _labelled_names(text: str) -> list[tuple[int, int]]:
    spans = []
    for m in NAME_LABELS.finditer(text):
        name = m.group(1)
        # Stop at a following label on the same line ("Kathryn C Scott Member ID: ...").
        cut = re.search(r"\s(?:Member|ID|Identification|Claim|Account)\b", name)
        end = m.start(1) + (cut.start() if cut else len(name))
        spans.append((m.start(1), end))
    return spans


def deidentify(text: str) -> Redaction:
    results = _analyzer().analyze(
        text=text, language="en", entities=["PERSON", "US_SSN", "PHONE_NUMBER", "EMAIL_ADDRESS", *PATTERNS.keys()], score_threshold=0.5
    )
    spans: list[tuple[int, int, str]] = [(r.start, r.end, r.entity_type) for r in results]
    spans += [(s, e, "PERSON") for s, e in _labelled_names(text)]
    # The provider's NPI follows "NPI" or "Provider Identifier"; it is not patient data.
    npis = {m.span(1) for m in re.finditer(r"(?:NPI|Provider Identifier)\s*:?\s*(\d{10})", text)}
    spans = [s for s in spans if (s[0], s[1]) not in npis and s[2] in ENTITY_TOKEN]

    # Merge overlaps: the widest span wins, so "Kathryn C Scott" is one token, not three.
    spans.sort(key=lambda s: (s[0], -(s[1] - s[0])))
    merged: list[list] = []
    for s, e, kind in spans:
        if merged and s < merged[-1][1]:
            if e > merged[-1][1]:
                merged[-1][1] = e
            continue
        merged.append([s, e, kind])

    out, pos = [], 0
    by_value: dict[tuple[str, str], str] = {}
    red = Redaction(text="")
    for s, e, kind in merged:
        value = text[s:e]
        prefix = ENTITY_TOKEN[kind]
        key = (prefix, value)
        if key not in by_value:
            n = sum(1 for k in by_value if k[0] == prefix) + 1
            by_value[key] = f"<{prefix}_{n}>"
            red.mapping[by_value[key]] = value
        red.counts[kind] = red.counts.get(kind, 0) + 1
        out.append(text[pos:s])
        out.append(by_value[key])
        pos = e
    out.append(text[pos:])
    red.text = "".join(out)
    return red


def restore(value: Any, mapping: dict[str, str]) -> Any:
    """Put real values back into whatever the model returned (str, list, dict, nested)."""
    if isinstance(value, str):
        return TOKEN_RE.sub(lambda m: mapping.get(m.group(0), m.group(0)), value)
    if isinstance(value, list):
        return [restore(v, mapping) for v in value]
    if isinstance(value, dict):
        return {k: restore(v, mapping) for k, v in value.items()}
    return value
