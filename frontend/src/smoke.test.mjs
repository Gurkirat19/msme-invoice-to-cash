import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const app = readFileSync(new URL('./App.jsx', import.meta.url), 'utf8');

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
