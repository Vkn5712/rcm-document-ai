"""The MCP server as an assistant would use it: launched over stdio, talking to the running API.

docker compose exec -T api python tests/e2e_mcp.py
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

from mcp import Client, StdioServerParameters

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from rcm.models import PHI_FIELDS  # noqa: E402


def data(result):
    """A tool's result: structured content when the server sent it, else the JSON text block."""
    if result.structured_content is not None:
        return result.structured_content.get("result", result.structured_content)
    return json.loads(result.content[0].text)


async def main() -> None:
    env = {**os.environ, "RCM_API_URL": "http://localhost:8000", "RCM_API_KEY": os.environ.get("API_KEY", "")}
    params = StdioServerParameters(command="python", args=["-m", "rcm.mcp_server"], env=env)
    async with Client(params) as client:
        tools = sorted(t.name for t in (await client.list_tools()).tools)
        print("tools:", tools)
        queue = data(await client.call_tool("review_queue", {}))
        assert queue, "expected at least one document waiting for review"
        doc = data(await client.call_tool("document_details", {"document_id": queue[0]["id"]}))
        print("document_details:", doc["status"], doc["issues"][:1])
        extraction = doc.get("extraction") or {}
        for field in PHI_FIELDS:
            assert extraction.get(field) in (None, "[masked]"), f"{field} reached the assistant"
        answer = data(await client.call_tool("ask_billing_policy", {"question": "What does CO-197 mean?"}))
        assert answer["sources"], answer
        print("ask_billing_policy:", answer["sources"][0]["title"], ">", answer["sources"][0]["section"])
    print("MCP over stdio: OK")


if __name__ == "__main__":
    asyncio.run(main())
