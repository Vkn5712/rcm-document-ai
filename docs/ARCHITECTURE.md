# Architecture and workflow map

## Components

| Component | What it does | Runs as |
|---|---|---|
| API (`rcm/api.py`) | Upload, document list and detail, review, approve, CSV export, stats, policy questions | FastAPI in the `api` container |
| Worker (`rcm/worker.py`) | Processes each document off the request path | Celery worker; Redis is the broker |
| Scheduler | Every 5 minutes it requeues stuck documents; every hour it deletes files past retention | Celery beat |
| Database | Documents and extractions, audit log, LLM call log, policy chunks with embeddings | PostgreSQL 17 with pgvector |
| Review UI (`web/`) | Upload, the review queue, correcting and approving, the policy assistant | React app served by nginx, which adds the API key so the browser never holds it |
| n8n (`n8n/`) | Intake webhook and the scheduled review alert | n8n 3.5.7; the workflows are imported and published at startup |
| MCP server (`rcm/mcp_server.py`) | Gives an AI assistant tools to work the queue and ask about policy | stdio or streamable HTTP; it calls the API |

## Workflow map: one document

```mermaid
sequenceDiagram
    participant Src as UI or n8n
    participant API
    participant Redis
    participant W as Worker
    participant DB as PostgreSQL
    participant LLM as Claude (optional)
    participant P as Reviewer

    Src->>API: POST /documents (PDF)
    API->>API: Check it is a PDF of 10 MB or less, hash it with SHA-256
    alt Same file seen before
        API-->>Src: The existing document (duplicate: true)
    else New file
        API->>DB: Insert with status queued, write audit "uploaded"
        API->>Redis: process_document(id)
        API-->>Src: 202 queued
    end
    Redis->>W: Task (acknowledged only when finished)
    W->>DB: Status processing
    W->>W: Text layer, or OCR if none
    W->>W: Rules for the payer layout, then business rules
    opt Rules missing or failed, and LLM configured and under the daily limit
        W->>W: De-identify (names, IDs and dates become tokens)
        W->>LLM: Tokenised text, JSON schema
        LLM-->>W: JSON with tokens
        W->>W: Restore tokens, run the business rules again
        W->>DB: Log the call (tokens, cost, latency, outcome)
    end
    W->>DB: Status extracted or needs_review, with issues and steps; audit "processed"
    P->>API: Open the document (audit "viewed")
    P->>API: PUT /review with corrections
    API->>API: Run the business rules again; 422 with the issues if any still fail
    API->>DB: Status approved, audit "reviewed_and_approved" with the fields changed
    P->>API: GET /export/remittance.csv (audit "exported")
```

## Decision rules

| Situation | Result |
|---|---|
| Known layout, rules read everything, every business rule passes, OCR confidence of 80 or more | **Ready to post** (method `rules`) |
| Known layout but a business rule fails, or the rules could not finish | LLM if configured, otherwise **review** |
| Unknown layout | LLM if configured, otherwise **review** (issue `layout_unknown`) |
| LLM result passes every business rule | **Ready to post** (method `llm`) |
| LLM result fails a rule, or the model refused or returned bad JSON | **Review**, showing whichever draft has fewer issues |
| LLM rate limited or down | Retry 5 times with backoff (30 s, 60 s, ... up to 10 min), then **review** |
| LLM daily call limit reached | **Review**; the step log says why |
| OCR confidence under 80 | **Review**, even if every rule passes |
| A person's corrections fail a rule | Not saved; the UI shows the failing fields |

## Business rules (`rcm/validate.py`)

Every line must satisfy *allowed = paid + deductible + coinsurance + copay*, and allowed must not exceed billed. The rules also check:

- The four claim totals equal the sums of their lines.
- The NPI passes its check digit (Luhn over 80840 plus the first nine digits).
- The member ID and claim number match that payer's format.
- Codes look like CPT or HCPCS codes, and reason codes are group-reason pairs this team expects.
- A reduction from billed has a CO, OA or PI code that explains it.
- E/M visits are billed as one unit.
- Service dates fall on or before the payment date, and within a year of it.
- Required fields are present.

## PHI controls

| Control | Where |
|---|---|
| Names, member, claim and account numbers, and all dates become tokens before any model call; the token map never leaves the process | `rcm/phi.py`, `rcm/llm.py` |
| CI fails if any known PHI value survives into model-bound text (dev, test and fresh splits) | `rcm/evaluate_phi.py` |
| A test asserts that the mock API never receives the patient's name, IDs or service dates | `tests/test_phi_and_llm.py` |
| The MCP server masks identifiers and cuts dates to the month before anything reaches an assistant | `rcm/mcp_server.py` |
| Every view, file view, review, approval, export and requeue is written to `audit_log` with who and when | `rcm/api.py`, `rcm/worker.py` |
| Uploaded PDFs are deleted 30 days after approval (`RETENTION_DAYS`); the extraction is kept | `purge_files` task |
| The LLM is off unless a key is set, and a daily call limit caps spend | `LLM_DAILY_CALL_LIMIT` |
| The API key is held by nginx, not the browser | `web/nginx.conf.template` |

## Data model

- `documents`: id, filename, sha256 (unique), status, method, layout, text_source, ocr_confidence, extraction (jsonb), issues (jsonb), steps (jsonb), attempts, error, file_purged, timestamps.
- `audit_log`: document_id, actor, event, detail (jsonb), at.
- `llm_calls`: document_id, purpose (extract or answer), model, input and output tokens, latency_ms, cost_usd, outcome, request_id, and the number of PHI tokens replaced.
- `kb_chunks`: strategy, doc, title, section, content, embedding `vector(384)` (HNSW index), tsv (GIN index). Rebuilt by `python -m rcm.cli init`.

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `DATABASE_URL` | local compose database | PostgreSQL connection |
| `REDIS_URL` | `redis://127.0.0.1:6380/0` | Celery broker |
| `API_KEY` | `local-dev-key` in compose | Required in the `X-API-Key` header |
| `ANTHROPIC_API_KEY` | unset (LLM off) | Turns on the LLM fallback and the policy answers |
| `LLM_MODEL` | `claude-opus-5-5` | Model for extraction and answers |
| `LLM_EFFORT` | `low` | Effort setting sent with each call |
| `LLM_DAILY_CALL_LIMIT` | 200 | Extraction calls allowed per day |
| `RETENTION_DAYS` | 30 | Days after approval before the PDF is deleted |
| `KB_MIN_SIMILARITY` | 0.64 | Below this the policy assistant refuses |
| `NOTIFY_URL` | the stand-in sink | Where the n8n review alert posts (a Teams or Slack incoming webhook) |
