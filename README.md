# RCM Document AI

Reads insurance remittances (EOBs) for a medical billing team. Each document is either posted automatically or sent to a person, never posted wrong. Patient identifiers never reach a language model.

- **Extraction:** text layer or Tesseract OCR, then rules for each payer layout. Claude is the fallback for layouts the rules don't know, and it only ever sees de-identified text.
- **Validation decides:** business rules check every extraction, including the remittance arithmetic, NPI check digits, payer ID formats, reason codes and E/M units. A document that fails any rule goes to a review queue.
- **Background processing:** FastAPI, Celery and Redis, with retries and backoff when the LLM is rate limited, a requeue job for stuck documents, and file deletion after the retention period.
- **Review UI:** a React screen where people correct flagged fields and approve. Every view and change goes to an audit log.
- **Policy assistant:** RAG over payer manuals and billing SOPs, with pgvector and Postgres full-text hybrid search. Three chunking strategies were measured against each other. Answers cite their sources, and the assistant refuses questions the library doesn't cover.
- **Automation:** n8n workflows for intake (a webhook queues a PDF) and a review alert (a schedule posts to a Teams-style webhook).
- **MCP server:** lets an AI assistant work the review queue and look up policy, with patient identifiers masked.

All data is synthetic. Patients, payers and manuals are made up, and the documents are generated from a fixed seed, so every number below can be reproduced.

![Review screen](docs/screenshots/review.png)

## How a document flows

```mermaid
flowchart LR
    A[PDF in: UI upload or n8n webhook] --> B[API stores it, dedupes by SHA-256, queues a Celery task]
    B --> C{Text layer?}
    C -- yes --> D[pypdf layout text]
    C -- no, a scan --> E[Tesseract OCR]
    D --> F{Rules for this payer?}
    E --> F
    F -- yes --> G[Rule extraction]
    F -- no --> H
    G --> V1{Passes every business rule?}
    V1 -- yes --> P[Ready to post]
    V1 -- no --> H{LLM configured and under budget?}
    H -- yes --> I[De-identify: names, IDs, dates become tokens] --> J[Claude, JSON schema output] --> K[Restore tokens locally] --> V2{Passes every business rule?}
    V2 -- yes --> P
    V2 -- no --> R[Review queue]
    H -- no --> R
    R --> S[Person corrects flagged fields] --> V3{Passes every business rule?} -- yes --> T[Approved, exported as CSV]
    P --> T
```

[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) has the full workflow map, the decision rules, the data model and the configuration. [docs/USER_GUIDE.md](docs/USER_GUIDE.md) is the guide for the billing team.

## Results

All numbers come from `python -m rcm.evaluate`, `rcm.evaluate_phi` and `rcm.evaluate_rag`. CI runs them on every push and fails the build if a gate is missed.

The data is synthetic and has three splits:

- **dev:** used to write the rules.
- **test:** used to check them. It also contains Harbor Point, a fourth payer whose layout no rule was written for.
- **fresh:** generated after all tuning was finished and run once.

Half of each split is "scanned": rendered to an image, tilted, blurred, noised and JPEG-compressed.

### Extraction (rules only, no LLM)

| Split | Docs | Field accuracy, known layouts | Posted automatically | Sent to review | Silent errors |
|---|---|---|---|---|---|
| dev | 24 | 99.7% | 22 | 2 | 0 |
| test | 48 | 99.9% | 35 of 36 known | 13 (12 are Harbor Point) | 0 |
| fresh | 48 | 95.6% | 34 of 36 known | 14 (12 are Harbor Point) | 0 |

A **silent error** is a document posted automatically with any field wrong. That's the number that matters, because it's a billing error nobody looked at. On every split, every document that posted automatically was 100% correct, and every OCR misread was caught and sent to review.

Here is what got caught on the fresh split:

- A Northwind scan where OCR read a date as `42/18/2025`.
- A Cedar scan where two service lines ran together, so the totals no longer added up.

Fresh field accuracy is lower because those review documents count every field as wrong.

Digital PDFs take about 0.01 s each. Scans take about 1.6 s (p50), almost all of it OCR.

