import { test } from 'node:test';
import assert from 'node:assert/strict';
import { cartTotals, lineTotal, budgetUsage, comparePeriods, periodSplit, agingBuckets,
  rankBids, bidScore, isLowStock, isExpiringSoon, toCsv, parseCsv, sumGrouped, fmtMoney } from '../src/utils.js';

test('cart and line totals include tax and discount', () => {
  assert.equal(lineTotal({ quantity: 3, unit_price: 10, tax_rate: 10 }), 33);
  const t = cartTotals([
    { quantity: 2, unit_price: 50, tax_rate: 10 },
    { quantity: 1, estimated_price: 20 },
  ], { discountAmount: 5 });
  assert.deepEqual(t, { subtotal: 120, tax_amount: 10, discount_amount: 5, total: 125 });
});
test('budget usage flags over-budget', () => {
  assert.equal(budgetUsage(80, 100).ratio, 0.8);
  assert.equal(budgetUsage(120, 100).over, true);
  assert.equal(budgetUsage(10, 0).ratio, 0);
});
test('older vs newer comparison and period split', () => {
  assert.deepEqual(comparePeriods(150, 100), { newer: 150, older: 100, delta: 50, change: 0.5 });
  assert.equal(comparePeriods(10, 0).change, null);
  const { newer, older } = periodSplit([
    { order_date: '2026-01-05' }, { order_date: '2026-03-05' }, { order_date: 'bad' },
  ], 'order_date', '2026-02-01');
  assert.equal(newer.length, 1); assert.equal(older.length, 1);
});
test('payables aging buckets outstanding amounts only', () => {
  const today = new Date('2026-06-15T00:00:00Z');
  const b = agingBuckets([
    { status: 'approved', due_date: '2026-06-20', total_amount: 100, paid_amount: 0 },
    { status: 'approved', due_date: '2026-06-01', total_amount: 100, paid_amount: 40 },
    { status: 'overdue', due_date: '2026-01-01', total_amount: 50, paid_amount: 0 },
    { status: 'paid', due_date: '2026-01-01', total_amount: 999, paid_amount: 999 },
  ], today);
  assert.equal(b.current, 100); assert.equal(b.d1_30, 60); assert.equal(b.d90_plus, 50);
});
test('bid ranking prefers score, then lower price', () => {
  const ranked = rankBids([
    { id: 1, bid_amount: 90, technical_score: 80, commercial_score: 80 },
    { id: 2, bid_amount: 120, technical_score: 95, commercial_score: 90 },
    { id: 3, bid_amount: 80, technical_score: 80, commercial_score: 80 },
  ]);
  assert.deepEqual(ranked.map((b) => b.id), [2, 3, 1]);
  assert.equal(bidScore({ total_score: 77 }), 77);
});
test('low stock and expiring helpers', () => {
  assert.equal(isLowStock({ quantity_available: 3, min_level: 5 }), true);
  assert.equal(isLowStock({ quantity_available: 30, min_level: 5 }), false);
  const today = new Date('2026-06-15T00:00:00Z');
  assert.equal(isExpiringSoon('2026-07-01', 30, today), true);
  assert.equal(isExpiringSoon('2026-12-01', 30, today), false);
});
test('CSV export escapes and import parses quoted cells', () => {
  const csv = toCsv([{ name: 'A, "B"', qty: 2 }], [{ key: 'name', label: 'Name' }, { key: 'qty', label: 'Qty' }]);
  assert.equal(csv, 'Name,Qty\n"A, ""B""",2');
  const parsed = parseCsv('name,quantity,note\r\n"Widget, large",3,"say ""hi"""\nGadget,1,\n');
  assert.deepEqual(parsed.headers, ['name', 'quantity', 'note']);
  assert.equal(parsed.records[0].name, 'Widget, large');
  assert.equal(parsed.records[0].note, 'say "hi"');
  assert.equal(parsed.records.length, 2);
});
test('grouped sums and money formatting', () => {
  const g = sumGrouped([{ p: 'a', v: 10 }, { p: 'a', v: 5 }, { p: 'b', v: 30 }], 'p', 'v');
  assert.deepEqual(g[0], { label: 'b', value: 30, count: 1 });
  assert.match(fmtMoney('en', 12.5, 'USD'), /\$12\.50/);
  assert.ok(fmtMoney('ar', 12.5, 'USD').length > 0);
});
