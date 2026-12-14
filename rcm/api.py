"""REST API for the review UI, n8n workflows and the MCP server.

Every route except /health needs the X-API-Key header. X-User names the person acting, for the
audit log (in production this would come from single sign-on, not a header).
"""

from __future__ import annotations

import csv
import hashlib
import io
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, File, Header, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse, Response
from pydantic import BaseModel, ValidationError

from rcm import db, kb
from rcm.models import EOB
from rcm.validate import validate
from rcm.worker import UPLOAD_DIR, process_document

MAX_UPLOAD_BYTES = 10 * 1024 * 1024
Status = Literal["queued", "processing", "extracted", "needs_review", "approved", "failed"]


@asynccontextmanager
async def lifespan(_: FastAPI):
    c = db.connect()
    db.migrate(c)
    c.close()
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    yield


app = FastAPI(
    title="RCM document AI",
    version="1.0.0",
    lifespan=lifespan,
    description="EOB extraction with PHI-safe LLM fallback, review queue and a policy assistant.",
)


def conn():
    c = db.connect()
    try:
        yield c
    finally:
        c.close()


def user(x_api_key: str | None = Header(default=None), x_user: str | None = Header(default=None)) -> str:
    expected = os.environ.get("API_KEY")
    if expected and x_api_key != expected:
        raise HTTPException(401, "missing or wrong X-API-Key")
    return x_user or "api"


@app.get("/health")
def health(c=Depends(conn)) -> dict:
    c.execute("SELECT 1")
    return {"ok": True}


def summary(row: dict) -> dict:
    """List view: enough to triage, without the full extraction."""
    e = row.get("extraction") or {}
    return {
        "id": str(row["id"]),
        "filename": row["filename"],
        "status": row["status"],
        "method": row["method"],
        "layout": row["layout"],
        "payer": e.get("payer_name"),
        "total_paid": e.get("total_paid"),
        "issues": len(row["issues"] or []),
        "created_at": str(row["created_at"]),
        "updated_at": str(row["updated_at"]),
    }


@app.post("/documents", status_code=202)
async def upload(file: UploadFile = File(...), actor: str = Depends(user), c=Depends(conn)) -> dict:
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "file is over 10 MB")
    if not data.startswith(b"%PDF-"):
        raise HTTPException(415, "only PDF files are accepted")
    sha = hashlib.sha256(data).hexdigest()
    existing = c.execute("SELECT * FROM documents WHERE sha256 = %s", (sha,)).fetchone()
    if existing:
        return {**summary(existing), "duplicate": True}
    (UPLOAD_DIR / f"{sha}.pdf").write_bytes(data)
    row = c.execute(
        "INSERT INTO documents (filename, sha256, status) VALUES (%s, %s, 'queued') RETURNING *",
        (Path(file.filename or "upload.pdf").name, sha),
    ).fetchone()
    db.audit(c, row["id"], actor, "uploaded", {"filename": row["filename"], "bytes": len(data)})
    process_document.delay(str(row["id"]))
    return {**summary(db.get_document(c, row["id"])), "duplicate": False}


@app.get("/documents")
def list_documents(status: Status | None = None, limit: int = Query(50, le=500), actor: str = Depends(user), c=Depends(conn)) -> dict:
    where, args = ("WHERE status = %s", [status]) if status else ("", [])
    rows = c.execute(f"SELECT * FROM documents {where} ORDER BY created_at DESC LIMIT %s", (*args, limit)).fetchall()
    return {"count": len(rows), "documents": [summary(r) for r in rows]}


def _get(c, doc_id: str) -> dict:
    try:
        row = db.get_document(c, doc_id)
    except Exception:
        row = None
    if row is None:
        raise HTTPException(404, "no such document")
    return row


@app.get("/documents/{doc_id}")
def get_document(doc_id: str, actor: str = Depends(user), c=Depends(conn)) -> dict:
    row = _get(c, doc_id)
    db.audit(c, doc_id, actor, "viewed")
    return db.to_json(row)


@app.get("/documents/{doc_id}/file")
def get_file(doc_id: str, actor: str = Depends(user), c=Depends(conn)):
    row = _get(c, doc_id)
    path = UPLOAD_DIR / f"{row['sha256']}.pdf"
    if row["file_purged"] or not path.exists():
        raise HTTPException(410, "the file was deleted under the retention policy")
    db.audit(c, doc_id, actor, "file_viewed")
    return FileResponse(path, media_type="application/pdf")


@app.get("/documents/{doc_id}/preview.png")
def preview(doc_id: str, page: int = Query(1, ge=1), actor: str = Depends(user), c=Depends(conn)) -> Response:
    """One page as a PNG, so the review screen shows the document in any browser."""
    import pypdfium2 as pdfium

    row = _get(c, doc_id)
    path = UPLOAD_DIR / f"{row['sha256']}.pdf"
    if row["file_purged"] or not path.exists():
        raise HTTPException(410, "the file was deleted under the retention policy")
    pdf = pdfium.PdfDocument(path.read_bytes())
    if page > len(pdf):
        raise HTTPException(404, f"the document has {len(pdf)} page(s)")
    buf = io.BytesIO()
    pdf[page - 1].render(scale=1.5).to_pil().save(buf, "PNG")
    db.audit(c, doc_id, actor, "file_viewed", {"page": page})
    return Response(buf.getvalue(), media_type="image/png")


