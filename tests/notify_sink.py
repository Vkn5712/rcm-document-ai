"""Stands in for a Teams or Slack incoming webhook in local runs and CI: it keeps what it is sent.

POST /notify     store the JSON body
GET  /messages   everything received so far
"""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MESSAGES: list[dict] = []


class Handler(BaseHTTPRequestHandler):
    def _reply(self, status: int, body: object) -> None:
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self):
        MESSAGES.append(json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or b"{}"))
        print("notification:", json.dumps(MESSAGES[-1]), flush=True)
        self._reply(200, {"ok": True})

    def do_GET(self):
        self._reply(200, MESSAGES)


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 9000), Handler).serve_forever()
