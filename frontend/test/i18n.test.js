import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { messages, LOCALES, DEFAULT_LOCALE, translate } from '../src/i18n.js';
import { MODULES, GROUPS, REPORT_NAMES, ROLES, VIEWS, IMPORT_KINDS, endpointFor, can, canView } from '../src/modules.js';

test('all locales have identical, complete key sets (600+)', () => {
  const reference = Object.keys(messages.en).sort();
  assert.ok(reference.length >= 600, `expected 600+ keys, got ${reference.length}`);
  for (const loc of LOCALES) {
    assert.deepEqual(Object.keys(messages[loc]).sort(), reference, `locale ${loc} key parity`);
    for (const [key, value] of Object.entries(messages[loc])) {
      assert.equal(typeof value, 'string', `${loc}.${key} is a string`);
      assert.ok(value.trim().length > 0, `${loc}.${key} is non-empty`);
    }
  }
});
test('default locale is Arabic (RTL) and translate falls back safely', () => {
  assert.equal(DEFAULT_LOCALE, 'ar');
  assert.equal(translate('ar', 'view_dashboard'), messages.ar.view_dashboard);
  assert.equal(translate('fr', 'view_dashboard'), messages.fr.view_dashboard);
  assert.equal(translate('xx', 'view_dashboard'), messages.en.view_dashboard);
  const html = readFileSync(new URL('../index.html', import.meta.url), 'utf8');
  assert.match(html, /<html lang="ar" dir="rtl">/);
  const app = readFileSync(new URL('../src/App.jsx', import.meta.url), 'utf8');
  assert.match(app, /document\.documentElement\.dir = locale === 'ar' \? 'rtl' : 'ltr'/);
});
test('Arabic and French are actually translated, not copies of English', () => {
  const keys = Object.keys(messages.en);
  for (const loc of ['ar', 'fr']) {
    const same = keys.filter((k) => messages[loc][k] === messages.en[k]);
    assert.ok(same.length / keys.length < 0.08, `${loc}: ${same.length} untranslated: ${same.join(',')}`);
  }
});
test('every module, group, field, option, role, report and view has a label', () => {
  const required = [];
  for (const r of Object.keys(MODULES)) required.push(`module_${r}`);
  for (const g of GROUPS) required.push(`group_${g.id}`);
  for (const mod of Object.values(MODULES)) {
    for (const f of mod.fields) {
      required.push(`field_${f.name}`);
      for (const o of f.options || []) {
        required.push(f.name === 'status' ? `status_${o}` : f.name === 'role' ? `role_${o}` : `opt_${o}`);
      }
    }
  }
  for (const r of ROLES) required.push(`role_${r}`);
  for (const r of REPORT_NAMES) required.push(`report_${r.replace(/-/g, '_')}`);
  for (const v of VIEWS) required.push(`view_${v.replace(/-/g, '_')}`, `view_${v.replace(/-/g, '_')}_sub`);
  for (const k of IMPORT_KINDS) required.push(`module_${k}`);
  const missing = [...new Set(required)].filter((k) => !(k in messages.en));
  assert.deepEqual(missing, [], `missing i18n keys: ${missing.join(', ')}`);
});
test("every static t('key') used in App.jsx exists", () => {
  const src = readFileSync(new URL('../src/App.jsx', import.meta.url), 'utf8');
  const used = new Set([...src.matchAll(/(?<![A-Za-z])t\('([a-zA-Z0-9_]+)'\)/g)].map((m) => m[1]));
  for (let i = 1; i <= 6; i += 1) { used.add(`f${i}t`); used.add(`f${i}d`); }
  for (let i = 1; i <= 5; i += 1) { used.add(`w${i}t`); used.add(`w${i}d`); }
  for (let i = 1; i <= 4; i += 1) { used.add(`q${i}`); used.add(`a${i}`); }
  const missing = [...used].filter((k) => !(k in messages.en));
  assert.deepEqual(missing, [], `App.jsx uses missing keys: ${missing.join(', ')}`);
});
test('procurement resources and kebab endpoints are complete', () => {
  const expected = ['tenders', 'bids', 'tasks', 'partners', 'partner_contacts', 'partner_evaluations',
    'contracts', 'products', 'product_groups', 'stock_levels', 'catalogs', 'catalog_items',
    'purchase_requests', 'purchase_request_items', 'purchase_orders', 'purchase_order_items',
    'receivings', 'purchase_returns', 'ap_invoices', 'ap_receipts', 'projects', 'project_estimates',
    'project_spends', 'fixed_assets', 'warehouses', 'warehouse_transfers', 'write_offs',
    'inventorizations', 'documents', 'messages', 'notifications', 'approvals', 'departments',
    'cost_centers', 'branches', 'users', 'roles', 'tags', 'user_groups'];
  assert.deepEqual(Object.keys(MODULES).sort(), [...expected].sort());
  assert.equal(endpointFor('purchase_requests'), '/resources/purchase-requests');
  assert.equal(endpointFor('ap_invoices'), '/resources/supplier-invoices');
});
test('permission-aware navigation by role and explicit permissions', () => {
  assert.equal(canView({ role: 'admin' }, 'settings'), true);
  assert.equal(canView({ role: 'requester' }, 'settings'), false);
  assert.equal(canView({ role: 'requester' }, 'purchase-requests'), true);
  assert.equal(can({ role: 'approver' }, 'purchase_requests.approve'), true);
  assert.equal(can({ role: 'purchaser' }, 'purchase_requests.approve'), false);
  assert.equal(can({ role: 'requester', permissions: ['analytics.read'] }, 'analytics.read'), true);
  assert.equal(can({ role: 'requester', permissions: ['tenders.*'] }, 'tenders.award'), true);
  assert.equal(can(null, 'tenders.read'), false);
  assert.equal(can(null, '*'), true);
});
