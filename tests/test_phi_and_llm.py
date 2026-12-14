from __future__ import annotations

import json

import pytest
from conftest import make

from rcm import llm, phi
from rcm.pipeline import process
from rcm.synth import render_pdf
from rcm.textract import pdf_text


def identifiers(eob) -> list[str]:
    first, _, last = eob.patient_name.split(" ")
    return [
        first,
        last,
        eob.member_id,
        eob.patient_account,
        eob.claim_number,
        *{ln.date_of_service.strftime("%b %d, %Y") for ln in eob.lines},
    ]


@pytest.mark.parametrize("layout", ["northwind", "bluepeak", "cedar", "harbor"])
def test_deidentify_removes_patient_identifiers_and_keeps_billing_facts(layout):
    eob = make(layout, 11)
    text = pdf_text(render_pdf(eob, layout)).text
    red = phi.deidentify(text)
    for value in [eob.member_id, eob.patient_account, eob.claim_number, eob.patient_name.split()[-1]]:
        assert value.lower() not in red.text.lower(), value
    assert eob.provider_npi in red.text  # the provider's NPI is not patient data
    assert eob.lines[0].cpt in red.text
    assert f"{eob.lines[0].billed:,.2f}" in red.text


def test_tokens_are_consistent_and_restore_round_trips():
    text = "Patient: Ana B Cruz  Member ID: NWH123456789\nAgain: NWH123456789 on 03/14/2026"
    red = phi.deidentify(text)
    assert red.text.count("<ID_1>") == 2
    restored = phi.restore({"id": "<ID_1>", "when": ["<DATE_1>"], "n": 3}, red.mapping)
    assert restored == {"id": "NWH123456789", "when": ["03/14/2026"], "n": 3}


def test_llm_sees_tokens_not_phi_and_values_come_back(mock_llm):
    eob = make("harbor", 12)
    got, record = llm.extract(pdf_text(render_pdf(eob, "harbor")).text)
    assert got.patient_name == eob.patient_name
    assert got.member_id == eob.member_id
    assert got.lines[0].date_of_service == eob.lines[0].date_of_service
    assert record.outcome == "ok" and record.phi_tokens >= 5 and record.cost_usd > 0

    [req] = mock_llm()
    sent = json.dumps(req["body"])
    for value in identifiers(eob):
        assert value not in sent, f"{value} was sent to the model"
    assert req["body"]["output_config"]["format"]["type"] == "json_schema"
    assert "server-side-fallback-2026-07-01" in req["headers"]["anthropic-beta"]


def test_rate_limit_is_retried_by_the_sdk(mock_llm, monkeypatch):
    monkeypatch.setenv("MOCK_MODE", "rate_limit_once")
    eob = make("harbor", 13)
    got, _ = llm.extract(pdf_text(render_pdf(eob, "harbor")).text)
    assert got.claim_number == eob.claim_number
    assert len(mock_llm()) == 2


@pytest.mark.parametrize("mode,outcome", [("refusal", "refusal"), ("garbage", "invalid_output")])
def test_refusal_and_bad_output_are_failures_with_a_record(mock_llm, monkeypatch, mode, outcome):
    monkeypatch.setenv("MOCK_MODE", mode)
    with pytest.raises(llm.LLMFailed) as exc:
        llm.extract(pdf_text(render_pdf(make("harbor", 14), "harbor")).text)
    assert exc.value.record.outcome == outcome


def test_unreachable_llm_is_a_transient_error(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://127.0.0.1:9")
    monkeypatch.setattr(llm, "_client", lambda: __import__("anthropic").Anthropic(max_retries=0, timeout=2))
    with pytest.raises(llm.LLMTransientError):
        llm.extract("Harbor Point Health")


def test_llm_schema_has_no_date_format_so_tokens_fit():
    assert '"format": "date"' not in json.dumps(llm.llm_schema())


# ---- the pipeline's decisions


def test_known_layout_is_posted_by_rules(eob_pdf):
    _, pdf = eob_pdf("northwind")
    out = process(pdf, use_llm=False)
    assert (out.status, out.method) == ("extracted", "rules")


def test_unknown_layout_without_llm_goes_to_review(eob_pdf):
    _, pdf = eob_pdf("harbor")
    out = process(pdf, use_llm=False)
    assert out.status == "needs_review" and out.method is None
    assert "llm: not configured, sending to review" in out.steps


def test_unknown_layout_with_llm_is_posted_after_validation(eob_pdf, mock_llm):
    eob, pdf = eob_pdf("harbor", 21)
    out = process(pdf, use_llm=True)
    assert (out.status, out.method) == ("extracted", "llm")
    assert out.eob["claim_number"] == eob.claim_number
    assert len(out.llm_calls) == 1


def test_a_document_whose_numbers_do_not_add_up_is_never_posted(eob_pdf, mock_llm):
    eob = make("bluepeak", 22)
    eob.total_paid += 50  # the payer's own total disagrees with its lines
    _, pdf = eob_pdf("bluepeak", eob=eob)
    out = process(pdf, use_llm=True)
    assert out.status == "needs_review"
    assert any(i["rule"] == "totals_match" for i in out.issues)
