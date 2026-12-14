"""Celery workers: documents are processed in the background, off the request path.

    celery -A rcm.worker worker --loglevel=INFO          processes uploads
    celery -A rcm.worker beat --loglevel=INFO            runs the scheduled jobs below

A task is acknowledged only after it finishes (acks_late), so a worker that dies mid-document
does not lose it. When the LLM is rate limited or down, the task retries with exponential backoff;
after the last retry the document goes to review instead of failing silently.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from celery import Celery
from celery.exceptions import Retry

from rcm import db, llm
from rcm.pipeline import process

log = logging.getLogger(__name__)

REDIS_URL = os.environ.get("REDIS_URL", "redis://127.0.0.1:6380/0")
UPLOAD_DIR = Path(os.environ.get("UPLOAD_DIR", "data/uploads"))
LLM_DAILY_CALL_LIMIT = int(os.environ.get("LLM_DAILY_CALL_LIMIT", "200"))
MAX_RETRIES = 5
STUCK_MINUTES = 10
RETENTION_DAYS = int(os.environ.get("RETENTION_DAYS", "30"))

app = Celery("rcm", broker=REDIS_URL)
app.conf.update(
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    task_always_eager=os.environ.get("CELERY_EAGER") == "1",  # tests run tasks inline
    task_eager_propagates=True,
    broker_connection_retry_on_startup=True,
    timezone="UTC",
    beat_schedule={
        "requeue-stuck-documents": {"task": "rcm.worker.requeue_stuck", "schedule": 300.0},
        "purge-old-files": {"task": "rcm.worker.purge_files", "schedule": 3600.0},
    },
)


def file_path(doc: dict) -> Path:
    return UPLOAD_DIR / f"{doc['sha256']}.pdf"


@app.task(bind=True, name="rcm.worker.process_document", max_retries=MAX_RETRIES)
def process_document(self, doc_id: str) -> str:
    conn = db.connect()
    try:
        doc = db.get_document(conn, doc_id)
        if doc is None or doc["status"] in ("extracted", "approved", "needs_review"):
            return doc["status"] if doc else "missing"  # already done: a redelivered message is harmless
        db.update_document(conn, doc_id, status="processing", attempts=doc["attempts"] + 1)
        use_llm = llm.configured() and db.llm_calls_today(conn) < LLM_DAILY_CALL_LIMIT
        try:
            out = process(file_path(doc).read_bytes(), use_llm=use_llm)
        except llm.LLMTransientError as exc:
            if self.request.retries < MAX_RETRIES:
                db.update_document(conn, doc_id, status="queued", error=str(exc))
                raise self.retry(exc=exc, countdown=min(600, 30 * 2**self.request.retries)) from exc
            out = process(file_path(doc).read_bytes(), use_llm=False)
            out.steps.append(f"llm: still unavailable after {MAX_RETRIES} retries ({exc})")
        if llm.configured() and not use_llm:
            out.steps.append(f"llm: daily limit of {LLM_DAILY_CALL_LIMIT} calls reached")
        for call in out.llm_calls:
            db.record_llm_call(conn, doc_id, "extract", call)
        db.update_document(
            conn,
            doc_id,
            status=out.status,
            method=out.method,
            layout=out.layout,
            text_source=out.text_source,
            ocr_confidence=out.ocr_confidence,
            extraction=out.eob,
            issues=out.issues,
            steps=out.steps,
            error=None,
        )
        db.audit(conn, doc_id, "worker", "processed", {"status": out.status, "method": out.method, "seconds": out.seconds})
        return out.status
    except Retry:
        raise
    except Exception as exc:
        log.exception("document %s failed", doc_id)
        db.update_document(conn, doc_id, status="failed", error=f"{type(exc).__name__}: {exc}")
        db.audit(conn, doc_id, "worker", "failed", {"error": str(exc)})
        return "failed"
    finally:
        conn.close()


@app.task(name="rcm.worker.requeue_stuck")
def requeue_stuck() -> int:
    """A document can be stranded if its message was lost (Redis restarted before a worker took it)
    or its worker was killed. Anything queued or processing for too long is sent again."""
    conn = db.connect()
    try:
        rows = conn.execute(
            "SELECT id FROM documents WHERE status IN ('queued', 'processing') AND updated_at < now() - make_interval(mins => %s)",
            (STUCK_MINUTES,),
        ).fetchall()
        for r in rows:
            db.update_document(conn, r["id"], status="queued")
            db.audit(conn, r["id"], "scheduler", "requeued", {})
            process_document.delay(str(r["id"]))
        return len(rows)
    finally:
        conn.close()


@app.task(name="rcm.worker.purge_files")
def purge_files() -> int:
    """Keep uploaded PDFs (which hold PHI) only as long as needed: once a document is posted
    (approved) and older than the retention period, its file is deleted. The extraction stays."""
    conn = db.connect()
    try:
        rows = conn.execute(
            "SELECT id, sha256 FROM documents WHERE status = 'approved' AND NOT file_purged "
            "AND updated_at < now() - make_interval(days => %s)",
            (RETENTION_DAYS,),
        ).fetchall()
        for r in rows:
            file_path(r).unlink(missing_ok=True)
            db.update_document(conn, r["id"], file_purged=True)
            db.audit(conn, r["id"], "scheduler", "file_purged", {"retention_days": RETENTION_DAYS})
        return len(rows)
    finally:
        conn.close()
