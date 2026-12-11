# Design critique — Invoice-to-Cash frontend (pre-redesign)

Method: Impeccable critique/audit playbooks (heuristic scoring, anti-pattern
scan) applied to landing + dashboard screenshots and templates, 2026-12-11.
Owner's verdict: "its ai slop frontend". He is right; here's why, specifically.

## Scores (0–10, landing / dashboard)
| Heuristic | Landing | Dashboard | Note |
|---|---|---|---|
| Identity / memorability | 2 | 3 | Could be any AI SaaS; nothing Indian, financial, or ledger-like |
| Hierarchy | 5 | 6 | Headline works; dashboard KPI row competes with itself |
| Typography | 3 | 4 | Inter everywhere = default costume; no display voice |
| Colour | 3 | 4 | Emerald-on-near-black is the current template uniform |
| Layout originality | 2 | 4 | Centred hero + pill buttons; standard sidebar + 4 KPI cards |
| Depth / motion honesty | 3 | 4 | Floating chips + aurora orbs are confetti, not physical depth |
| Data legibility | — | 7 | Tables/ageing read well; keep this |
| Accessibility | 6 | 6 | Contrast mostly ok; small muted text borderline |

## Anti-patterns found (ranked fixes)
1. **Template hero stack**: pill eyebrow badge → giant centred headline →
   gradient-highlighted number → two pill buttons. The single most
   recognisable AI-landing composition. → Replace with an editorial,
   left-aligned, ledger-ruled composition.
2. **Floating glass chips + aurora orbs + grid floor**: decoration with no
   referent in the product's world. → Depth must be physical: paper stack,
   offset shadows, a tilted ledger sheet.
3. **Generic emerald gradient identity**: logo tile, buttons, bars, badges
   all the same mint gradient. → One ink, one metal (brass), stamp red for
   overdue, sage for paid. Flat colour, no gradients on text or buttons.
4. **Inter + rounded-square icon tiles** above feature headings; cards in
   cards in the hero mock. → Serif display face (Fraunces) + mono figures;
   features as ruled ledger entries with folio numbers, no icon tiles.
5. **Dashboard = 4 identical KPI cards** with glow corners. → A single
   ledger summary strip divided by rules (accounting style), figures in
   mono, overdue stamped, not glowing.
6. **Copy voice is fine, presentation isn't**: "73 days / law says 45" is a
   strong, specific claim buried in a generic layout. Keep the words,
   change the stage.

## What to keep
Real seeded numbers, ageing bars, explainable risk list, audit activity,
dense readable tables, dark theme, reduced-motion respect, demo creds on
login. Structure borrowed from admin-dashboard conventions (stat row,
chart + rail, billing two-column) is sound — identity is the problem.

## Redesign direction (one sentence)
**The night ledger**: a bahi-khata account book after hours — deep
bottle-green ink, brass rules, warm ivory type, serif display headlines,
mono figures, rubber-stamp status marks, and paper-stack depth.

---

# Polish + audit pass — 2026-12-11 (Impeccable polish/audit/harden/adapt)

Owner chose "keep polishing the frontend first" over push/deploy. Identity
preserved ("night ledger"); this pass is refinement, not redesign. Every
page screenshotted desktop (1440) + mobile (390) from the seeded app and
inspected; two iteration rounds from what the screenshots showed.

## Audit health score
| # | Dimension | Before | After | Key finding |
|---|---|---|---|---|
| 1 | Accessibility | 2/4 | 3/4 | `--ink-3` was 4.33:1 on panel (AA fail, small text); no skip link; charts/risk scores unlabelled |
| 2 | Performance | 2/4 | 3/4 | Google Fonts dependency (rendered as fallbacks in sandbox); no preload |
| 3 | Theming | 3/4 | 4/4 | Token system coherent; hard-coded values now only in print/scrollbar |
| 4 | Responsive | 2/4 | 4/4 | Mobile page-level horizontal overflow on dashboard/invoices/detail (grid blowout) |
| 5 | Implementation integrity | 3/4 | 4/4 | Detector: templates clean; CSS 3 warnings (1 intentional, 2 false positives) |
| **Total** | | **12/20** | **18/20** | Excellent band (minor polish) |

## Findings fixed
- **P1 Contrast**: `--ink-3` #857d68 → #9a917a (4.33:1 → 5.66:1 on panel).
- **P1 Mobile overflow**: shell grid sized by table/nav min-content.
  `minmax(0,1fr)` + `min-width:0` guards; wide tables/nav now scroll
  inside their containers. Verified `overflow-x: false` on all pages,
  desktop + mobile.
- **P1 Fonts**: self-hosted subset woff2 (Fraunces + italic, Inter,
  IBM Plex Mono 400–700; ~217 KB total, ₹ glyph verified in every file)
  with @font-face + preload; OFL 1.1 licences in `static/core/fonts/`.
  `document.fonts` reports all faces `loaded` with no network — the
  intended serif/mono now render in screenshots, offline and on deploy.
- **P2 Keyboard/ARIA**: skip link (first Tab stop, verified), stronger
  focus-visible, `aria-current` on nav + invoice filters, table
  `scope="col"`, chart/risk-score/ledger-preview `role="img"` labels,
  form hints via `aria-describedby`, login errors `role="alert"`,
  44px nav/filter touch targets.
- **P2 Motion**: staggered reveal choreography (IO + 1.6s safety net,
  no-JS never hides content), lerped ledger tilt, ageing-bar/column
  grow animations; `prefers-reduced-motion` verified (hero opacity 1,
  no transform), tilt stands down on touch.
- **P2 Details**: SVG favicon (₹ in brass double frame), OG/Twitter meta
  + 1200×630 og image from the real landing screenshot, theme-color,
  in-identity 404 ("This page isn't in the ledger", verified 404),
  print stylesheet (paper invoice/evidence pack: chrome hidden, ink on
  white), themed scrollbar, selection colour kept, placeholder/disabled/
  error form states, long-content hardening (`overflow-wrap`, capped
  source pane, balanced headings).
- **P3 Screenshot iteration**: login folio overlapped logo sub-line →
  spacing fixed; reconciliation table cramped (badge/date/amount
  wrapping) → wider grid share, 700px min table, nowrap badges/figures;
  mobile KPI strip 1-column at 390px → 2-column until 340px; mobile nav
  scroll fade mask; detector `side-tab` on nav active state → full
  border treatment.

## Detector (read-only)
All 12 templates: `[]` zero findings. CSS: 3 warnings —
`side-tab` on `.source` (the brass ledger margin rule; intentional
identity element, documented exception) and `overused-font` ×2 for
Fraunces/Inter @font-face declarations (false positives: self-hosted
faces are the design system, not a default).

## Verification
- 53 Django tests OK + 8 pytest passed = 61, ruff clean, eval 100.00%
  (gate 90%) — unchanged. Frontend/templates/CSS/JS only.
- Final screenshots: landing, dashboard, invoices, mobile-dashboard in
  `docs/screenshots/`, rendered with self-hosted fonts, visually
  inspected after the last change.
