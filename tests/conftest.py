from __future__ import annotations

import json
import os
import random
import threading
from pathlib import Path

import pytest
from faker import Faker

# Celery runs tasks inline in tests, and uploads go to a temp folder; both are read at import.
os.environ.setdefault("CELERY_EAGER", "1")
os.environ.setdefault("API_KEY", "test-key")

from rcm import synth  # noqa: E402
from rcm.models import EOB  # noqa: E402


def make(layout: str, seed: int = 7) -> EOB:
    rng = random.Random(seed)
    fake = Faker("en_US")
    fake.seed_instance(seed)
    return synth.make_eob(rng, fake, layout)


@pytest.fixture
def eob_pdf():
    """(EOB, digital PDF bytes) for a layout."""

    def build(layout: str, seed: int = 7, eob: EOB | None = None) -> tuple[EOB, bytes]:
        eob = eob or make(layout, seed)
        return eob, synth.render_pdf(eob, layout)

    return build


@pytest.fixture
def mock_llm(tmp_path, monkeypatch):
    """Start tests/mock_anthropic.py on a free port and point the SDK at it.
    Yields a function that returns the request bodies it received."""
    import mock_anthropic

    log = tmp_path / "requests.jsonl"
    monkeypatch.setenv("MOCK_LOG", str(log))
    monkeypatch.setenv("MOCK_MODE", "")
    mock_anthropic.STATE["calls"] = 0
    srv = mock_anthropic.serve(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-not-a-real-key")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", f"http://127.0.0.1:{srv.server_address[1]}")

    def requests() -> list[dict]:
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    yield requests
    srv.shutdown()


def _db_available() -> bool:
    try:
        from rcm import db

        c = db.connect()
        c.close()
        return True
    except Exception:
        return False


@pytest.fixture(scope="session")
def database():
    if not _db_available():
        pytest.skip("PostgreSQL is not reachable at DATABASE_URL")
    from rcm import db, kb

    c = db.connect()
    db.migrate(c)
    if c.execute("SELECT count(*) AS n FROM kb_chunks").fetchone()["n"] == 0:
        kb.index(c)
    yield c
    c.close()


@pytest.fixture
def api(database, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from rcm import worker

    monkeypatch.setattr(worker, "UPLOAD_DIR", tmp_path)
    import rcm.api as api_module

    monkeypatch.setattr(api_module, "UPLOAD_DIR", tmp_path)
    database.execute("TRUNCATE documents, audit_log, llm_calls")
    with TestClient(api_module.app, headers={"X-API-Key": "test-key", "X-User": "tester"}) as client:
        yield client


@pytest.fixture
def sample_dir() -> Path:
    return Path(__file__).parent
