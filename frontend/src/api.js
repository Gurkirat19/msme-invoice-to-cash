import { demo } from './data.js';

// Split deploy: Vercel frontend -> Render backend via VITE_API_BASE_URL
// (e.g. https://msme-invoice-to-cash.onrender.com). Unset = same-origin.
// `import.meta.env?.` (not `.env.`) so this module also imports cleanly
// under plain Node for the smoke tests, where Vite's env is absent.
const BASE = (import.meta.env?.VITE_API_BASE_URL ||
              import.meta.env?.VITE_API_BASE || '').replace(/\/$/, '');
const TOKEN_KEY = 'i2c-token';
const DEMO_KEY = 'i2c-demo';

// Render's free tier cold-starts can take ~30-50s, so the timeout must be
// generous; 60s still bounds a genuinely hung request instead of spinning
// forever. Callers may override per-request via `options.timeoutMs`.
export const REQUEST_TIMEOUT_MS = 60_000;

export const auth = {
  token: () => localStorage.getItem(TOKEN_KEY),
  isDemo: () => localStorage.getItem(DEMO_KEY) === '1',
  setDemo: () => { localStorage.setItem(DEMO_KEY, '1'); localStorage.removeItem(TOKEN_KEY); },
  clear: () => { localStorage.removeItem(TOKEN_KEY); localStorage.removeItem(DEMO_KEY); },
};

/**
 * Human-readable message for a failed API response. Pure/exported for tests.
 * Keeps the historical `${status} ${path}` prefix and appends the server's
 * detail when the body carries one (DRF `detail`, or field-error maps).
 */
export function apiErrorMessage(status, path, body) {
  let detail = '';
  if (typeof body === 'string') {
    detail = body.trim();
  } else if (body && typeof body === 'object') {
    if (typeof body.detail === 'string') detail = body.detail;
    else if (typeof body.message === 'string') detail = body.message;
    else if (typeof body.error === 'string') detail = body.error;
    else {
      // DRF validation shape: { field: ['msg', ...], ... }
      detail = Object.entries(body)
        .map(([field, msgs]) =>
          `${field}: ${Array.isArray(msgs) ? msgs.join(', ') : String(msgs)}`)
        .join('; ');
    }
  }
  // Never echo a whole HTML error page into a toast.
  if (detail.length > 300) detail = `${detail.slice(0, 297)}...`;
  return detail ? `${status} ${path}: ${detail}` : `${status} ${path}`;
}

export async function req(path, options = {}) {
  const { timeoutMs = REQUEST_TIMEOUT_MS, ...fetchOptions } = options;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  let res;
  try {
    res = await fetch(`${BASE}${path}`, {
      ...fetchOptions,
      signal: controller.signal,
      headers: {
        'Content-Type': 'application/json',
        ...(auth.token() ? { Authorization: `Bearer ${auth.token()}` } : {}),
        ...(options.headers || {}),
      },
    });
  } catch (err) {
    if (err?.name === 'AbortError') {
      throw new Error(
        `Request timed out after ${Math.round(timeoutMs / 1000)}s (${path}) — ` +
        'the API may be cold-starting; please retry.');
    }
    throw new Error(`Could not reach the API (${path}): ${err?.message || err}`);
  } finally {
    clearTimeout(timer);
  }
  if (res.status === 204) return null;
  const text = await res.text();
  let body = null;
  if (text) {
    try { body = JSON.parse(text); } catch { body = text; }
  }
  if (!res.ok) throw new Error(apiErrorMessage(res.status, path, body));
  return body;
}

export async function login(email, password) {
  const data = await req('/api/auth/token/', {
    method: 'POST',
    body: JSON.stringify({ username: email, password }),
  });
  localStorage.setItem(TOKEN_KEY, data.access);
  localStorage.removeItem(DEMO_KEY);
  return data;
}

const list = (d) => (Array.isArray(d) ? d : d?.results || []);

