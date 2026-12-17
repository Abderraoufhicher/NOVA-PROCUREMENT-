import { LOCALE_TAGS } from './i18n.js';
export const round2 = (n) => { const x = Number(n) || 0; return Math.sign(x) * Math.round(Math.abs(x) * 100 + 1e-9) / 100; };
export function groupBy(rows = [], key, order = []) {
  const map = new Map(order.map((k) => [k, []]));
  for (const row of rows) { const k = row?.[key] ?? 'other'; if (!map.has(k)) map.set(k, []); map.get(k).push(row); }
  return [...map.entries()].map(([name, items]) => ({ name, items, count: items.length }));
}
export const countBy = (rows = [], key) => groupBy(rows, key).filter((g) => g.count > 0)
  .map(({ name, count }) => ({ label: String(name), value: count }));
export const sumBy = (rows = [], key) => round2(rows.reduce((a, r) => a + (Number(r?.[key]) || 0), 0));
export function sumGrouped(rows = [], groupKey, valueKey) {
  return groupBy(rows, groupKey).map((g) => ({
    label: String(g.name), value: sumBy(g.items, valueKey), count: g.count,
  })).sort((a, b) => b.value - a.value);
}
// Line/cart maths: quantity x price, optional tax % and discount %.
export function lineTotal({ quantity = 0, unit_price = 0, estimated_price, price, tax_rate = 0 } = {}) {
  const unit = Number(unit_price ?? estimated_price ?? price) || 0;
  const base = (Number(quantity) || 0) * unit;
  return round2(base * (1 + (Number(tax_rate) || 0) / 100));
}
export function cartTotals(items = [], { taxRate = 0, discountAmount = 0 } = {}) {
  const subtotal = round2(items.reduce((a, i) =>
    a + (Number(i.quantity) || 0) * (Number(i.unit_price ?? i.estimated_price ?? i.price) || 0), 0));
  const tax = round2(items.reduce((a, i) => {
    const base = (Number(i.quantity) || 0) * (Number(i.unit_price ?? i.estimated_price ?? i.price) || 0);
    return a + base * ((Number(i.tax_rate ?? taxRate) || 0) / 100);
  }, 0));
  const discount = round2(discountAmount);
  return { subtotal, tax_amount: tax, discount_amount: discount, total: round2(subtotal + tax - discount) };
}
export const budgetUsage = (spent, budget) => {
  const b = Number(budget) || 0; const s = Number(spent) || 0;
  return { spent: round2(s), budget: round2(b), remaining: round2(b - s),
    ratio: b > 0 ? s / b : 0, over: b > 0 && s > b };
};
// Older-vs-newer comparison used by analytics.
export function comparePeriods(newer, older) {
  const n = Number(newer) || 0; const o = Number(older) || 0;
  return { newer: round2(n), older: round2(o), delta: round2(n - o),
    change: o !== 0 ? (n - o) / Math.abs(o) : (n === 0 ? 0 : null) };
}
export function periodSplit(rows = [], dateKey, boundary) {
  const cut = boundary instanceof Date ? boundary : new Date(boundary);
  const newer = []; const older = [];
  for (const r of rows) {
    const d = new Date(r?.[dateKey] || r?.created_at || '');
    if (Number.isNaN(d.getTime())) continue;
    (d >= cut ? newer : older).push(r);
  }
  return { newer, older };
}
export function agingBuckets(invoices = [], today = new Date()) {
  const buckets = { current: 0, d1_30: 0, d31_60: 0, d61_90: 0, d90_plus: 0 };
  for (const inv of invoices) {
    if (['paid', 'cancelled'].includes(inv.status)) continue;
    const due = inv.due_date ? new Date(inv.due_date) : null;
    const outstanding = Math.max(0, (Number(inv.total_amount) || 0) - (Number(inv.paid_amount) || 0));
    if (!due || Number.isNaN(due.getTime()) || due >= today) { buckets.current += outstanding; continue; }
    const days = Math.floor((today - due) / 86400000);
    if (days <= 30) buckets.d1_30 += outstanding;
    else if (days <= 60) buckets.d31_60 += outstanding;
    else if (days <= 90) buckets.d61_90 += outstanding;
    else buckets.d90_plus += outstanding;
  }
  return Object.fromEntries(Object.entries(buckets).map(([k, v]) => [k, round2(v)]));
}
export const bidScore = (bid = {}) => {
  if (bid.total_score != null) return Number(bid.total_score) || 0;
  const t = Number(bid.technical_score); const c = Number(bid.commercial_score);
  if (Number.isNaN(t) && Number.isNaN(c)) return 0;
  return round2((Number.isNaN(t) ? 0 : t) * 0.6 + (Number.isNaN(c) ? 0 : c) * 0.4);
};
export const rankBids = (bids = []) => [...bids]
  .sort((a, b) => bidScore(b) - bidScore(a) || (Number(a.bid_amount) || 0) - (Number(b.bid_amount) || 0));
