"""Claude as the fallback extractor, for layouts the rules do not know or could not read cleanly.

Only de-identified text is sent (rcm/phi.py). The response is constrained to a JSON schema, then
the tokens are swapped back for real values here, and the result goes through the same business
rules as a rules extraction. Each call is recorded with its tokens, cost, latency and outcome.

Configuration (environment):
    ANTHROPIC_API_KEY      turns the LLM step on; without it documents the rules cannot read go to review
    ANTHROPIC_BASE_URL     the SDK reads this; tests point it at tests/mock_anthropic.py
    LLM_MODEL              default claude-opus-5-5
    LLM_EFFORT             default low (extraction is reading, not reasoning)
"""

from __future__ import annotations

import copy
import json
import os
import re
import time
from dataclasses import asdict, dataclass
from typing import Any

from rcm import phi
from rcm.extract_rules import parse_date
from rcm.models import EOB

DEFAULT_MODEL = "claude-opus-5-5"
# USD per million tokens (input, output). Check current pricing before relying on the cost figures.
PRICES = {"claude-opus-5-5": (4.00, 20.00), "claude-sonnet-5-5": (2.00, 10.00), "claude-haiku-5-5": (0.10, 0.50)}

SYSTEM = """You extract data from health insurance remittance documents (EOBs) for a medical billing team.

The text has been de-identified: patient names, dates and ID numbers are replaced with tokens like
<PERSON_1>, <DATE_2> or <ID_3>. Copy a token exactly when it stands where a value belongs; never
invent a value behind a token.

Rules:
- Read only what the document says. If a value is not printed, use an empty string (or 0 for an amount), never a guess.
- Amounts are plain numbers without $ or commas.
- One service line per procedure row, in the order printed.
- adjustment_codes are group-reason pairs like CO-45, PR-1, PR-2, PR-3, CO-197.
- patient_name is the patient/member/subscriber, not the provider.
- provider_npi is the 10-digit National Provider Identifier."""


class LLMNotConfigured(RuntimeError):
    pass


class LLMTransientError(RuntimeError):
    """Worth retrying later: rate limited, overloaded, or the network failed."""


class LLMFailed(RuntimeError):
    """Not worth retrying: refusal, truncated output, or output that is not a valid EOB."""

    def __init__(self, message: str, record: CallRecord | None = None):
        super().__init__(message)
        self.record = record


@dataclass
class CallRecord:
    model: str
    input_tokens: int
    output_tokens: int
    latency_ms: int
    cost_usd: float
    outcome: str  # ok | refusal | max_tokens | invalid_output
    request_id: str | None
    phi_tokens: int  # how many identifiers were replaced before sending

    def to_dict(self) -> dict:
        return asdict(self)


def configured() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY"))


def llm_schema() -> dict:
    """The EOB schema, with dates loosened to strings: the model returns <DATE_n> tokens for them."""
    schema = copy.deepcopy(EOB.model_json_schema())

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for key in ("title", "default"):
                node.pop(key, None)
            if node.get("format") == "date":
                node.pop("format")
                node["description"] = "the date as printed, or its <DATE_n> token"
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(schema)
    return schema


def _client():
    import anthropic

    return anthropic.Anthropic(timeout=60.0, max_retries=2)


def _normalize(data: dict) -> dict:
    """Restored values come back as printed; turn them into what EOB expects."""

    def to_iso(v: Any) -> Any:
        if isinstance(v, str):
            try:
                return parse_date(re.sub(r"\s+", " ", v)).isoformat()
            except ValueError:
                return v
        return v

    data["payment_date"] = to_iso(data.get("payment_date"))
    for ln in data.get("lines", []):
        ln["date_of_service"] = to_iso(ln.get("date_of_service"))
        if ln.get("modifier") in ("", None):
            ln["modifier"] = None
    name = data.get("patient_name") or ""
    if "," in name:
        last, rest = name.split(",", 1)
        data["patient_name"] = f"{rest.strip()} {last.strip()}".title()
    for key in ("member_id", "claim_number", "patient_account", "check_number"):
        if isinstance(data.get(key), str):
            data[key] = data[key].replace(" ", "")
    return data


def extract(text: str, model: str | None = None) -> tuple[EOB, CallRecord]:
    if not configured():
        raise LLMNotConfigured("ANTHROPIC_API_KEY is not set")
    import anthropic

    model = model or os.environ.get("LLM_MODEL", DEFAULT_MODEL)
    red = phi.deidentify(text)
    started = time.perf_counter()
    try:
        response = _client().beta.messages.create(
            model=model,
            max_tokens=8000,
            system=SYSTEM,
            messages=[{"role": "user", "content": f"<document>\n{red.text}\n</document>"}],
            output_config={"effort": os.environ.get("LLM_EFFORT", "low"), "format": {"type": "json_schema", "schema": llm_schema()}},
            # If a safety classifier declines, the API re-runs the request on a fallback model.
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
    except (anthropic.RateLimitError, anthropic.APIConnectionError, anthropic.InternalServerError) as exc:
        raise LLMTransientError(f"{type(exc).__name__}: {exc}") from exc
    except anthropic.APIStatusError as exc:
        if exc.status_code in (408, 409, 429, 529) or exc.status_code >= 500:
            raise LLMTransientError(f"HTTP {exc.status_code}") from exc
        raise LLMFailed(f"HTTP {exc.status_code}: {exc.message}") from exc
    latency_ms = int((time.perf_counter() - started) * 1000)

    price_in, price_out = PRICES.get(response.model, PRICES.get(model, (0.0, 0.0)))
    usage = response.usage
    record = CallRecord(
        model=response.model,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        latency_ms=latency_ms,
        cost_usd=round((usage.input_tokens * price_in + usage.output_tokens * price_out) / 1e6, 6),
        outcome="ok",
        request_id=getattr(response, "_request_id", None),
        phi_tokens=len(red.mapping),
    )

    if response.stop_reason in ("refusal", "max_tokens"):
        record.outcome = response.stop_reason
        raise LLMFailed(response.stop_reason, record)
    body = next((b.text for b in response.content if b.type == "text"), "")
    try:
        data = _normalize(phi.restore(json.loads(body), red.mapping))
        return EOB.model_validate(data), record
    except (json.JSONDecodeError, ValueError) as exc:
        record.outcome = "invalid_output"
        raise LLMFailed(f"invalid output: {exc}", record) from exc
