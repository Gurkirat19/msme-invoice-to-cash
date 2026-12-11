# Invoice-to-Cash AI — MSME receivables, collected on time

Indian MSMEs have roughly **₹8.1 lakh crore locked in delayed payments**;
the average invoice clears in **~73 days** against the **45-day** payment
mandate in the MSMED Act, and over **2,56,892** delayed-payment claims have
been filed on the MSME Samadhaan portal. Small businesses are financing
their buyers for free. This product attacks that directly:

**Extract** every GST invoice with auditable confidence → **reconcile**
bank/UPI credits automatically → **score** buyer payment risk with reasons →
**draft** escalating follow-ups (human-approved, never auto-sent) →
**escalate** with an evidence trail.

![Landing](docs/screenshots/landing.png)
![Dashboard](docs/screenshots/dashboard.png)

Dark, card-free React + Ant Design UI (layout DNA adapted from Creative
Tim's Muse Ant Design Dashboard, MIT — see `frontend/README.md`):
animated money-flow rail, route transitions, guided walkthrough tour,
mobile bottom nav, self-hosted fonts, respects `prefers-reduced-motion`.
Demo data is fictional; landing numbers match the seeded demo workspace.

## Admin panel & security

Owner-only in-app admin at `/app/admin` (overview, members & roles with
last-owner/self-demotion guards, audit log, system info; server-side
owner check on `/api/admin/*`). Full security + data-loss audit:
[docs/security-audit.md](docs/security-audit.md) — including the honest
demo limit: free-tier SQLite is ephemeral, use Postgres + `SEED_DEMO=0`
for real data.

## Live demo

- **Frontend (Vercel):** https://msme-invoice-to-cash.vercel.app
- **Backend API (Render):** https://msme-invoice-to-cash.onrender.com · health: `/api/health/`

Demo login (fictional seeded workspace): `owner@demo.in` / `demo12345`
(also `accountant@demo.in`, `viewer@demo.in` for the RBAC demo).
Note: the free Render backend sleeps when idle, so the first request
after a quiet period can take ~30–60s to wake.

### Deployment architecture (Vercel + Render, split)

```
Browser ──> Vercel (React/Vite static, frontend/, SPA rewrites)
              │  VITE_API_BASE_URL (build-time env)
              ▼
            Render (Django API, Dockerfile.web, gunicorn on $PORT)
              │  CORS allowlist: msme-invoice-to-cash*.vercel.app
              ▼
            SQLite demo DB (reseeded on boot) / Postgres via DATABASE_URL
```

Deploy order (matters — the frontend needs the backend URL at build time):

1. **Backend first (Render):** New → Blueprint → this repo (`render.yaml`:
   free Docker service, `Dockerfile.web`, health check `/api/health/`,
   `DJANGO_DEBUG=0`, generated `DJANGO_SECRET_KEY`/`WEBHOOK_SECRET`).
   Wait for `/api/health/` to return 200; copy the service URL.
2. **Frontend (Vercel):** import this repo, **Root Directory `frontend`**,
   framework Vite (see `frontend/vercel.json`: build `npm run build`,
   output `dist`, SPA rewrites). Set env `VITE_API_BASE_URL` to the
   Render URL (Production + Preview), then deploy.
3. **Verify live:** open the Vercel URL, log in with the demo account,
   confirm data loads from the API (not demo fallback). If the Vercel
   project name differs, update backend `CORS_ALLOWED_ORIGINS` /
   `CORS_ALLOWED_ORIGIN_REGEX` to the exact domain and redeploy Render.
4. Update the Live demo links above with the real URLs.

Honest demo limits: Render free-tier disk is ephemeral, so the demo uses
SQLite reseeded idempotently on every boot (`entrypoint.sh`: migrate +
`seed_demo`) — demo data resets on redeploy/restart, and Celery runs in
eager mode (no Redis worker). For real use set `DATABASE_URL` (Postgres)
and `REDIS_URL`; no code changes needed. A single-service alternative
(Django also serving the built SPA) is in `./Dockerfile`.

## Quickstart (keyless, 2 minutes)

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
cd backend
../.venv/bin/python manage.py migrate
../.venv/bin/python manage.py seed_demo
../.venv/bin/python manage.py runserver
# http://127.0.0.1:8000  ·  owner@demo.in / demo12345
# also accountant@demo.in and viewer@demo.in (same password, RBAC demo)
```

AI microservice (optional locally — Django falls back to the shared parser):

```bash
.venv/bin/uvicorn ai_service.main:app --port 8001
AI_SERVICE_URL=http://127.0.0.1:8001 .venv/bin/python backend/manage.py runserver
```

Full stack (PostgreSQL + Redis + Celery worker + AI service):

```bash
docker compose up --build   # http://127.0.0.1:8000
```

## Architecture

```mermaid
flowchart LR
    U[MSME owner / accountant] -->|React UI on Vercel| DJ[Django + DRF API on Render<br/>JWT auth · RBAC · org scoping]
    DJ --> PG[(PostgreSQL<br/>SQLite fallback)]
    DJ -->|extract| AI[FastAPI AI service<br/>LangChain LCEL chain]
    AI -->|keyless fallback| RP[Rules parser<br/>GSTIN/HSN/CGST/SGST/IGST]
    AI -.->|optional keys| LLM[LLM structured output]
    AI -.->|optional| LF[Langfuse tracing]
    DJ --> RD[(Redis cache + broker)]
    RD --> CW[Celery worker<br/>extract · reconcile · follow-ups]
    BANK[Bank / UPI CSV + webhooks] -->|idempotent| DJ
    DJ --> AG[LangGraph follow-up agent<br/>assess → compose → guardrail]
    MCP[MCP clients<br/>Claude Code / Cursor] -->|stdio JSON-RPC| MS[mcp_server.py]
    MS --> DJ
    CI[GitHub Actions] -->|lint + 406 tests + eval gate| DJ
```

## What's inside

- **Django + DRF core** — JWT auth, organization scoping with
  owner/accountant/viewer RBAC, buyers, invoices, payments, bank
  transactions, follow-ups, audit log. PostgreSQL via `DATABASE_URL`,
  SQLite fallback.
- **Extraction (LangChain)** — FastAPI microservice running an LCEL chain:
  `PromptTemplate → RunnableLambda(engine) → Pydantic schema validation`.
  Keyless deterministic engine handles Indian GST formats (GSTIN pairs, HSN,
  CGST/SGST/UTGST/IGST, lakh/crore amounts, Indian digit grouping, multiple
  date formats). Per-field confidence + arithmetic cross-checks
  (total = taxable + taxes) route uncertain invoices to a **human review
  queue** instead of the ledger. LLM engine swaps in behind the same chain
  when a key is configured; Langfuse tracing hooks are no-op without keys.
- **Eval harness (the centerpiece)** — 29 hand-written gold invoices
  (incl. deliberately known-hard messy cases), 217 fields scored
  field-by-field; CI fails below 90% accuracy. See measured results
  below, including the honest caveat.
- **Reconciliation** — bank/UPI CSV import, matching by exact/part amount,
  UTR/reference containing invoice number, payer-name similarity and date
  window, each suggestion with confidence + reasons; human confirms before
  money moves. Payment webhook is **idempotent** (replays never
  double-apply).
- **Ageing + DSO + buyer risk** — ageing buckets, days-sales-outstanding,
  and an explainable rule-based risk score where every point names its
  factor (a black-box ML score would not be trusted for credit decisions at
  this data scale — deliberate tradeoff).
- **Follow-up agent (LangGraph)** — assess → compose → guardrail graph;
  tone escalates from friendly nudge to MSMED-Act/Samadhaan final notice by
  days overdue. Drafts only; approval is always human.
- **MCP server** — stdio JSON-RPC exposing `list_overdue_invoices`,
  `buyer_risk`, `draft_followup`, `reconciliation_status` to MCP clients.
- **Redis + Celery** — async extraction/reconciliation/follow-up drafting;
  eager-mode + locmem fallbacks keep demo/tests infrastructure-free.
- **CI/CD** — GitHub Actions: ruff, Django tests, AI/eval tests, eval gate.
- **AWS path (not yet deployed)** — SAM template (API Gateway + Lambda AI
  service, S3 documents, DynamoDB idempotency) and ECS Fargate mapping in
  [`infra/`](infra/README.md). Stated plainly: written, not deployed.

## Measured results (this repo, run locally)

| Check | Result |
|---|---|
| Django test suite | **197 tests, OK** (parser, ageing, risk, reconciliation matching edges, RBAC/tenant isolation, JWT expiry/tamper, webhook idempotency, CSV dedupe/malformed rows, bad-input 400/404/409 handling, MCP tools, web UI, admin panel, security/data-loss regressions) |
| AI service + parser edge tests (pytest) | **187 passed** (Indian formats, lakh/crore, GST splits, malformed/unicode/huge input, Lambda event shapes) |
| Frontend smoke tests | **22 passed** (api mapping, demo invariants, reveal-visibility + [object Object] regressions) |
| Python coverage | **86%** overall (services 100%, parser 99%, tasks 97%, views 75%; measured locally with coverage.py) |
| Local load check | ~133–146 req/s health, ~67–70 req/s dashboard (200 req @ concurrency 10, dev server/SQLite/loopback — see `docs/load-testing.md`, not a production claim) |
| Extraction eval | **215/217 fields = 99.08%** on 29 gold invoices incl. known-hard cases (gate: 90%) |
| Lint | ruff clean |

**Honest caveat on the eval number:** the gold set is small and
self-authored, so 99.08% means "no regressions on known formats", not
"perfect on real-world OCR". Two known-hard fields deliberately fail
(unlabelled letterhead seller name, HSN table column) and stay visible
in CI. The harness is the point: every real extraction failure becomes
a new gold case, and CI blocks regressions. Messy OCR/PDF ingestion is
roadmap, not a claim.

## API

```
POST /api/auth/token/                 JWT login
GET  /api/invoices/                   org-scoped, paginated
POST /api/invoices/extract/           {text} -> extracted invoice (201)
POST /api/invoices/{id}/approve_review/
POST /api/invoices/{id}/draft_followup/
POST /api/bank-transactions/import_csv/   {csv} -> imported + suggestions
POST /api/bank-transactions/{id}/confirm_match/
POST /api/followups/{id}/approve/
GET  /api/dashboard/                  outstanding, overdue, ageing, DSO
GET  /api/buyer-risk/                 explainable scores
POST /api/webhooks/payment/           idempotent payment events
GET  /api/health/
AI service: GET /health · GET /metrics · POST /extract
```

## Design tradeoffs & failure modes

- **Rules-first extraction, LLM behind the same schema.** GST invoices are
  highly structured; deterministic parsing is free, fast, testable and
  auditable. The LLM earns its place on messy layouts — and when both run,
  money-field disagreement forces review rather than trusting either.
- **Confidence is a routing signal, not decoration.** Low confidence or a
  failed arithmetic check means a human sees source-vs-fields side by side.
  The failure mode we refuse is a silently wrong ledger.
- **Reconciliation suggests, humans confirm** below near-certain matches;
  part-payments are first-class. Webhook idempotency keys make gateway
  retries safe.
- **Explainable risk over ML risk** until there is labelled repayment data
  at scale; factors are shown in the UI as chips with point values.
- **Agent guardrail node** exists so "never auto-send" is architecture,
  not a comment.
- Known limits: text/CSV ingestion only (no OCR yet), single-currency INR,
  follow-up sending is approval + manual channel (no WhatsApp/email
  provider wired), risk score is heuristic, DSO uses a 90-day window.

## Roadmap

1. PDF/photo OCR ingestion feeding the same extraction chain + eval set
   grown from real failures.
2. WhatsApp follow-up delivery with approval, payment-link generation.
3. Tally/GST portal import, e-invoice IRN validation.
4. Learned buyer-risk model once repayment labels exist, benchmarked
   against the rule baseline.
5. AWS ECS/SAM deploy — then, and only then, claim it. (Render demo
   deploy is configured via `render.yaml`; AWS remains not deployed.)

## Repo layout

```
backend/        Django project (config + core app: models, services,
                tasks, views, templates, static design system, tests)
ai_service/     FastAPI + LangChain extraction service, Lambda handler
extraction/     shared deterministic GST invoice parser
eval/           gold set + field-accuracy harness (CI gate)
mcp_server.py   MCP stdio server
infra/          AWS SAM template + deployment notes (not yet deployed)
docs/screenshots/  landing / dashboard / invoices (real seeded UI)
frontend/       React + Ant Design UI (Vite; card-free, dark)
docker-compose.yml · Dockerfile (prod, Render) · Dockerfile.web/.ai
render.yaml     Render Blueprint (backend API, free tier)
frontend/vercel.json  Vercel config (SPA rewrites, Vite build)
.github/workflows/ci.yml
```

## Credits

- Dashboard layout patterns adapted from **Creative Tim's Muse Ant
  Design Dashboard** (MIT) — structure only, re-implemented in React 18 +
  Ant Design 5; no template code or assets copied. See
  `frontend/README.md`.
- Anti-slop design critique/audit guidance: **pbakaus/impeccable**.
- Component-state/token discipline reference: nicoburniske/muse-frontend.
- Fonts: Fraunces, Inter, IBM Plex Mono (SIL OFL 1.1, self-hosted).

## License

MIT — see [LICENSE](LICENSE).
