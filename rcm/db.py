"""PostgreSQL: documents and their extractions, the audit trail, LLM call records, and the
policy library's chunks with their embeddings (pgvector)."""

from __future__ import annotations

import json
import os
from typing import Any

import psycopg
from pgvector.psycopg import register_vector
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

DEFAULT_DSN = "postgresql://rcm:rcm-local-only@127.0.0.1:5435/rcm"
EMBED_DIM = 384

SCHEMA = """
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS documents (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    filename       text NOT NULL,
    sha256         text NOT NULL UNIQUE,          -- the same file uploaded twice is one document
    status         text NOT NULL CHECK (status IN ('queued', 'processing', 'extracted', 'needs_review', 'approved', 'failed')),
    method         text,                          -- rules | llm | human
    layout         text,
    text_source    text,
    ocr_confidence real,
    extraction     jsonb,
    issues         jsonb NOT NULL DEFAULT '[]',
    steps          jsonb NOT NULL DEFAULT '[]',
    attempts       integer NOT NULL DEFAULT 0,
    error          text,
    file_purged    boolean NOT NULL DEFAULT false,
    created_at     timestamptz NOT NULL DEFAULT now(),
    updated_at     timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS documents_status ON documents (status, updated_at);

-- Who did what to which document. Reading a document's PHI is an event too.
CREATE TABLE IF NOT EXISTS audit_log (
    id          bigserial PRIMARY KEY,
    document_id uuid REFERENCES documents(id) ON DELETE CASCADE,
    actor       text NOT NULL,
    event       text NOT NULL,
    detail      jsonb NOT NULL DEFAULT '{}',
    at          timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS llm_calls (
    id            bigserial PRIMARY KEY,
    document_id   uuid REFERENCES documents(id) ON DELETE SET NULL,
    purpose       text NOT NULL,                  -- extract | answer
    model         text NOT NULL,
    input_tokens  integer NOT NULL,
    output_tokens integer NOT NULL,
    latency_ms    integer NOT NULL,
    cost_usd      numeric(10, 6) NOT NULL,
    outcome       text NOT NULL,
    request_id    text,
    phi_tokens    integer,
    at            timestamptz NOT NULL DEFAULT now()
);

"""

# The policy library's chunks are derived data: kb.index() drops and rebuilds this table.
# Postgres splits "CO-197" into "co" and "-197", so reason codes are indexed joined up ("CO197").
KB_SCHEMA = f"""
DROP TABLE IF EXISTS kb_chunks;
CREATE TABLE kb_chunks (
    id        bigserial PRIMARY KEY,
    strategy  text NOT NULL,                      -- whole | fixed | heading
    doc       text NOT NULL,
    title     text NOT NULL,
    section   text NOT NULL,
    content   text NOT NULL,
    embedding vector({EMBED_DIM}) NOT NULL,
    tsv       tsvector GENERATED ALWAYS AS (to_tsvector('english', regexp_replace(
                  title || ' ' || section || ' ' || content, '(CO|PR|OA|PI)-([A-Z0-9]{{1,3}})', '\\1\\2', 'g'))) STORED
);
CREATE INDEX kb_chunks_embedding ON kb_chunks USING hnsw (embedding vector_cosine_ops);
CREATE INDEX kb_chunks_tsv ON kb_chunks USING gin (tsv);
CREATE INDEX kb_chunks_strategy ON kb_chunks (strategy);
"""


def dsn() -> str:
    return os.environ.get("DATABASE_URL", DEFAULT_DSN)


def connect() -> psycopg.Connection:
    conn = psycopg.connect(dsn(), row_factory=dict_row, autocommit=True)
    conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
    register_vector(conn)
    return conn


def migrate(conn: psycopg.Connection) -> None:
    conn.execute(SCHEMA)


def audit(conn: psycopg.Connection, document_id: str | None, actor: str, event: str, detail: dict | None = None) -> None:
    conn.execute(
        "INSERT INTO audit_log (document_id, actor, event, detail) VALUES (%s, %s, %s, %s)",
        (document_id, actor, event, Jsonb(detail or {})),
    )


def get_document(conn: psycopg.Connection, doc_id: str) -> dict | None:
    return conn.execute("SELECT * FROM documents WHERE id = %s", (doc_id,)).fetchone()


def update_document(conn: psycopg.Connection, doc_id: str, **fields: Any) -> None:
    sets, values = [], []
    for k, v in fields.items():
        sets.append(f"{k} = %s")
        values.append(Jsonb(v) if isinstance(v, (dict, list)) else v)
    conn.execute(f"UPDATE documents SET {', '.join(sets)}, updated_at = now() WHERE id = %s", (*values, doc_id))


def record_llm_call(conn: psycopg.Connection, document_id: str | None, purpose: str, call: dict) -> None:
    conn.execute(
        "INSERT INTO llm_calls (document_id, purpose, model, input_tokens, output_tokens, latency_ms, cost_usd, outcome, "
        "request_id, phi_tokens) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            document_id,
            purpose,
            call["model"],
            call["input_tokens"],
            call["output_tokens"],
            call["latency_ms"],
            call["cost_usd"],
            call["outcome"],
            call.get("request_id"),
            call.get("phi_tokens"),
        ),
    )


def llm_calls_today(conn: psycopg.Connection) -> int:
    return conn.execute("SELECT count(*) AS n FROM llm_calls WHERE at >= date_trunc('day', now())").fetchone()["n"]


def to_json(row: dict) -> dict:
    return json.loads(json.dumps(row, default=str))
