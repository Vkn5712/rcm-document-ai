"""The policy assistant: retrieval over the billing team's manuals and SOPs (kb/*.md), with
answers from Claude that cite their sources, and a refusal when the library has no answer.

Three ways of cutting documents into chunks are indexed side by side, so they can be compared
on the same questions (rcm/evaluate_rag.py):

    whole    one chunk per document (what a first RAG build often does)
    fixed    800-character windows with 150 characters of overlap, cut on word boundaries
    heading  one chunk per section, split at markdown headings; long sections are split again
             at paragraph breaks; each chunk starts with "Document > Section" so it can stand alone

    python -m rcm.kb index            embed and load every strategy
    python -m rcm.kb ask "How long do we have to appeal a Northwind denial?"
"""

from __future__ import annotations

import argparse
import os
import re
import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np

from rcm import db

KB_DIR = Path(os.environ.get("KB_DIR", Path(__file__).resolve().parent.parent / "kb"))
EMBED_MODEL = "BAAI/bge-small-en-v1.5"
STRATEGIES = ["whole", "fixed", "heading"]
DEFAULT_STRATEGY = "heading"
FIXED_SIZE, FIXED_OVERLAP = 800, 150
HEADING_MAX = 1200
RRF_K = 60
# Below this cosine similarity the best chunk is not about the question: say so instead of answering.
# Picked on the dev questions (see rcm/evaluate_rag.py), checked on the test questions.
MIN_SIMILARITY = float(os.environ.get("KB_MIN_SIMILARITY", "0.64"))


@dataclass
class Chunk:
    doc: str
    title: str
    section: str
    content: str


@lru_cache(maxsize=1)
def _embedder():
    from fastembed import TextEmbedding

    return TextEmbedding(model_name=EMBED_MODEL)


def embed_passages(texts: list[str]) -> np.ndarray:
    return np.array(list(_embedder().passage_embed(texts, batch_size=32)), dtype=np.float32)


def embed_query(text: str) -> np.ndarray:
    return np.array(next(iter(_embedder().query_embed(text))), dtype=np.float32)


def load_docs() -> list[tuple[str, str, str]]:
    """(doc name, title, markdown) for each kb/*.md file."""
    out = []
    for path in sorted(KB_DIR.glob("*.md")):
        text = path.read_text(encoding="utf-8")
        title = re.search(r"^# (.+)$", text, re.M)
        out.append((path.stem, title.group(1).strip() if title else path.stem, text))
    return out


def chunk_whole(doc: str, title: str, text: str) -> list[Chunk]:
    return [Chunk(doc, title, "", text)]


def chunk_fixed(doc: str, title: str, text: str) -> list[Chunk]:
    chunks, start = [], 0
    while start < len(text):
        end = min(len(text), start + FIXED_SIZE)
        if end < len(text):
            space = text.rfind(" ", start + FIXED_SIZE // 2, end)
            end = space if space > 0 else end
        chunks.append(Chunk(doc, title, "", text[start:end].strip()))
        if end >= len(text):
            break
        start = max(end - FIXED_OVERLAP, start + 1)
        while start < len(text) and text[start - 1] != " ":
            start += 1
    return chunks


def chunk_heading(doc: str, title: str, text: str) -> list[Chunk]:
    chunks: list[Chunk] = []
    path: list[str] = []  # the heading trail: ["Denials ...", "CO-50: Not medically necessary"]
    body: list[str] = []

    def flush() -> None:
        content = "\n".join(body).strip()
        if not content:
            return
        section = " > ".join(path)
        prefix = f"{title} > {section}\n" if section else f"{title}\n"
        paras = [p for p in re.split(r"\n\s*\n", content) if p.strip()]
        piece = ""
        for p in paras:
            if piece and len(piece) + len(p) > HEADING_MAX:
                chunks.append(Chunk(doc, title, section, prefix + piece.strip()))
                piece = ""
            piece += p + "\n\n"
        if piece.strip():
            chunks.append(Chunk(doc, title, section, prefix + piece.strip()))

    for line in text.splitlines():
        m = re.match(r"^(#{2,4}) (.+)$", line)
        if m:
            flush()
            body = []
            level = len(m.group(1)) - 2
            path = path[:level] + [m.group(2).strip()]
        elif not line.startswith("# "):
            body.append(line)
    flush()
    return chunks


CHUNKERS = {"whole": chunk_whole, "fixed": chunk_fixed, "heading": chunk_heading}


def build_chunks(strategy: str) -> list[Chunk]:
    return [c for doc, title, text in load_docs() for c in CHUNKERS[strategy](doc, title, text)]


def index(conn) -> dict[str, int]:
    """Rebuild the chunk table with every strategy."""
    counts = {}
    rows = []
    for strategy in STRATEGIES:
        chunks = build_chunks(strategy)
        vectors = embed_passages([c.content for c in chunks])
        rows += [(strategy, c.doc, c.title, c.section, c.content, v) for c, v in zip(chunks, vectors)]
        counts[strategy] = len(chunks)
    with conn.transaction():
        conn.execute(db.KB_SCHEMA)
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO kb_chunks (strategy, doc, title, section, content, embedding) VALUES (%s, %s, %s, %s, %s, %s)", rows
            )
    conn.execute("ANALYZE kb_chunks")
    return counts


