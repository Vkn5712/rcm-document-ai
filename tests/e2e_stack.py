"""End to end against the docker compose stack with the automation profile:
n8n intake webhook -> API -> Redis -> Celery worker -> PostgreSQL, then the n8n review alert.

    docker compose --profile automation up -d --build --wait
    python tests/e2e_stack.py data/generated/test

Standard library only, so it runs on a bare CI runner.
"""

from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

API = "http://localhost:8000"
N8N = "http://localhost:5678"
SINK = "http://localhost:9000"
KEY = {"X-API-Key": "local-dev-key"}


def request(url: str, data: bytes | None = None, headers: dict | None = None, method: str | None = None) -> dict:
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read() or b"{}")


def post_pdf(url: str, path: Path) -> dict:
    boundary = uuid.uuid4().hex
    body = (
        (
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{path.name}"\r\nContent-Type: application/pdf\r\n\r\n'
        ).encode()
        + path.read_bytes()
        + f"\r\n--{boundary}--\r\n".encode()
    )
    return request(url, body, {"Content-Type": f"multipart/form-data; boundary={boundary}"})


def wait_for_webhooks(timeout: float = 120) -> None:
    """n8n registers published webhooks a few seconds after it reports ready: until then they 404."""
    deadline = time.time() + timeout
    while True:
        try:
            request(f"{N8N}/webhook/review-alert", b"", method="POST")
            return
        except urllib.error.HTTPError as exc:
            if exc.code != 404 or time.time() > deadline:
                raise
            time.sleep(3)


def main(folder: Path) -> None:
    wait_for_webhooks()
    picks = ["test-northwind-04", "test-cedar-05-scan", "test-harbor-06", "test-bluepeak-07-scan"]
    truth = {p: json.loads((folder / f"{p}.json").read_text()) for p in picks}
    ids = {}
    for p in picks:
        res = post_pdf(f"{N8N}/webhook/eob-intake", folder / f"{p}.pdf")
        assert res.get("status") == "queued", res
        ids[p] = res["id"]
        print(f"n8n queued {p} as {res['id']}")

    deadline = time.time() + 180
    docs = {}
    while time.time() < deadline:
        docs = {p: request(f"{API}/documents/{i}", headers=KEY) for p, i in ids.items()}
        if all(d["status"] not in ("queued", "processing") for d in docs.values()):
            break
        time.sleep(2)
    for p, d in docs.items():
        print(f"{p}: {d['status']} by {d['method']} ({d['text_source']}, OCR confidence {d['ocr_confidence']})")
        if truth[p]["layout"] == "harbor":
            assert d["status"] == "needs_review", d  # no LLM key in this stack: unknown layout goes to a person
        else:
            assert d["status"] == "extracted", d
            assert d["extraction"]["claim_number"] == truth[p]["eob"]["claim_number"]
            assert d["extraction"]["total_paid"] == truth[p]["eob"]["total_paid"]

    request(f"{N8N}/webhook/review-alert", b"", method="POST")
    time.sleep(2)
    messages = request(f"{SINK}/messages")
    assert messages and messages[-1]["count"] >= 1, messages
    print("review alert:", messages[-1]["text"])
    print("stack end to end: OK")


if __name__ == "__main__":
    main(Path(sys.argv[1] if len(sys.argv) > 1 else "data/generated/test"))
