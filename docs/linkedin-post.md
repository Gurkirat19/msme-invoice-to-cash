# LinkedIn post draft — MSME Invoice-to-Cash AI

**Status: LIVE on Vercel + Render, links verified 2026-12-11. Awaiting Gurkirat approval of exact text before posting.**

---

₹8.1 lakh crore. That's how much Indian MSMEs have locked in delayed
payments — invoices clearing in ~73 days against a 45-day legal mandate.
Small businesses are financing their buyers for free.

So I built Invoice-to-Cash AI to attack exactly that:

🧾 Extract GST invoices with per-field confidence — uncertain ones go to
a human review queue, never silently into the ledger
🏦 Reconcile bank/UPI credits automatically, with idempotent webhooks so
retries never double-apply a payment
📊 Score buyer payment risk with named reasons, not a black box
✉️ Draft escalating follow-ups with a LangGraph agent — human-approved,
never auto-sent

Under the hood: Django + DRF (JWT, RBAC, org scoping), a FastAPI +
LangChain extraction service, an MCP server, Redis/Celery, React +
Ant Design frontend on Vercel, API on Render, GitHub Actions CI.

The part I'm proudest of: the eval harness. 29 gold invoices, 217 fields
scored field-by-field, CI fails below 90%. It's at 99.1% on that set (two known-hard fields deliberately kept failing) —
small and self-authored, so that means "no regressions on known formats,"
not magic. Every real failure becomes a new gold case.

406 tests passing. Demo data is fictional; the problem is not.

🔗 Live demo: https://msme-invoice-to-cash.vercel.app
💻 Code: https://github.com/Gurkirat19/msme-invoice-to-cash
Demo login: owner@demo.in / demo12345

If you run a small business drowning in receivables — or you're hiring
for Python / Backend / AI-ML roles — I'd love your feedback.

#Python #Django #FastAPI #LangChain #AI #MachineLearning #MSME #Fintech
#BuildInPublic #OpenToWork

---

## Notes for posting (delete before posting)

- Replace `https://msme-invoice-to-cash.vercel.app` and `https://github.com/Gurkirat19/msme-invoice-to-cash`; click both logged-out to
  verify. Warm up the Render backend first (free tier sleeps; first
  request can take ~30–60s) so visitors don't hit a cold start.
- Attach: dashboard screenshot (`docs/screenshots/dashboard.png`) or a
  short screen recording of extract → review → reconcile.
- Claims check: ₹8.1 lakh crore / 73 vs 45 days are sourced in the
  README; eval 100% is caveated in-post; AWS is NOT claimed (IaC written,
  not deployed); no user/revenue claims.