### PHI never reaches the model

| Split | Docs | PHI values checked | Found in text bound for the model |
|---|---|---|---|
| dev | 24 | 292 | 0 |
| test | 48 | 540 | 0 |
| fresh | 48 | 584 | 0 |

The check looks for each patient's first and last name, member ID, account number, claim number and every service date, in each format the layouts print them. Names are matched loosely (85% similarity), so an OCR misspelling still counts as a leak. CI fails on a single leak.

### Policy assistant: chunking compared

Test split: 20 answerable questions, each labelled with the passage that answers it.

| Chunking | Search | Hit@1 | Hit@5 | MRR | Text sent to the model per question |
|---|---|---|---|---|---|
| Whole document | hybrid | 75% | 95% | 0.83 | 15,623 chars |
| Fixed 800 chars, 150 overlap | hybrid | 65% | 80% | 0.70 | 3,826 chars |
| **Heading-aware sections** (used) | hybrid | **80%** | **95%** | **0.85** | **2,035 chars** |
| Heading-aware sections | vector only | 75% | 90% | 0.79 | 1,992 chars |

With only 8 short documents, whole-document retrieval already does well at hit@5, partly because 5 documents is most of the library. Heading-aware chunks match it while sending the model about 8 times less text, which means lower cost and latency and a model that is easier to keep on point. Fixed windows lose because the answer is often split across a window boundary.

Refusals are measured too. Questions outside the library are refused when the best match has similarity under 0.64, a threshold chosen on the dev questions. On test, that refuses 0 of 20 answerable questions but only 2 of 6 out-of-scope ones. Similarity alone is a weak gate for billing questions the library simply doesn't cover. The model's instruction to answer only from the excerpts is the second gate, and that was not measured (see below).

### What was measured against a mock, not a real model

No real Claude API call has been made in this project. The LLM path runs end to end in CI against `tests/mock_anthropic.py`, a fake API that answers in the real response format. It proves that:

- The request carries no PHI.
- Tokens round-trip back to real values.
- Schema JSON is validated.
- Rate limits are retried and refusals are handled.
- Nothing the model returns is posted unless it passes the business rules.

It does not tell you how accurate Claude is. The manual `llm-eval` job in CI runs the real model over the test split once an `ANTHROPIC_API_KEY` secret is added. That's about 13 calls with Claude Opus 5.5, under $1.

## Found and fixed along the way

- **The first PHI check leaked 10 identifiers on dev and 24 on test.** The name pattern missed single-letter middle initials, and OCR split long IDs in two (`BPM9681 12954`), so the ID patterns missed them. Both were fixed using dev. The test split was not a clean holdout after that, which is why the fresh split exists: it came out at 0.
- **Two silent errors on the test split:** OCR split a member ID and a claim number, and the rules read only the first half, which still passed every arithmetic check. There were two fixes. The rules now join a digit group split off after an ID. And payer member-ID and claim-number formats became business rules, because an ID with no check digit can still have the wrong length.
- **Postgres splits `CO-197` into `co` and `-197`,** so keyword search could never match a reason code. Codes are now indexed and queried joined up (`CO197`).
- **nginx cached the API container's IP** and returned 502s after the API restarted. It now resolves through Docker's DNS on each request.

## Run it

You need Docker.

```bash
docker compose up -d --build --wait                       # API :8000, UI :8088, worker, scheduler
docker compose --profile automation up -d --wait          # adds n8n :5678 and a stand-in Teams webhook
docker run --rm -v "$PWD":/app -w /app -u root rcm-document-ai:local python -m rcm.synth   # sample EOBs into data/generated
```

Then open http://localhost:8088 and upload PDFs from `data/generated/test`. Or post them to n8n:

```bash
curl -F "file=@data/generated/test/test-harbor-02.pdf" http://localhost:5678/webhook/eob-intake
curl -X POST http://localhost:5678/webhook/review-alert          # posts "N EOB(s) need review" to the sink
```

