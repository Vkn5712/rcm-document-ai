"""A stand-in for the Anthropic Messages API, for tests and CI. It costs nothing and needs no key.

It is not a model. It reads the de-identified Harbor Point layout with regular expressions and
answers in the shape the real API uses, so the whole path (de-identify -> request -> schema JSON ->
restore tokens -> validate) runs end to end. Every request body is appended to MOCK_LOG, so tests
can check exactly what would have left the building.

    python tests/mock_anthropic.py --port 8765
    MOCK_MODE=rate_limit_once | refusal | garbage   changes how it answers
"""

from __future__ import annotations

import argparse
import json
import os
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

M = r"\$?([\d,]+\.\d{2})"
STATE = {"calls": 0}


def fake_extract(text: str) -> dict:
    t = " ".join(text.split())
    g = lambda p: re.search(p, t).group(1) if re.search(p, t) else ""  # noqa: E731
    lines = []
    for m in re.finditer(
        rf"- (<DATE_\d+>|[A-Z][a-z]{{2}} \d{{1,2}}, \d{{4}}): procedure (\w{{5}})"
        rf"(?: with modifier (\w{{2}}))?, (\d+) unit\(s\)\. "
        rf"You billed {M}; we allowed {M}\. Deductible {M}, coinsurance {M}, copay {M}\. We paid {M}\. Codes: ([^.]*)\.",
        t,
    ):
        num = lambda i, m=m: float(m.group(i).replace(",", ""))
        codes = [] if m.group(11).strip() == "none" else [c.strip() for c in m.group(11).split(",")]
        lines.append(
            {
                "date_of_service": m.group(1),
                "cpt": m.group(2),
                "modifier": m.group(3),
                "units": int(m.group(4)),
                "billed": num(5),
                "allowed": num(6),
                "deductible": num(7),
                "coinsurance": num(8),
                "copay": num(9),
                "paid": num(10),
                "adjustment_codes": codes,
            }
        )
    amt = lambda p: float(g(p).replace(",", "") or 0)  # noqa: E731
    return {
        "payer_name": "Harbor Point Health" if "Harbor Point Health" in t else "",
        "claim_number": g(r"claim reference (<ID_\d+>)"),
        "patient_name": g(r"our member (<PERSON_\d+>)"),
        "member_id": g(r"identification number (<ID_\d+>)"),
        "patient_account": g(r"your office is (<ID_\d+>)"),
        "provider_name": g(r"to (.+?) \(National Provider"),
        "provider_npi": g(r"Identifier (\d{10})"),
        "check_number": g(r"sent payment (\S+) to"),
        "payment_date": g(r"On (<DATE_\d+>)"),
        "lines": lines,
        "total_billed": amt(rf"you billed {M}"),
        "total_allowed": amt(rf"we allowed {M} and paid"),
        "total_paid": amt(rf"and paid {M}"),
        "total_patient_responsibility": amt(rf"responsible for {M}"),
    }


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # keep test output quiet
        pass

    def _send(self, status: int, body: dict, headers: dict | None = None) -> None:
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("request-id", f"req_mock_{STATE['calls']}")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self._send(200, {"ok": True, "calls": STATE["calls"]})

    def do_POST(self):
        if not self.path.startswith("/v1/messages"):
            return self._send(404, {"type": "error", "error": {"type": "not_found_error", "message": self.path}})
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        STATE["calls"] += 1
        if os.environ.get("MOCK_LOG"):
            with open(os.environ["MOCK_LOG"], "a", encoding="utf-8") as f:
                f.write(json.dumps({"headers": {"anthropic-beta": self.headers.get("anthropic-beta")}, "body": body}) + "\n")
        mode = os.environ.get("MOCK_MODE", "")
        if mode == "rate_limit_once" and STATE["calls"] % 2 == 1:
            return self._send(429, {"type": "error", "error": {"type": "rate_limit_error", "message": "slow down"}}, {"retry-after": "0"})
        text = body["messages"][-1]["content"]
        text = text if isinstance(text, str) else " ".join(b.get("text", "") for b in text)
        stop, out = "end_turn", json.dumps(fake_extract(text))
        if mode == "refusal":
            stop, out = "refusal", ""
        elif mode == "garbage":
            out = "{not json"
        self._send(
            200,
            {
                "id": f"msg_mock_{STATE['calls']}",
                "type": "message",
                "role": "assistant",
                "model": body["model"],
                "content": [{"type": "text", "text": out}] if out else [],
                "stop_reason": stop,
                "stop_sequence": None,
                "usage": {"input_tokens": len(text) // 4 + 400, "output_tokens": len(out) // 4},
            },
        )


def serve(port: int) -> ThreadingHTTPServer:
    return ThreadingHTTPServer(("0.0.0.0", port), Handler)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    a = ap.parse_args()
    print(f"mock Anthropic API on :{a.port}", flush=True)
    serve(a.port).serve_forever()
