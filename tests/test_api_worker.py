"""API, Celery tasks (run inline) and the audit trail, against a real PostgreSQL."""

from __future__ import annotations

import csv
import io

import pytest
from celery.exceptions import Retry
from conftest import make

from rcm import db, worker
from rcm.synth import render_pdf


def upload(api, layout: str, seed: int, eob=None):
    eob = eob or make(layout, seed)
    r = api.post("/documents", files={"file": (f"{layout}-{seed}.pdf", render_pdf(eob, layout), "application/pdf")})
    return eob, r


def test_auth_is_required(api):
    assert api.get("/documents", headers={"X-API-Key": "wrong"}).status_code == 401
    assert api.get("/health", headers={"X-API-Key": "wrong"}).status_code == 200


def test_upload_is_processed_and_posted(api):
    eob, r = upload(api, "northwind", 31)
    assert r.status_code == 202
    doc = api.get(f"/documents/{r.json()['id']}").json()
    assert (doc["status"], doc["method"]) == ("extracted", "rules")
    assert doc["extraction"]["claim_number"] == eob.claim_number


def test_same_file_twice_is_one_document(api):
    _, first = upload(api, "cedar", 32)
    _, again = upload(api, "cedar", 32)
    assert again.json()["duplicate"] is True and again.json()["id"] == first.json()["id"]


def test_only_pdfs_are_accepted(api):
    r = api.post("/documents", files={"file": ("x.pdf", b"MZ\x90 not a pdf", "application/pdf")})
    assert r.status_code == 415


def test_review_flow_with_corrections_and_audit(api, database):
    eob, r = upload(api, "harbor", 33)  # no LLM configured: goes to review
    doc_id = r.json()["id"]
    doc = api.get(f"/documents/{doc_id}").json()
    assert doc["status"] == "needs_review"

    wrong = eob.model_dump(mode="json")
    wrong["total_paid"] += 1
    bad = api.put(f"/documents/{doc_id}/review", json={"eob": wrong})
    assert bad.status_code == 422 and bad.json()["detail"]["issues"][0]["rule"] == "totals_match"

    ok = api.put(f"/documents/{doc_id}/review", json={"eob": eob.model_dump(mode="json"), "note": "keyed from PDF"})
    assert ok.status_code == 200
    assert (ok.json()["status"], ok.json()["method"]) == ("approved", "human")

    events = [r["event"] for r in database.execute("SELECT event FROM audit_log WHERE document_id = %s ORDER BY id", (doc_id,))]
    assert events[:2] == ["uploaded", "processed"]
    assert "viewed" in events and events[-1] == "reviewed_and_approved"
    assert {r["actor"] for r in database.execute("SELECT actor FROM audit_log WHERE document_id = %s", (doc_id,))} == {"tester", "worker"}


def test_export_has_one_row_per_approved_line(api):
    eob, r = upload(api, "bluepeak", 34)
    api.post(f"/documents/{r.json()['id']}/approve").raise_for_status()
    rows = list(csv.DictReader(io.StringIO(api.get("/export/remittance.csv").text)))
    assert len(rows) == len(eob.lines)
    assert rows[0]["claim_number"] == eob.claim_number


def test_stuck_documents_are_requeued(api, database):
    _, r = upload(api, "cedar", 35)
    doc_id = r.json()["id"]
    database.execute("UPDATE documents SET status = 'processing', updated_at = now() - interval '1 hour' WHERE id = %s", (doc_id,))
    assert worker.requeue_stuck() == 1
    assert db.get_document(database, doc_id)["status"] == "extracted"


def test_files_are_deleted_after_retention_but_data_stays(api, database):
    _, r = upload(api, "northwind", 36)
    doc_id = r.json()["id"]
    api.post(f"/documents/{doc_id}/approve").raise_for_status()
    database.execute("UPDATE documents SET updated_at = now() - interval '40 days' WHERE id = %s", (doc_id,))
    assert worker.purge_files() == 1
    assert api.get(f"/documents/{doc_id}/file").status_code == 410
    assert api.get(f"/documents/{doc_id}").json()["extraction"] is not None


def test_llm_outage_retries_then_parks_for_review(api, database, monkeypatch):
    """Each attempt is run by hand (eager Celery would raise Retry at the caller): attempts before
    the last put the document back in the queue; the last one parks it for review."""
    from rcm import llm

    _, r = upload(api, "harbor", 37)
    doc_id = r.json()["id"]
    calls = {"n": 0}

    def down(*a, **k):
        calls["n"] += 1
        raise llm.LLMTransientError("HTTP 529")

    monkeypatch.setattr(llm, "configured", lambda: True)
    monkeypatch.setattr(llm, "extract", down)
    database.execute("UPDATE documents SET status = 'queued' WHERE id = %s", (doc_id,))
    for attempt in range(worker.MAX_RETRIES):
        with pytest.raises(Retry):
            worker.process_document.apply(args=[doc_id], retries=attempt)
        assert db.get_document(database, doc_id)["status"] == "queued"
    worker.process_document.apply(args=[doc_id], retries=worker.MAX_RETRIES)
    doc = api.get(f"/documents/{doc_id}").json()
    assert calls["n"] == worker.MAX_RETRIES + 1
    assert doc["status"] == "needs_review"
    assert any("still unavailable" in s for s in doc["steps"])


def test_policy_question_without_llm_returns_sources(api):
    res = api.post("/ask", json={"question": "How long do we have to appeal a Northwind denial?"}).json()
    assert res["abstained"] is False
    assert res["sources"][0]["doc"] == "northwind-provider-manual"


def test_out_of_scope_question_is_refused(api):
    res = api.post("/ask", json={"question": "What is the dress code for the office?"}).json()
    assert res["abstained"] is True and res["sources"] == []
