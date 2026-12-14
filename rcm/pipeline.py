"""One document in, one decision out: post it automatically, or send it to a person.

    text (text layer or OCR)
      -> rules for a known layout -> business rules pass?  -> extracted (method: rules)
      -> otherwise, if an LLM is configured:
         de-identified text -> Claude -> business rules pass? -> extracted (method: llm)
      -> otherwise -> needs_review, with the best draft and the reasons

Nothing is posted that failed a business rule, and a low-confidence OCR read always gets a look.
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from rcm import llm
from rcm.extract_rules import RulesFailed
from rcm.extract_rules import extract as rules_extract
from rcm.textract import pdf_text
from rcm.validate import Issue, validate

OCR_MIN_CONFIDENCE = 80.0
Status = Literal["extracted", "needs_review"]


@dataclass
class Outcome:
    status: Status
    method: str | None  # rules | llm | None
    layout: str | None
    text_source: str  # text_layer | ocr
    ocr_confidence: float | None
    eob: dict[str, Any] | None  # the extraction (accepted, or the draft a reviewer starts from)
    issues: list[dict] = field(default_factory=list)
    steps: list[str] = field(default_factory=list)
    llm_calls: list[dict] = field(default_factory=list)
    seconds: float = 0.0

    def to_dict(self) -> dict:
        return asdict(self)


def process(pdf: bytes, use_llm: bool | None = None) -> Outcome:
    """Raises llm.LLMTransientError when the model was needed but is temporarily unavailable,
    so the caller (a Celery task) can retry later instead of parking the document."""
    started = time.perf_counter()
    use_llm = llm.configured() if use_llm is None else use_llm
    page = pdf_text(pdf)
    out = Outcome(status="needs_review", method=None, layout=None, text_source=page.source, ocr_confidence=page.ocr_confidence, eob=None)
    low_ocr = page.ocr_confidence is not None and page.ocr_confidence < OCR_MIN_CONFIDENCE
    ocr_issue = Issue("document", "ocr_low_confidence", f"OCR confidence {page.ocr_confidence} is under {OCR_MIN_CONFIDENCE}").to_dict()

    rules_issues: list[dict] = []
    try:
        layout, eob = rules_extract(page.text)
        out.layout = layout
        if eob is None:
            out.steps.append("rules: no rules for this layout")
            rules_issues = [Issue("document", "layout_unknown", "no extraction rules for this payer's layout").to_dict()]
        else:
            rules_issues = [i.to_dict() for i in validate(eob)]
            out.eob = eob.model_dump(mode="json")
            if not rules_issues and not low_ocr:
                out.status, out.method = "extracted", "rules"
                out.steps.append("rules: extracted and passed every business rule")
                out.seconds = round(time.perf_counter() - started, 2)
                return out
            out.steps.append(f"rules: {len(rules_issues)} business rule failures")
    except RulesFailed as exc:
        out.layout = exc.layout
        out.steps.append(f"rules: could not read the document ({exc.reason})")
        rules_issues = [Issue("document", "rules_incomplete", exc.reason).to_dict()]

    if use_llm:
        try:
            eob, record = llm.extract(page.text)
            out.llm_calls.append(record.to_dict())
            llm_issues = [i.to_dict() for i in validate(eob)]
            if not llm_issues and not low_ocr:
                out.status, out.method, out.eob, out.issues = "extracted", "llm", eob.model_dump(mode="json"), []
                out.steps.append("llm: extracted and passed every business rule")
                out.seconds = round(time.perf_counter() - started, 2)
                return out
            out.steps.append(f"llm: {len(llm_issues)} business rule failures")
            if out.eob is None or len(llm_issues) < len(rules_issues):
                out.eob, rules_issues = eob.model_dump(mode="json"), llm_issues
        except llm.LLMFailed as exc:
            if exc.record:
                out.llm_calls.append(exc.record.to_dict())
            out.steps.append(f"llm: failed ({exc})")
    else:
        out.steps.append("llm: not configured, sending to review")

    out.issues = rules_issues + ([ocr_issue] if low_ocr else [])
    out.seconds = round(time.perf_counter() - started, 2)
    return out
