# Security & data-loss audit — MSME Invoice-to-Cash AI

Date: 2026-12-11. Scope: Django/DRF API, React frontend, legacy Django
templates, seed/entrypoint, Render/Vercel config, MCP tools. Method: manual
code review of every viewset/action + regression tests
(`backend/core/test_security_admin.py`, 24 tests). Suite after fixes:
77 Django tests + 8 pytest + 3 frontend smoke, ruff clean, frontend build OK.

## Fixed (critical / high)

| # | Severity | Finding | Evidence | Fix |
|---|---|---|---|---|
| 1 | Critical | Viewer role could PATCH/PUT any record (only create checked `can_write`) | `OrgScopedViewSet.perform_create` only | `perform_update` enforces write role; regression test |
| 2 | Critical | Any writer could DELETE invoices/payments/buyers (hard data loss, cascades) | `ModelViewSet` defaults | DELETE removed from all viewsets (405); no delete in admin panel |
| 3 | Critical | Payment webhook unauthenticated when `WEBHOOK_SECRET` unset — anyone could mark invoices paid | `payment_webhook` optional secret | Fail-closed: 503 without secret, constant-time compare, rate-limited |
| 4 | High | Confirm-match repeat/double-click double-applied payment | `confirm_match` no status check/lock | Row lock + status must be `suggested`, repeat → 409 |
| 5 | High | Re-extracting an invoice number overwrote a paid invoice's total/status | `update_or_create` in `ingest_invoice_text` | Refuses (409) if payments exist; paid data immutable via ingest |
| 6 | High | Cross-org FK injection (buyer/invoice of another org via serializer) | serializers `fields="__all__"` | Org-scoped FK validation in serializers |
| 7 | High | Mass assignment: `status=paid`, `amount_paid`, match fields writable | serializers | Those fields read-only; amounts validated > 0 / ≥ 0 |
| 8 | High | Seed reset demo-user passwords on every boot path if org missing (account hijack if real user owned that email); partial seed then skipped forever | `seed_demo` get_or_create + set_password | Non-destructive: skips if org OR demo usernames exist, atomic, demo users explicitly non-staff/non-superuser, `SEED_DEMO=0` gate |
| 9 | High | Webhook/apply-payment races + negative/over-balance amounts corrupting `amount_paid` | `apply_payment` unlocked increment | `select_for_update`, amount > 0 and ≤ balance, `amount_paid` recomputed from Payment rows |
| 10 | Medium | `approve_review` worked on any status, unvalidated fields, number collisions → 500/data overwrite | view action | Review-status only (409), field validation, collision → 409 |
| 11 | Medium | Follow-up approve worked on dismissed/approved drafts | view action | Draft-only (409), audited |
| 12 | Medium | No size limits: extraction text / CSV import (DoS, unbounded rows), CSV formula injection | `extract`, `import_csv` | 50k char extract cap, 256k/1000-row CSV cap, header/date/amount validation, formula-prefix neutralisation, skipped-row count |
| 13 | Medium | DEBUG defaulted ON if env missing | settings | Defaults OFF (fail closed); local dev sets `DJANGO_DEBUG=1` |
| 14 | Medium | No login/webhook rate limiting; JWT lifetimes implicit, no refresh blacklist | settings/urls | Throttles (login 60/min, webhook 60/min, anon/user), access 30m / refresh 1d, rotation + blacklist |
| 15 | Medium | Missing security headers/cookie flags; CSRF trusted `*.vercel.app`, ALLOWED_HOSTS `.onrender.com` | settings/render.yaml | nosniff, referrer-policy, frame DENY, secure cookies + HSTS in prod, exact hosts/origins in blueprint |
| 16 | Medium | Audit log gaps (role changes n/a, confirm/import/CRUD unlogged); Django-admin audit rows editable | views/admin.py | Audit on CRUD, confirm, import, approve, role change; AuditLog read-only in Django admin |
| 17 | Low | Legacy template views crashed (500) for users with no org | `_ctx` None | `no_org` page guard on all web views |
| 18 | Low | `draft_followup` level crash on non-integer / unbounded | view action | Validated 0–4 |

Checked and OK: org scoping on querysets + detail actions (cross-org → 404,
tested), CORS allowlist (exact + project regex, no credentials), React
escaping (no `dangerouslySetInnerHTML`), Django template autoescaping,
no raw SQL, no secrets in repo (demo password is intentional, labelled,
non-staff), health endpoint leaks nothing sensitive, MCP draft tool never
sends, buyer FK `PROTECT`.

## Accepted risks / demo limits (labelled, not hidden)

- **Ephemeral SQLite on Render free tier — the big data-loss risk.** Every
  redeploy/restart wipes the DB and reseeds demo data. Fine for a demo;
  **real data requires `DATABASE_URL` to Postgres (paid) + `SEED_DEMO=0`.**
  Admin → System panel shows this warning live.
- Demo credentials are public by design (`owner@demo.in/demo12345`) and the
  owner can change demo roles in the admin panel; last-owner/self-demotion
  guards prevent lockout, and reseeding restores state. Never reuse this
  pattern for real tenants.
- Throttling uses locmem cache per worker (no Redis on free tier), so
  effective limits are per-instance, not global. Add Redis for strict limits.
- JWTs in `localStorage` (XSS would expose them; mitigated by React
  escaping + no raw HTML sinks). HttpOnly-cookie auth is the upgrade path.
- No email verification / password reset / 2FA; account creation is
  seed/admin only. Password validators strengthened (min 10, common/numeric).
- `SECURE_SSL_REDIRECT` env-gated (platform health checks); HSTS on in prod.
- Audit log is append-only in app/admin UI but a DB-level attacker could
  still alter it; no external log shipping on free tier.
- Backups: none on free tier. Postgres plan + scheduled `pg_dump` needed
  before real customer data.

## Admin panel

- React: `/app/admin`, nav visible only when `current_user.is_owner`
  (from `/api/dashboard/`), sections: overview KPIs, members & roles,
  audit log, system info. No cards, mobile tables scroll horizontally.
- API (owner-only server-side, accountant/viewer → 403):
  `GET /api/admin/overview/`, `GET /api/admin/members/`,
  `PATCH /api/admin/members/<id>/role/` (audited, last-owner +
  self-demotion guards), `GET /api/admin/audit-logs/`,
  `GET /api/admin/system/` (no secrets).
- Django `/admin/` retained for staff only; demo users are not staff.
