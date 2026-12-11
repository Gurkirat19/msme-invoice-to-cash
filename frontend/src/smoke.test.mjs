import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

import { demo, inr, inrFull } from './data.js';
import {
  REQUEST_TIMEOUT_MS, apiErrorMessage, loadWorkspace, mapRisk, req,
} from './api.js';

const app = readFileSync(new URL('./App.jsx', import.meta.url), 'utf8');
const css = readFileSync(new URL('./styles.css', import.meta.url), 'utf8');
const apiSrc = readFileSync(new URL('./api.js', import.meta.url), 'utf8');

// --- original smoke checks -------------------------------------------------

test('no Ant Card component anywhere (card-free rule)', () => {
  assert.equal(/\bCard\b/.test(app.replace(/card-free|no cards/gi, '')), false);
});

test('all product routes present', () => {
  for (const route of ['invoices', 'extract', 'review', 'reconciliation', 'followups', 'buyers', 'admin']) {
    assert.ok(app.includes(`path="${route}"`), route);
  }
});

test('walkthrough has 7 steps', () => {
  assert.equal((app.match(/data-tour=|target: '\[data-tour=/g) || []).length >= 7, true);
});

test('admin route is owner-gated and wired to adminApi', () => {
  assert.ok(app.includes("key: '/app/admin'"));
  assert.ok(app.includes('ownerOnly: true'));
  for (const call of ['adminApi.overview()', 'adminApi.members()',
                      'adminApi.auditLogs()', 'adminApi.system()',
                      'adminApi.setRole(']) {
    assert.ok(app.includes(call), call);
  }
});

test('approve handlers call the API actions (review + follow-up)', () => {
  assert.ok(app.includes('actions.approveReview(inv.id'));
  assert.ok(app.includes('actions.approveFollowup(f.id'));
  assert.ok(app.includes('onClick={() => approve(inv)}'));
  assert.ok(app.includes('onClick={() => approve(f)}'));
  // Demo mode must not pretend to approve against the live API.
  assert.ok(app.includes("data.source === 'api'"));
  assert.ok(app.includes('Demo data — Django API not connected'));
});

// --- buyer-risk mapping (regression: "[object Object]" reasons) ------------

test('mapRisk turns factor objects into readable strings', () => {
  const mapped = mapRisk({
    buyer_name: 'Pune Auto Components', score: 82.4, band: 'high',
    factors: [
      { factor: '39 days overdue', points: 30 },
      { factor: 'single-buyer concentration', points: 18 },
    ],
  });
  assert.equal(mapped.buyer, 'Pune Auto Components');
  assert.equal(mapped.score, 82);
  assert.equal(mapped.level, 'high'); // band -> level
  assert.deepEqual(mapped.reasons,
    ['39 days overdue (+30)', 'single-buyer concentration (+18)']);
  for (const reason of mapped.reasons) {
    assert.equal(typeof reason, 'string');
    assert.ok(!reason.includes('[object Object]'));
    assert.ok(!reason.includes('undefined'));
  }
});

test('mapRisk passes plain-string reasons through untouched', () => {
  const mapped = mapRisk({
    buyer: 'Satara Agro Processors', score: 30, level: 'low',
    reasons: ['within terms', 'clean payment history'],
  });
  assert.deepEqual(mapped.reasons, ['within terms', 'clean payment history']);
  assert.equal(mapped.level, 'low');
});

test('mapRisk derives level from score at the 70/45 thresholds', () => {
  assert.equal(mapRisk({ score: 70 }).level, 'high');
  assert.equal(mapRisk({ score: 69 }).level, 'medium');
  assert.equal(mapRisk({ score: 45 }).level, 'medium');
  assert.equal(mapRisk({ score: 44 }).level, 'low');
  assert.equal(mapRisk({}).level, 'low');
  assert.equal(mapRisk({}).buyer, 'Buyer');
  assert.deepEqual(mapRisk({}).reasons, []);
});

test('mapRisk never emits [object Object]/undefined for odd factor shapes', () => {
  const mapped = mapRisk({
    score: 55,
    factors: [{ reason: 'slow payer' }, { detail: 'GST mismatch', points: 5 }, {}],
  });
  assert.deepEqual(mapped.reasons, ['slow payer', 'GST mismatch (+5)', 'risk factor']);
});

// --- demo data shape invariants ---------------------------------------------

const INVOICE_STATUSES = ['issued', 'part_paid', 'overdue', 'paid', 'review'];

test('demo invoices: balance arithmetic and status invariants', () => {
  const buyerIds = new Set(demo.buyers.map((b) => b.id));
  const numbers = new Set();
  for (const inv of demo.invoices) {
    assert.ok(INVOICE_STATUSES.includes(inv.status), `${inv.invoice_number}: ${inv.status}`);
    assert.ok(buyerIds.has(inv.buyer), `${inv.invoice_number}: unknown buyer`);
    assert.ok(!numbers.has(inv.invoice_number), `duplicate ${inv.invoice_number}`);
    numbers.add(inv.invoice_number);
    const total = Number(inv.total);
    const paid = Number(inv.amount_paid);
    const balance = Number(inv.balance);
    assert.ok(total > 0 && paid >= 0 && paid <= total, inv.invoice_number);
    assert.equal(balance, total - paid, `${inv.invoice_number}: balance != total - paid`);
    if (inv.status === 'paid') assert.equal(balance, 0, inv.invoice_number);
    if (inv.status === 'part_paid') assert.ok(paid > 0 && balance > 0, inv.invoice_number);
    if (inv.status === 'overdue') assert.ok(inv.days_overdue > 0, inv.invoice_number);
    assert.ok(inv.due_date >= inv.invoice_date, inv.invoice_number);
  }
});

test('demo dashboard: ageing buckets sum to outstanding, review queue matches', () => {
  const ageingTotal = Object.values(demo.dashboard.ageing)
    .reduce((sum, bucket) => sum + Number(bucket.amount), 0);
  assert.equal(ageingTotal, Number(demo.dashboard.outstanding));
  assert.equal(demo.dashboard.review_queue,
    demo.invoices.filter((i) => i.status === 'review').length);
});

test('demo risks: reasons are strings, levels match score bands', () => {
  for (const risk of demo.risks) {
    assert.ok(risk.score >= 0 && risk.score <= 100, risk.buyer);
    assert.ok(['high', 'medium', 'low'].includes(risk.level), risk.buyer);
    assert.equal(risk.level,
      risk.score >= 70 ? 'high' : risk.score >= 45 ? 'medium' : 'low', risk.buyer);
    assert.ok(Array.isArray(risk.reasons) && risk.reasons.length > 0, risk.buyer);
    for (const reason of risk.reasons) {
      assert.equal(typeof reason, 'string', `${risk.buyer}: ${String(reason)}`);
      assert.ok(!reason.includes('[object Object]'));
    }
  }
});

test('demo transactions/followups reference real invoices, reasons are strings', () => {
  const invoiceIds = new Set(demo.invoices.map((i) => i.id));
  for (const txn of demo.transactions) {
    assert.ok(['suggested', 'matched', 'unmatched'].includes(txn.status), txn.reference);
    assert.ok(txn.match_confidence >= 0 && txn.match_confidence <= 1, txn.reference);
    for (const reason of txn.match_reasons) assert.equal(typeof reason, 'string');
    if (txn.matched_invoice != null) assert.ok(invoiceIds.has(txn.matched_invoice));
  }
  for (const followup of demo.followups) {
    assert.ok(invoiceIds.has(followup.invoice), followup.subject);
    assert.ok(['draft', 'approved', 'sent'].includes(followup.status), followup.subject);
    assert.ok(followup.level >= 1 && followup.level <= 3, followup.subject);
  }
});

test('INR formatters', () => {
  assert.equal(inr(486200), '₹4.86L');
  assert.equal(inr(100000), '₹1L');
  assert.equal(inr(91900), '₹91,900');
  assert.equal(inr(0), '₹0');
  assert.equal(inrFull(1784200), '₹17,84,200');
});

// --- styles.css reveal regression -------------------------------------------
// Bug: sections stayed invisible because the reveal animation's hidden
// state was the base style. The base rule must be visible by default and
// the animation must end at opacity:1.

function ruleBody(selector) {
  const match = css.match(new RegExp(`\\${selector}\\s*\\{([^}]*)\\}`));
  assert.ok(match, `missing rule ${selector}`);
  return match[1];
}

test('reveal animation ends visible and base state is not opacity:0', () => {
  const reveal = ruleBody('.reveal');
  assert.ok(!/opacity\s*:\s*0(?![\d.])/.test(reveal),
    `.reveal base must not hide content: ${reveal}`);
  assert.ok(reveal.includes('animation:reveal-in'), reveal);
  assert.ok(/\bboth\b|\bforwards\b/.test(reveal),
    'reveal animation must retain its end state (fill both/forwards)');
  const keyframes = css.slice(css.indexOf('@keyframes reveal-in'));
  const end = keyframes.slice(0, keyframes.indexOf('\n'));
  assert.ok(/to\{[^}]*opacity:1/.test(end), `reveal-in must end visible: ${end}`);
  // Reduced-motion users get fully visible content immediately.
  assert.ok(css.includes('.reveal{opacity:1;transform:none}'));
  // Same invariant for route page transitions.
  const page = ruleBody('.page');
  assert.ok(!/opacity\s*:\s*0(?![\d.])/.test(page), `.page base hides content: ${page}`);
});

// --- api.js request handling -------------------------------------------------

test('apiErrorMessage includes server detail, keeps status/path prefix', () => {
  assert.equal(apiErrorMessage(403, '/api/dashboard/', { detail: 'no organization' }),
    '403 /api/dashboard/: no organization');
  assert.equal(apiErrorMessage(400, '/api/invoices/extract/',
    { text: ['This field is required.'] }),
  '400 /api/invoices/extract/: text: This field is required.');
  assert.equal(apiErrorMessage(500, '/api/health/', null), '500 /api/health/');
  assert.equal(apiErrorMessage(502, '/x/', 'Bad Gateway'), '502 /x/: Bad Gateway');
  const long = apiErrorMessage(500, '/x/', 'e'.repeat(1000));
  assert.ok(long.length < 340, 'long error bodies are truncated');
});

test('request timeout is bounded and generous enough for a cold start', () => {
  assert.ok(REQUEST_TIMEOUT_MS >= 30_000 && REQUEST_TIMEOUT_MS <= 120_000);
  assert.ok(apiSrc.includes('AbortController'));
});

// Stub localStorage + fetch around a callback, always restoring globals.
async function withApiStubs({ token = 'test-token', demoMode = false, fetchImpl }, fn) {
  const store = new Map();
  if (token) store.set('i2c-token', token);
  if (demoMode) store.set('i2c-demo', '1');
  const prevStorage = globalThis.localStorage;
  const prevFetch = globalThis.fetch;
  globalThis.localStorage = {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: (k) => store.delete(k),
  };
  globalThis.fetch = fetchImpl;
  try {
    return await fn();
  } finally {
    globalThis.localStorage = prevStorage;
    globalThis.fetch = prevFetch;
  }
}

const jsonResponse = (status, body) => ({
  status,
  ok: status >= 200 && status < 300,
  text: async () => (body == null ? '' : JSON.stringify(body)),
});

test('req surfaces the server detail from a JSON error body', async () => {
  await withApiStubs(
    { fetchImpl: async () => jsonResponse(403, { detail: 'no organization' }) },
    async () => {
      await assert.rejects(req('/api/dashboard/'),
        /403 \/api\/dashboard\/: no organization/);
    });
});

test('req aborts with a clear timeout error', async () => {
  const hangingFetch = (url, options) => new Promise((_, reject) => {
    options.signal.addEventListener('abort', () => {
      const err = new Error('aborted');
      err.name = 'AbortError';
      reject(err);
    });
  });
  await withApiStubs({ fetchImpl: hangingFetch }, async () => {
    await assert.rejects(req('/api/dashboard/', { timeoutMs: 20 }),
      /timed out.*cold-starting/);
  });
});

test('loadWorkspace: demo mode / no token returns labelled demo data', async () => {
  const mustNotFetch = async () => { throw new Error('fetch should not run'); };
  await withApiStubs({ token: null, demoMode: true, fetchImpl: mustNotFetch },
    async () => {
      const ws = await loadWorkspace();
      assert.equal(ws.source, 'demo');
      assert.equal(ws.organization, demo.organization);
    });
});

test('loadWorkspace: dashboard failure falls back to labelled demo data', async () => {
  await withApiStubs(
    { fetchImpl: async () => jsonResponse(401, { detail: 'token expired' }) },
    async () => {
      const ws = await loadWorkspace();
      assert.equal(ws.source, 'demo');
    });
});

test('loadWorkspace: one failing section degrades to empty + warning, rest stays live', async () => {
  const fetchImpl = async (url) => {
    if (url.includes('/api/dashboard/')) {
      return jsonResponse(200, {
        organization: 'Live Org',
        current_user: { username: 'owner@demo.in', role: 'owner' },
      });
    }
    if (url.includes('/api/buyer-risk/')) {
      return jsonResponse(200, [{
        buyer_name: 'Live Buyer', score: 81, band: 'high',
        factors: [{ factor: 'overdue', points: 40 }],
      }]);
    }
    if (url.includes('/api/followups/')) {
      return jsonResponse(500, { detail: 'boom' });
    }
    return jsonResponse(200, { results: [{ id: 1 }] });
  };
  await withApiStubs({ fetchImpl }, async () => {
    const ws = await loadWorkspace();
    assert.equal(ws.source, 'api');
    assert.equal(ws.organization, 'Live Org');
    assert.equal(ws.partial, true);
    assert.deepEqual(ws.warnings, ['followups']);
    assert.deepEqual(ws.followups, []); // empty, never demo rows in a live workspace
    assert.equal(ws.invoices.length, 1);
    assert.deepEqual(ws.risks, [{
      buyer: 'Live Buyer', score: 81, level: 'high', reasons: ['overdue (+40)'],
    }]);
  });
});