/**
 * Map one buyer-risk API row to the UI shape. Pure/exported for tests.
 * The API returns `factors: [{factor, points}, ...]` (older payloads used
 * plain-string `reasons`); both must become plain strings — rendering the
 * raw objects was the "[object Object]" bug. `band` is the API's name for
 * the UI's `level`; when neither is present the level is derived from the
 * score with the same 70/45 thresholds the backend uses.
 */
export function mapRisk(r) {
  const score = Math.round(r?.score ?? 0);
  return {
    buyer: r?.buyer_name || r?.buyer || 'Buyer',
    score,
    level: r?.level || r?.band || (score >= 70 ? 'high' : score >= 45 ? 'medium' : 'low'),
    reasons: (r?.reasons || r?.factors || []).map((f) => {
      if (typeof f === 'string') return f;
      if (f && typeof f === 'object') {
        const label = f.factor || f.reason || f.detail || f.label || 'risk factor';
        return f.points != null ? `${label} (+${f.points})` : String(label);
      }
      return String(f);
    }),
  };
}

/**
 * Load everything the shell needs. Falls back to labelled demo data.
 *
 * Partial-failure policy: the dashboard is essential (organisation +
 * current user), so if it fails the whole workspace falls back to the
 * labelled demo data, exactly as before. The list sections are loaded
 * with allSettled: one failing section degrades to an empty list (never
 * demo rows mixed into a live workspace — approve actions must not be
 * able to act on fictional ids) and is named in `warnings`/`partial`
 * so the UI can surface it. Previously a single hiccup on any endpoint
 * silently swapped the entire workspace to demo data.
 */
export async function loadWorkspace() {
  if (auth.isDemo() || !auth.token()) return { ...demo, source: 'demo' };
  let dashboard;
  try {
    dashboard = await req('/api/dashboard/');
  } catch {
    return { ...demo, source: 'demo' };
  }
  const sections = [
    ['invoices', '/api/invoices/?page_size=100'],
    ['buyers', '/api/buyers/?page_size=100'],
    ['transactions', '/api/bank-transactions/?page_size=100'],
    ['followups', '/api/followups/?page_size=100'],
    ['risks', '/api/buyer-risk/'],
  ];
  const settled = await Promise.allSettled(sections.map(([, path]) => req(path)));
  const warnings = [];
  const data = {};
  settled.forEach((result, i) => {
    const [name] = sections[i];
    if (result.status === 'fulfilled') {
      data[name] = list(result.value);
    } else {
      data[name] = [];
      warnings.push(name);
      console.warn(`loadWorkspace: ${name} failed to load`, result.reason);
    }
  });
  return {
    organization: dashboard.organization,
    currentUser: dashboard.current_user || null,
    dashboard,
    invoices: data.invoices,
    buyers: data.buyers,
    transactions: data.transactions,
    followups: data.followups,
    risks: data.risks.map(mapRisk),
    collections: demo.collections,
    source: 'api',
    partial: warnings.length > 0,
    warnings,
  };
}

export const actions = {
  extract: (text) => req('/api/invoices/extract/', { method: 'POST', body: JSON.stringify({ text }) }),
  approveReview: (id, body) => req(`/api/invoices/${id}/approve_review/`, { method: 'POST', body: JSON.stringify(body) }),
  confirmMatch: (id) => req(`/api/bank-transactions/${id}/confirm_match/`, { method: 'POST', body: '{}' }),
  importCsv: (csv) => req('/api/bank-transactions/import_csv/', { method: 'POST', body: JSON.stringify({ csv }) }),
  approveFollowup: (id) => req(`/api/followups/${id}/approve/`, { method: 'POST', body: '{}' }),
  draftFollowup: (invoiceId, level = 1) => req(`/api/invoices/${invoiceId}/draft_followup/`, { method: 'POST', body: JSON.stringify({ level }) }),
};

export const adminApi = {
  overview: () => req('/api/admin/overview/'),
  members: () => req('/api/admin/members/'),
  setRole: (id, role) => req(`/api/admin/members/${id}/role/`, { method: 'PATCH', body: JSON.stringify({ role }) }),
  auditLogs: () => req('/api/admin/audit-logs/?limit=100'),
  system: () => req('/api/admin/system/'),
};