class Review(BaseModel):
    eob: dict
    note: str | None = None


@app.put("/documents/{doc_id}/review")
def review(doc_id: str, body: Review, actor: str = Depends(user), c=Depends(conn)) -> dict:
    """A person corrects the extraction. It is approved only if it passes every business rule."""
    row = _get(c, doc_id)
    if row["status"] not in ("needs_review", "extracted"):
        raise HTTPException(409, f"a {row['status']} document cannot be reviewed")
    try:
        eob = EOB.model_validate(body.eob)
    except ValidationError as exc:
        raise HTTPException(422, {"message": "not a valid EOB", "errors": exc.errors(include_url=False)}) from exc
    issues = [i.to_dict() for i in validate(eob)]
    if issues:
        raise HTTPException(422, {"message": "the corrected EOB still fails business rules", "issues": issues})
    before = row["extraction"]
    db.update_document(
        c,
        doc_id,
        status="approved",
        method="human" if row["status"] == "needs_review" else row["method"],
        extraction=eob.model_dump(mode="json"),
        issues=[],
    )
    changed = sorted(k for k in eob.model_dump(mode="json") if (before or {}).get(k) != eob.model_dump(mode="json")[k])
    db.audit(c, doc_id, actor, "reviewed_and_approved", {"fields_changed": changed, "note": body.note})
    return db.to_json(db.get_document(c, doc_id))


@app.post("/documents/{doc_id}/approve")
def approve(doc_id: str, actor: str = Depends(user), c=Depends(conn)) -> dict:
    row = _get(c, doc_id)
    if row["status"] != "extracted":
        raise HTTPException(409, f"only extracted documents can be approved as they are (this one is {row['status']})")
    db.update_document(c, doc_id, status="approved")
    db.audit(c, doc_id, actor, "approved")
    return db.to_json(db.get_document(c, doc_id))


@app.post("/documents/{doc_id}/reprocess", status_code=202)
def reprocess(doc_id: str, actor: str = Depends(user), c=Depends(conn)) -> dict:
    row = _get(c, doc_id)
    if row["status"] == "approved":
        raise HTTPException(409, "approved documents are final")
    db.update_document(c, doc_id, status="queued")
    db.audit(c, doc_id, actor, "reprocess_requested")
    process_document.delay(doc_id)
    return summary(db.get_document(c, doc_id))


@app.get("/export/remittance.csv", response_class=PlainTextResponse)
def export(actor: str = Depends(user), c=Depends(conn)) -> str:
    """Approved service lines, one row each, for import into the practice management system."""
    rows = c.execute("SELECT id, extraction FROM documents WHERE status = 'approved' ORDER BY updated_at").fetchall()
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(
        [
            "document_id",
            "payer",
            "claim_number",
            "patient_account",
            "check_number",
            "payment_date",
            "date_of_service",
            "cpt",
            "modifier",
            "units",
            "billed",
            "allowed",
            "deductible",
            "coinsurance",
            "copay",
            "paid",
            "adjustment_codes",
        ]
    )
    for r in rows:
        e = r["extraction"]
        for ln in e["lines"]:
            w.writerow(
                [
                    r["id"],
                    e["payer_name"],
                    e["claim_number"],
                    e["patient_account"],
                    e["check_number"],
                    e["payment_date"],
                    ln["date_of_service"],
                    ln["cpt"],
                    ln["modifier"] or "",
                    ln["units"],
                    ln["billed"],
                    ln["allowed"],
                    ln["deductible"],
                    ln["coinsurance"],
                    ln["copay"],
                    ln["paid"],
                    " ".join(ln["adjustment_codes"]),
                ]
            )
    db.audit(c, None, actor, "exported", {"documents": len(rows)})
    return out.getvalue()


@app.get("/stats")
def stats(actor: str = Depends(user), c=Depends(conn)) -> dict:
    by_status = {r["status"]: r["n"] for r in c.execute("SELECT status, count(*) AS n FROM documents GROUP BY status")}
    by_method = {
        r["method"]: r["n"] for r in c.execute("SELECT method, count(*) AS n FROM documents WHERE method IS NOT NULL GROUP BY method")
    }
    llm_today = c.execute(
        "SELECT count(*) AS calls, coalesce(sum(cost_usd), 0)::float AS cost, "
        "coalesce(percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms), 0)::float AS p95_ms "
        "FROM llm_calls WHERE at >= date_trunc('day', now())"
    ).fetchone()
    return {"documents_by_status": by_status, "documents_by_method": by_method, "llm_today": llm_today}


class Question(BaseModel):
    question: str


@app.post("/ask")
def ask(body: Question, actor: str = Depends(user), c=Depends(conn)) -> dict:
    if not body.question.strip():
        raise HTTPException(422, "empty question")
    result = kb.answer(c, body.question)
    if result.get("llm_call"):
        db.record_llm_call(c, None, "answer", result["llm_call"])
    return result