def keyword_query(question: str) -> str:
    """An OR query of the question's words, with reason codes joined up like the index ("CO197")."""
    text = re.sub(r"\b(CO|PR|OA|PI)-([A-Z0-9]{1,3})\b", r"\1\2", question, flags=re.I)
    return " | ".join(re.findall(r"[A-Za-z0-9]{3,}", text)) or "x"


@dataclass
class Hit:
    id: int
    doc: str
    title: str
    section: str
    content: str
    similarity: float  # cosine similarity of the vector match (0 if found by keywords only)
    score: float  # fused rank score


def search(conn, query: str, strategy: str = DEFAULT_STRATEGY, k: int = 5, mode: str = "hybrid") -> list[Hit]:
    """Vector search, keyword search (Postgres full text), or both fused by reciprocal rank."""
    qv = embed_query(query)
    depth = 30
    vec = conn.execute(
        "SELECT id, 1 - (embedding <=> %s) AS sim FROM kb_chunks WHERE strategy = %s ORDER BY embedding <=> %s LIMIT %s",
        (qv, strategy, qv, depth),
    ).fetchall()
    sims = {r["id"]: float(r["sim"]) for r in vec}
    ranks: dict[int, float] = {}
    if mode in ("vector", "hybrid"):
        for rank, r in enumerate(vec):
            ranks[r["id"]] = ranks.get(r["id"], 0) + 1 / (RRF_K + rank + 1)
    if mode in ("keyword", "hybrid"):
        words = keyword_query(query)
        kw = conn.execute(
            "SELECT id FROM kb_chunks WHERE strategy = %s AND tsv @@ to_tsquery('english', %s) "
            "ORDER BY ts_rank_cd(tsv, to_tsquery('english', %s)) DESC LIMIT %s",
            (strategy, words, words, depth),
        ).fetchall()
        for rank, r in enumerate(kw):
            ranks[r["id"]] = ranks.get(r["id"], 0) + 1 / (RRF_K + rank + 1)
    top = sorted(ranks, key=ranks.get, reverse=True)[:k]
    if not top:
        return []
    rows = {
        r["id"]: r for r in conn.execute("SELECT id, doc, title, section, content FROM kb_chunks WHERE id = ANY(%s)", (top,)).fetchall()
    }
    return [
        Hit(i, rows[i]["doc"], rows[i]["title"], rows[i]["section"], rows[i]["content"], round(sims.get(i, 0.0), 4), round(ranks[i], 5))
        for i in top
    ]


ANSWER_SYSTEM = """You answer questions from a medical billing team using only the policy excerpts provided.

- Answer in two to four sentences, in plain English, with the specific numbers and deadlines the excerpts give.
- Cite the excerpts you used with their numbers in square brackets, like [2].
- If the excerpts do not contain the answer, say "The policy library doesn't cover this." and nothing else.
  Do not use outside knowledge."""


def answer(conn, question: str, strategy: str = DEFAULT_STRATEGY) -> dict:
    hits = search(conn, question, strategy=strategy, k=5)
    best = max((h.similarity for h in hits), default=0.0)
    sources = [
        {"n": i + 1, "doc": h.doc, "title": h.title, "section": h.section, "similarity": h.similarity, "excerpt": h.content[:600]}
        for i, h in enumerate(hits)
    ]
    if best < MIN_SIMILARITY:
        return {
            "answer": "The policy library doesn't cover this.",
            "abstained": True,
            "best_similarity": best,
            "sources": [],
            "llm_call": None,
        }
    from rcm import llm

    if not llm.configured():
        return {
            "answer": None,
            "abstained": False,
            "best_similarity": best,
            "sources": sources,
            "llm_call": None,
            "note": "No LLM configured: these are the most relevant sections.",
        }
    import anthropic

    excerpts = "\n\n".join(f"[{s['n']}] {h.content}" for s, h in zip(sources, hits))
    started = time.perf_counter()
    response = anthropic.Anthropic(timeout=60.0, max_retries=2).beta.messages.create(
        model=os.environ.get("LLM_MODEL", llm.DEFAULT_MODEL),
        max_tokens=2000,
        system=ANSWER_SYSTEM,
        messages=[{"role": "user", "content": f"<excerpts>\n{excerpts}\n</excerpts>\n\nQuestion: {question}"}],
        output_config={"effort": os.environ.get("LLM_EFFORT", "low")},
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
    )
    text = "".join(b.text for b in response.content if b.type == "text").strip()
    price_in, price_out = llm.PRICES.get(response.model, (0.0, 0.0))
    call = {
        "model": response.model,
        "input_tokens": response.usage.input_tokens,
        "output_tokens": response.usage.output_tokens,
        "latency_ms": int((time.perf_counter() - started) * 1000),
        "cost_usd": round((response.usage.input_tokens * price_in + response.usage.output_tokens * price_out) / 1e6, 6),
        "outcome": "ok" if response.stop_reason == "end_turn" else response.stop_reason,
        "request_id": getattr(response, "_request_id", None),
        "phi_tokens": None,
    }
    abstained = text.startswith("The policy library doesn't cover this")
    return {"answer": text, "abstained": abstained, "best_similarity": best, "sources": sources, "llm_call": call}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("index")
    a = sub.add_parser("ask")
    a.add_argument("question")
    a.add_argument("--strategy", default=DEFAULT_STRATEGY, choices=STRATEGIES)
    args = ap.parse_args()
    conn = db.connect()
    db.migrate(conn)
    if args.cmd == "index":
        print(index(conn))
    else:
        import json

        print(json.dumps(answer(conn, args.question, args.strategy), indent=2))


if __name__ == "__main__":
    main()
