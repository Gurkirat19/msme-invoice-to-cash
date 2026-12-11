import { demo } from './data.js';

// Split deploy: Vercel frontend -> Render backend via VITE_API_BASE_URL
// (e.g. https://msme-invoice-to-cash.onrender.com). Unset = same-origin.
const BASE = (import.meta.env.VITE_API_BASE_URL ||
              import.meta.env.VITE_API_BASE || '').replace(/\/$/, '');
const TOKEN_KEY = 'i2c-token';
const DEMO_KEY = 'i2c-demo';

export const auth = {
  token: () => localStorage.getItem(TOKEN_KEY),
  isDemo: () => localStorage.getItem(DEMO_KEY) === '1',
  setDemo: () => { localStorage.setItem(DEMO_KEY, '1'); localStorage.removeItem(TOKEN_KEY); },
  clear: () => { localStorage.removeItem(TOKEN_KEY); localStorage.removeItem(DEMO_KEY); },
};

async function req(path, options = {}) {
  const res = await fetch(`${BASE}${path}`, {
    ...options,
    headers: {
      'Content-Type': 'application/json',
      ...(auth.token() ? { Authorization: `Bearer ${auth.token()}` } : {}),
      ...(options.headers || {}),
    },
  });
  if (!res.ok) throw new Error(`${res.status} ${path}`);
  return res.status === 204 ? null : res.json();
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

/** Load everything the shell needs. Falls back to labelled demo data. */
export async function loadWorkspace() {
  if (auth.isDemo() || !auth.token()) return { ...demo, source: 'demo' };
  try {
    const [dashboard, invoices, buyers, transactions, followups, risks] = await Promise.all([
      req('/api/dashboard/'),
      req('/api/invoices/?page_size=100'),
      req('/api/buyers/?page_size=100'),
      req('/api/bank-transactions/?page_size=100'),
      req('/api/followups/?page_size=100'),
      req('/api/buyer-risk/'),
    ]);
    return {
      organization: dashboard.organization,
      currentUser: dashboard.current_user || null,
      dashboard,
      invoices: list(invoices),
      buyers: list(buyers),
      transactions: list(transactions),
      followups: list(followups),
      risks: list(risks).map((r) => ({
        buyer: r.buyer_name || r.buyer || 'Buyer',
        score: Math.round(r.score ?? 0),
        level: r.level || r.band || ((r.score ?? 0) >= 70 ? 'high' : (r.score ?? 0) >= 45 ? 'medium' : 'low'),
        reasons: (r.reasons || r.factors || []).map((f) =>
          typeof f === 'string' ? f : `${f.factor} (+${f.points})`),
      })),
      collections: demo.collections,
      source: 'api',
    };
  } catch {
    return { ...demo, source: 'demo' };
  }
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
