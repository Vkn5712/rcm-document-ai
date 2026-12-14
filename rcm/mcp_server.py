"""An MCP server, so an AI assistant (Claude Desktop, Claude Code, Copilot Studio...) can work the
review queue and look up billing policy through this system.

It is a thin client of the REST API, so the API key, the audit log and the business rules apply
to it like to any other user. An assistant is a language model, and our policy is that PHI does
not go to a model: every document it can read comes back with the patient's name, IDs and service
dates masked. It sees amounts, codes and the validation issues, which is what it needs to help.

    RCM_API_URL=http://localhost:8000 RCM_API_KEY=... python -m rcm.mcp_server            (stdio)
    python -m rcm.mcp_server --http --port 8001                                               (streamable HTTP)
"""

from __future__ import annotations

import argparse
import os
from typing import Any

import httpx
from mcp.server.mcpserver import MCPServer

from rcm.models import PHI_FIELDS

server = MCPServer(
    name="rcm-document-ai",
    instructions="Tools for a medical billing team's EOB review queue and policy library. "
    "Patient identifiers are masked; refer to documents by their id.",
)


def _client() -> httpx.Client:
    return httpx.Client(
        base_url=os.environ.get("RCM_API_URL", "http://localhost:8000"),
        timeout=60,
        headers={"X-API-Key": os.environ.get("RCM_API_KEY", ""), "X-User": "mcp-assistant"},
    )


def mask(eob: dict | None) -> dict | None:
    """The extraction with patient identifiers removed: names and IDs masked, dates cut to the month."""
    if not eob:
        return eob
    out = {k: ("[masked]" if k in PHI_FIELDS else v) for k, v in eob.items()}
    out["lines"] = [{**ln, "date_of_service": str(ln.get("date_of_service", ""))[:7]} for ln in eob.get("lines", [])]
    return out


def _get(path: str, **params: Any) -> Any:
    with _client() as c:
        r = c.get(path, params={k: v for k, v in params.items() if v is not None})
        r.raise_for_status()
        return r.json()


@server.tool()
def review_queue(limit: int = 20) -> list[dict]:
    """Documents waiting for a person, oldest first, with how many business rules each one fails."""
    docs = _get("/documents", status="needs_review", limit=limit)["documents"]
    return sorted(({k: d[k] for k in ("id", "payer", "layout", "issues", "created_at")} for d in docs), key=lambda d: d["created_at"])


@server.tool()
def document_details(document_id: str) -> dict:
    """One document: its status, the steps the pipeline took, the business rules it fails, and the
    extraction with patient identifiers masked."""
    d = _get(f"/documents/{document_id}")
    return {
        "id": d["id"],
        "status": d["status"],
        "method": d["method"],
        "layout": d["layout"],
        "text_source": d["text_source"],
        "ocr_confidence": d["ocr_confidence"],
        "steps": d["steps"],
        "issues": d["issues"],
        "extraction": mask(d["extraction"]),
    }


@server.tool()
def ask_billing_policy(question: str) -> dict:
    """Answer a question from the payer manuals and billing SOPs, with the sources used.
    Says so when the library does not cover the question."""
    with _client() as c:
        r = c.post("/ask", json={"question": question})
        r.raise_for_status()
        res = r.json()
    return {
        "answer": res.get("answer") or res.get("note"),
        "refused": res.get("abstained"),
        "sources": [{"title": s["title"], "section": s["section"], "excerpt": s["excerpt"][:400]} for s in res.get("sources", [])],
    }


@server.tool()
def processing_stats() -> dict:
    """Counts of documents by status and by extraction method, and today's LLM calls, cost and p95 latency."""
    return _get("/stats")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--http", action="store_true", help="serve streamable HTTP instead of stdio")
    ap.add_argument("--port", type=int, default=8001)
    args = ap.parse_args()
    if args.http:
        server.run("streamable-http", host="0.0.0.0", port=args.port)
    else:
        server.run("stdio")


if __name__ == "__main__":
    main()
