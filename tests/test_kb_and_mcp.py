from __future__ import annotations

import asyncio
import json

import httpx
from mcp import Client

from rcm import kb, mcp_server


def test_heading_chunks_carry_their_document_and_section():
    chunks = kb.build_chunks("heading")
    co50 = next(c for c in chunks if "CO-50" in c.section)
    assert co50.content.startswith("Claim Adjustment Reason Code (CARC) Reference > ")
    assert "medically necessary" in co50.content
    assert all(len(c.content) < kb.HEADING_MAX + 400 for c in chunks)


def test_fixed_chunks_overlap_and_cover_the_text():
    doc, title, text = kb.load_docs()[0]
    chunks = kb.chunk_fixed(doc, title, text)
    assert all(len(c.content) <= kb.FIXED_SIZE for c in chunks)
    assert chunks[0].content[-60:].split()[-1] in chunks[1].content  # overlap
    assert text.strip().endswith(chunks[-1].content[-40:])


def test_whole_strategy_is_one_chunk_per_document():
    assert len(kb.build_chunks("whole")) == len(kb.load_docs())


FAKE_DOC = {
    "id": "d1",
    "status": "needs_review",
    "method": None,
    "layout": "harbor",
    "text_source": "ocr",
    "ocr_confidence": 91.0,
    "steps": ["rules: no rules for this layout"],
    "issues": [{"rule": "totals_match"}],
    "extraction": {
        "payer_name": "Harbor Point Health",
        "patient_name": "Ana B Cruz",
        "member_id": "HPH123456789",
        "patient_account": "LFM-12345",
        "claim_number": "2026031412345",
        "total_paid": 10.0,
        "lines": [{"date_of_service": "2026-03-02", "cpt": "99213", "paid": 10.0}],
    },
}


def fake_api(request: httpx.Request) -> httpx.Response:
    assert request.headers["X-User"] == "mcp-assistant"
    if request.url.path == "/documents/d1":
        return httpx.Response(200, json=FAKE_DOC)
    return httpx.Response(404, json={"detail": "no"})


def test_mcp_tools_mask_patient_identifiers(monkeypatch):
    monkeypatch.setattr(
        mcp_server,
        "_client",
        lambda: httpx.Client(base_url="http://api", transport=httpx.MockTransport(fake_api), headers={"X-User": "mcp-assistant"}),
    )

    async def run():
        async with Client(mcp_server.server) as client:
            tools = {t.name for t in (await client.list_tools()).tools}
            result = await client.call_tool("document_details", {"document_id": "d1"})
            return tools, result

    tools, result = asyncio.run(run())
    assert tools == {"review_queue", "document_details", "ask_billing_policy", "processing_stats"}
    text = json.dumps([c.model_dump() for c in result.content])
    for secret in ["Ana B Cruz", "HPH123456789", "LFM-12345", "2026031412345", "2026-03-02"]:
        assert secret not in text
    assert "99213" in text and "2026-03" in text and "totals_match" in text