To turn on the LLM fallback, set `ANTHROPIC_API_KEY` in `.env` before `docker compose up`. It's off by default, so nothing leaves the machine. To try the path without a key, use `--profile mock-llm` with `ANTHROPIC_API_KEY=mock ANTHROPIC_BASE_URL=http://mock-llm:8765`.

### Tests and evaluations

```bash
docker compose up -d db
docker run --rm --network rcm-document-ai_default -v "$PWD":/app -w /app -u root \
  -e DATABASE_URL=postgresql://rcm:rcm-local-only@db:5432/rcm rcm-document-ai:local \
  sh -c "python -m rcm.synth && python -m pytest -q --cov && python -m rcm.evaluate --split test --llm off \
         && python -m rcm.evaluate_phi --split test && python -m rcm.cli init && python -m rcm.evaluate_rag --split test"
python tests/e2e_stack.py                                   # with the automation profile running
docker compose exec -T api python tests/e2e_mcp.py          # MCP server over stdio
cd web && npm ci && npx playwright test                     # review UI in a browser
```

### CI

[.github/workflows/ci.yml](.github/workflows/ci.yml) has three jobs:

- **Lint, tests and evaluation gates:**
  - ruff lint and format.
  - 50 pytest tests at 86% coverage, against a real PostgreSQL with pgvector.
  - The PHI gate (0 leaks).
  - The extraction gate (0 silent errors, at least 99% field accuracy on known layouts).
  - The LLM path against the mock.
  - The retrieval gate (hit@5 at least 90%).

  Every Python step runs inside the app image, so CI uses the same Tesseract build as production.
- **Full stack end to end:**
  - docker compose with n8n.
  - PDFs posted to the n8n webhook, processed by the Celery worker, and checked in PostgreSQL.
  - The review alert.
  - The MCP server over stdio.
  - Playwright driving the React UI to fix an OCR misread and approve it.
- **Real Claude evaluation:** manual only, because it costs money.

## Layout

```
rcm/
  synth.py           synthetic EOBs: 4 payer layouts, digital and scanned, with truth files
  textract.py        PDF text layer or Tesseract OCR
  extract_rules.py   rules per layout, with OCR-tolerant parsing
  validate.py        business rules that decide what posts automatically
  phi.py             de-identification (Presidio + patterns) and token restore
  llm.py             Claude fallback: schema output, refusals, retries, cost per call
  pipeline.py        the decision for one document
  worker.py          Celery tasks: process, requeue stuck, purge files after retention
  api.py             FastAPI: upload, review, approve, export, stats, ask
  kb.py              chunking, pgvector + full-text hybrid search, cited answers
  mcp_server.py      MCP tools with patient identifiers masked
  evaluate*.py       the measurements above
kb/                  the policy library (synthetic payer manuals and SOPs)
n8n/                 intake and review-alert workflows, imported at startup
web/                 React review UI and Playwright tests
tests/               pytest suite, mock Anthropic API, stack and MCP end-to-end scripts
```

## Not done

- **No real users, no real PHI.** Every document is synthetic and every patient is made up. The system has never processed a real EOB.
- **No real LLM measurement.** See above. Model accuracy, latency and cost are recorded per call but have only been seen from the mock.
- **No cloud deployment.** It runs in docker compose, locally and in GitHub Actions. It has not been deployed to Azure or anywhere else.
- **No Entra ID single sign-on.** The reviewer's name comes from a header the UI sends. Requests for the original PDF file can't carry it, so they're logged under the API's name.
- **No SonarQube.** The code-quality gate is ruff (including its security rules) plus a coverage threshold.
- **No LiteLLM or Langfuse here.** Calls go through the Anthropic SDK and are logged to Postgres. My [playwright-ai-test-triage](https://github.com/Vkn5712/playwright-ai-test-triage) and [bengaluru-rental-rag-agent](https://github.com/Vkn5712/bengaluru-rental-rag-agent) projects trace with Langfuse.
- **Narrow de-identification.** Presidio runs with the small spaCy model, and the pattern recognizers were written for these layouts. A new document type needs its own leak check before it goes anywhere near a model.
- **Single-page EOBs only.** No multi-claim remittances, no 835 EDI files, no bank statements.

## License

MIT