export function isExpiringSoon(dateStr, days = 30, today = new Date()) {
  if (!dateStr) return false;
  const d = new Date(dateStr); if (Number.isNaN(d.getTime())) return false;
  const diff = (d - today) / 86400000; return diff >= 0 && diff <= days;
}
export const isExpired = (dateStr, today = new Date()) => {
  if (!dateStr) return false; const d = new Date(dateStr);
  return !Number.isNaN(d.getTime()) && d < today;
};
export const isLowStock = (row = {}) => {
  const avail = Number(row.quantity_available ?? row.quantity_on_hand);
  const min = Number(row.min_level ?? row.reorder_level);
  return !Number.isNaN(avail) && !Number.isNaN(min) && min > 0 && avail <= min;
};
export function toCsv(rows = [], columns = []) {
  const esc = (v) => {
    const s = v == null ? '' : String(v);
    return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
  };
  const head = columns.map((c) => esc(c.label ?? c.key)).join(',');
  const body = rows.map((r) => columns.map((c) => esc(r?.[c.key])).join(','));
  return [head, ...body].join('\n');
}
// Minimal RFC-4180-ish CSV parser for the import screen (quotes, commas, CRLF).
export function parseCsv(text = '') {
  const rows = []; let row = []; let cell = ''; let quoted = false;
  const src = String(text).replace(/^\uFEFF/, '');
  for (let i = 0; i < src.length; i += 1) {
    const ch = src[i];
    if (quoted) {
      if (ch === '"') { if (src[i + 1] === '"') { cell += '"'; i += 1; } else quoted = false; }
      else cell += ch;
    } else if (ch === '"') quoted = true;
    else if (ch === ',') { row.push(cell); cell = ''; }
    else if (ch === '\n' || ch === '\r') {
      if (ch === '\r' && src[i + 1] === '\n') i += 1;
      row.push(cell); cell = '';
      if (row.some((c) => c.trim() !== '')) rows.push(row);
      row = [];
    } else cell += ch;
  }
  row.push(cell);
  if (row.some((c) => c.trim() !== '')) rows.push(row);
  if (!rows.length) return { headers: [], records: [] };
  const headers = rows[0].map((h) => h.trim());
  const records = rows.slice(1).map((r) =>
    Object.fromEntries(headers.map((h, i) => [h, (r[i] ?? '').trim()])));
  return { headers, records };
}
export function fmtMoney(locale, amount, currency = 'USD') {
  const n = Number(amount) || 0;
  try {
    return new Intl.NumberFormat(LOCALE_TAGS[locale] || 'en-US',
      { style: 'currency', currency: currency || 'USD', maximumFractionDigits: 2 }).format(n);
  } catch { return `${n.toFixed(2)} ${currency || ''}`.trim(); }
}
export const fmtNumber = (locale, amount) =>
  new Intl.NumberFormat(LOCALE_TAGS[locale] || 'en-US', { maximumFractionDigits: 2 }).format(Number(amount) || 0);
export function fmtPercent(locale, value) {
  const n = Number(value) || 0;
  return new Intl.NumberFormat(LOCALE_TAGS[locale] || 'en-US',
    { style: 'percent', maximumFractionDigits: 1 }).format(Math.abs(n) > 1 ? n / 100 : n);
}
export function fmtDate(locale, value) {
  if (!value) return '—';
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return String(value);
  return new Intl.DateTimeFormat(LOCALE_TAGS[locale] || 'en-US',
    { year: 'numeric', month: 'short', day: 'numeric' }).format(d);
}
