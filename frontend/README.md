# Invoice-to-Cash — React frontend

React 18 + Vite + Ant Design 5 (dark algorithm, custom tokens) + React Router.

## Design rules (owner-mandated)
- **Card-free.** The Ant Design `Card` component is not used anywhere
  (enforced by `src/smoke.test.mjs`). Layout is full-bleed sections divided
  by hairline rules, an inline KPI strip (figures divided by vertical
  rules), dense full-width tables, list rows and split panes.
- Dark theme throughout, no white backgrounds; subtle depth via shadows
  and layering, not floating panels.
- Animations, route transitions with progress bar, 7-step guided
  walkthrough (spotlight, keyboard/touch, localStorage dismissal,
  re-launch from sidebar), mobile bottom nav, no horizontal overflow,
  `prefers-reduced-motion` respected.

## Template attribution
Layout structure (fixed sider + header + content shell, stat row,
chart/table composition, billing-style detail) is adapted from
**Creative Tim's Muse Ant Design Dashboard** (MIT License,
https://github.com/creativetimofficial/muse-ant-design-dashboard).
Patterns were re-implemented in modern React/antd 5 with an original
dark visual identity; no template code, branding or assets were copied.
Component-state polish references nicoburniske/muse-frontend (no code
copied). Anti-slop critique/audit guidance: pbakaus/impeccable.

## Data: API vs demo
- With the Django API running, sign in (seeded `owner@demo.in` /
  `demo12345`) for **live data** via JWT: dashboard, invoices, buyers,
  bank transactions, follow-ups, buyer risk; actions (extract, approve
  review, confirm match, import CSV, approve/draft follow-up) call the API.
- If the API is unreachable, or via "Explore with demo data" / `/app?demo=1`,
  the console opens with **clearly labelled demo data** so static
  preview/deploy still works.
- API base: `VITE_API_BASE` env (default same-origin; Vite dev proxies
  `/api` to `127.0.0.1:8000`). Django CORS allows local Vite origins via
  `CORS_ALLOWED_ORIGINS`.

## Run
```bash
npm install
npm run dev        # http://127.0.0.1:5173 (proxies /api to Django :8000)
npm run build      # dist/ (~1.1 MB, 343 KB gzip)
npm run preview    # http://127.0.0.1:4173
npm test           # smoke tests incl. card-free rule
```
Serve `dist/` from any static host, or point Django/WhiteNoise at it;
set `VITE_API_BASE` at build time if the API is on another origin.
The legacy Django-template UI remains under `/app/` on the backend;
this React app is the primary frontend.
