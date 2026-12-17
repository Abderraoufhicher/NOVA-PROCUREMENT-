import React, { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react';
import { api, ApiError, API_BASE, getToken, setToken, extractToken, extractUser, extractCompany, identityLaunchUrl } from './api.js';
import { translate, LOCALES, LOCALE_NAMES, DEFAULT_LOCALE } from './i18n.js';
import { MODULES, GROUPS, VIEWS, VIEW_TABS, REPORT_NAMES, IMPORT_KINDS, ROLES, endpointFor, can, canView } from './modules.js';
import { fmtMoney, fmtNumber, fmtPercent, fmtDate, countBy, sumBy, sumGrouped, cartTotals, lineTotal,
  budgetUsage, comparePeriods, periodSplit, agingBuckets, rankBids, bidScore, isExpiringSoon,
  isExpired, isLowStock, toCsv, parseCsv, round2 } from './utils.js';

const Ctx = createContext(null);
const useCtx = () => useContext(Ctx);
const LOCALE_KEY = 'nova_procurement_locale';
const CART_KEY = 'nova_procurement_cart';
const USER_KEY = 'nova_procurement_user';

function errText(t, e) {
  if (e instanceof ApiError) {
    const map = { network: 'errorNetwork', timeout: 'errorTimeout', unauthorized: 'errorUnauthorized',
      forbidden: 'errorForbidden', not_found: 'errorNotFound', validation: 'errorValidation',
      conflict: 'errorConflict', server: 'errorServer' };
    if (e.kind === 'network' || e.kind === 'timeout') return t(map[e.kind]);
    return e.message && !/^HTTP \d+$/.test(e.message) ? e.message : t(map[e.kind] || 'errorGeneric');
  }
  return e?.message || t('errorGeneric');
}
const isDown = (e) => e instanceof ApiError && (e.kind === 'network' || e.kind === 'timeout');
const is404 = (e) => e instanceof ApiError && e.kind === 'not_found';

export function normalizeList(data) {
  if (Array.isArray(data)) return data;
  if (!data || typeof data !== 'object') return [];
  for (const k of ['items', 'results', 'data', 'records', 'rows']) {
    if (Array.isArray(data[k])) return data[k];
  }
  return [];
}
const qs = (params = {}) => {
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== '' && v != null) p.set(k, v);
  const s = p.toString(); return s ? `?${s}` : '';
};
// Normalize UI resource fields to the backend's canonical domain schema.
function toApiResourcePayload(resource, body) {
  if (!body || typeof body !== 'object') return body;
  const p = { ...body };
  if (resource === 'stock_levels') {
    if (p.quantity_on_hand != null) p.quantity = p.quantity_on_hand;
    if (p.min_level != null) p.min_quantity = p.min_level;
    if (p.max_level != null) p.max_quantity = p.max_level;
    delete p.quantity_on_hand; delete p.quantity_available; delete p.min_level; delete p.max_level;
  }
  if (resource === 'bids' || resource === 'partner_evaluations') {
    if (p.partner_id != null) p.supplier_id = p.supplier_id ?? p.partner_id;
  }
  if (resource === 'catalogs') {
    if (p.partner_id != null) p.supplier_id = p.supplier_id ?? p.partner_id;
  }
  if (resource === 'purchase_orders' || resource === 'purchase_returns' || resource === 'ap_invoices') {
    if (p.partner_id != null) p.supplier_id = p.supplier_id ?? p.partner_id;
  }
  if (resource === 'ap_invoices') {
    p.name = p.name || p.invoice_number || '';
    p.code = p.code || p.invoice_number || '';
    p.invoice_date = p.invoice_date || p.issue_date;
    if (p.total_amount == null && (p.subtotal != null || p.tax_amount != null))
      p.total_amount = Number(p.subtotal || 0) + Number(p.tax_amount || 0);
    delete p.invoice_number; delete p.issue_date; delete p.subtotal; delete p.tax_amount;
  }
  if (resource === 'ap_receipts') {
    p.invoice_id = p.invoice_id ?? p.ap_invoice_id;
    p.name = p.name || p.reference || '';
    p.code = p.code || p.reference || '';
    p.date = p.date || p.payment_date;
    delete p.ap_invoice_id; delete p.reference; delete p.payment_date;
  }
  return p;
}
function fromApiResourceRows(resource, rows) {
  if (resource === 'stock_levels') return rows.map((r) => ({ ...r,
    quantity_on_hand: r.quantity ?? 0,
    quantity_available: Math.max(0, Number(r.quantity || 0) - Number(r.quantity_reserved || 0)),
    min_level: r.min_quantity ?? r.min_level ?? 0, max_level: r.max_quantity ?? r.max_level ?? 0,
  }));
  if (resource === 'ap_invoices') return rows.map((r) => ({ ...r,
    invoice_number: r.code || r.invoice_number || r.name,
    partner_id: r.supplier_id ?? r.partner_id, issue_date: r.invoice_date || r.issue_date,
  }));
  if (resource === 'ap_receipts') return rows.map((r) => ({ ...r,
    reference: r.code || r.reference || r.name, ap_invoice_id: r.invoice_id ?? r.ap_invoice_id,
    payment_date: r.date || r.payment_date,
  }));
  return rows;
}
// Generic CRUD is served by the backend's canonical /resources router.
async function crud(method, resource, { id, body, params } = {}) {
  const path = `${endpointFor(resource)}${id != null ? `/${id}` : ''}${method === 'GET' ? qs(params) : ''}`;
  if (method === 'GET') return api.get(path);
  if (method === 'POST') return api.post(path, toApiResourcePayload(resource, body));
  if (method === 'PATCH') return api.patch(path, toApiResourcePayload(resource, body));
  if (method === 'DELETE') return api.del(path);
  throw new Error(`Unsupported CRUD method: ${method}`);
}
const listResource = async (resource, params) => fromApiResourceRows(resource,
  normalizeList(await crud('GET', resource, { params })));
// Domain action: POST /api/<resource>/<id>/<action>; fall back to a status PATCH.
const ACTION_STATUS = { approve: 'approved', reject: 'rejected', submit_request: 'submitted',
  archive_request: 'archived', send_order: 'sent', confirm_order: 'confirmed', cancel_order: 'cancelled',
  archive_order: 'archived', publish: 'published', close: 'closed', award: 'awarded',
  award_bid: 'awarded', reject_bid: 'rejected', evaluate: 'under_review', complete_task: 'completed',
  activate_contract: 'active', terminate_contract: 'terminated', approve_invoice: 'approved',
  pay_invoice: 'paid', ship_transfer: 'in_transit', receive_transfer: 'received',
  approve_write_off: 'approved', complete_count: 'completed' };
async function domainAction(resource, id, action, body = {}) {
  const kebab = action.replace(/_/g, '-');
  try { return await api.post(`/${resource.replace(/_/g, '-')}/${id}/${kebab}`, body); }
  catch (e) {
    if (is404(e) && ACTION_STATUS[action]) {
      return crud('PATCH', resource, { id, body: { status: ACTION_STATUS[action], ...body } });
    }
    throw e;
  }
}
function parseHash() {
  const raw = window.location.hash.replace(/^#\/?/, '');
  const [pathPart, queryPart] = raw.split('?');
  return { parts: pathPart.split('/').filter(Boolean), params: new URLSearchParams(queryPart || '') };
}
const navigate = (path) => { window.location.hash = path; };
const moduleKey = (r) => `module_${r}`;
const viewKey = (v) => `view_${v.replace(/-/g, '_')}`;

function useFetch(fn, deps = []) {
  const [state, setState] = useState({ data: null, error: null, loading: true });
  const [tick, setTick] = useState(0);
  const reload = useCallback(() => setTick((x) => x + 1), []);
  useEffect(() => {
    let alive = true;
    setState((s) => ({ ...s, loading: true }));
    fn().then((data) => { if (alive) setState({ data, error: null, loading: false }); })
      .catch((error) => { if (alive) setState({ data: null, error, loading: false }); });
    return () => { alive = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, tick]);
  return { ...state, reload };
}
function useResource(resource, params) {
  const key = JSON.stringify(params || {});
  const { data, error, loading, reload } = useFetch(
    () => listResource(resource, params), [resource, key]);
  return { rows: data || [], error, loading, reload };
}
function useResources(names) {
  const { data, error, loading, reload } = useFetch(async () => {
    const out = {}; let firstErr = null;
    await Promise.all(names.map(async (n) => {
      try { out[n] = await listResource(n); } catch (e) { out[n] = []; firstErr = firstErr || e; }
    }));
    if (firstErr && names.every((n) => !out[n].length)) out.__error = firstErr;
    return out;
  }, [names.join(',')]);
  return { data: data || {}, error: data?.__error || error, loading, reload };
}

function LanguageSelector() {
  const { locale, setLocale } = useCtx();
  return (
    <label className="lang-select">
      <span className="sr-only">{translate(locale, 'language')}</span>
      <select value={locale} onChange={(e) => setLocale(e.target.value)} aria-label={translate(locale, 'language')}>
        {LOCALES.map((l) => <option key={l} value={l}>{LOCALE_NAMES[l]}</option>)}
      </select>
    </label>
  );
}
function Logo({ onClick }) {
  const { t } = useCtx();
  return (
    <button type="button" className="logo" onClick={onClick}>
      <span className="logo-mark" aria-hidden="true">N</span>
      <span className="logo-text">{t('brand')}</span>
    </button>
  );
}
function ErrorBanner({ error, onRetry }) {
  const { t } = useCtx();
  if (!error) return null;
  if (isDown(error)) return (
    <div className="banner banner-warn" role="alert">
      <strong>{t('offlineTitle')}</strong><span>{t('offlineHint')}</span>
      {onRetry && <button className="btn btn-ghost btn-sm" onClick={onRetry}>{t('retry')}</button>}
    </div>);
  return (
    <div className="banner banner-error" role="alert">
      <span>{errText(t, error)}</span>
      {onRetry && <button className="btn btn-ghost btn-sm" onClick={onRetry}>{t('retry')}</button>}
    </div>);
}
const GOOD = ['active', 'approved', 'paid', 'completed', 'received', 'awarded', 'confirmed', 'accepted',
  'in_stock', 'cleared', 'read', 'converted', 'renewed', 'authorized', 'posted', 'inspected'];
const WARN = ['pending', 'draft', 'submitted', 'pending_approval', 'under_review', 'open', 'in_progress',
  'planned', 'published', 'clarification', 'evaluation', 'sent', 'requested', 'waiting', 'unread',
  'partially_paid', 'partially_received', 'low_stock', 'expiring', 'on_hold', 'in_transit', 'shortlisted',
  'recorded', 'committed', 'idle', 'in_maintenance', 'full', 'overstock'];
const BAD = ['rejected', 'cancelled', 'expired', 'failed', 'suspended', 'blocked', 'overdue', 'terminated',
  'disputed', 'out_of_stock', 'lost', 'escalated', 'blacklisted'];
function StatusBadge({ value }) {
  const { t } = useCtx();
  if (!value) return <span className="muted">—</span>;
  const cls = GOOD.includes(value) ? 'badge-good' : BAD.includes(value) ? 'badge-bad'
    : WARN.includes(value) ? 'badge-warn' : 'badge-neutral';
  const label = t(`status_${value}`) !== `status_${value}` ? t(`status_${value}`) : value;
  return <span className={`badge ${cls}`}>{label}</span>;
}
export function recordTitle(row) {
  if (!row) return '—';
  return row.title || row.name || row.reference || row.invoice_number || row.contract_number
    || row.subject || row.sku || row.code || (row.id != null ? `#${row.id}` : '—');
}
const SECRET_KEY = /(password|hash|secret|token|signature_data)/i;
function formatValue(locale, t, field, value, currency) {
  if (value == null || value === '') return '—';
  if (field?.type === 'checkbox' || typeof value === 'boolean') return value ? t('yes') : t('no');
  if (field?.type === 'money') return fmtMoney(locale, value, currency);
  if (field?.type === 'number') return fmtNumber(locale, value);
  if (field?.type === 'date' || field?.type === 'datetime') return fmtDate(locale, value);
  if (field?.name === 'status') return t(`status_${value}`) !== `status_${value}` ? t(`status_${value}`) : String(value);
  if (field?.type === 'select') {
    const k = field.name === 'role' ? `role_${value}` : `opt_${value}`;
    return t(k) !== k ? t(k) : String(value);
  }
  return String(value);
}
function BarChart({ data, labelFn }) {
  const { locale } = useCtx();
  const max = Math.max(1, ...data.map((d) => Math.abs(d.value)));
  if (!data.length) return <p className="muted">—</p>;
  return (
    <div className="bars">
      {data.slice(0, 10).map((d) => (
        <div className="bar-row" key={d.label}>
          <span className="bar-label" title={d.label}>{labelFn ? labelFn(d.label) : d.label}</span>
          <span className="bar-track"><span className="bar-fill" style={{ width: `${Math.max(2, Math.abs(d.value) / max * 100)}%` }} /></span>
          <span className="bar-value">{fmtNumber(locale, d.value)}</span>
        </div>))}
    </div>);
}
const DONUT_COLORS = ['#4f46e5', '#f59e0b', '#0ea5e9', '#334155', '#e11d48', '#65a30d', '#7c3aed', '#0d9488'];
function Donut({ data, labelFn }) {
  const total = data.reduce((a, d) => a + Math.max(0, d.value), 0);
  if (!total) return <p className="muted">—</p>;
  let acc = 0;
  const stops = data.map((d, i) => {
    const start = acc / total * 360; acc += Math.max(0, d.value);
    return `${DONUT_COLORS[i % DONUT_COLORS.length]} ${start}deg ${acc / total * 360}deg`;
  }).join(', ');
  return (
    <div className="donut-wrap">
      <div className="donut" style={{ background: `conic-gradient(${stops})` }} aria-hidden="true" />
      <ul className="legend">
        {data.slice(0, 8).map((d, i) => (
          <li key={d.label}><span className="dot" style={{ background: DONUT_COLORS[i % DONUT_COLORS.length] }} />
            {labelFn ? labelFn(d.label) : d.label} · {fmtNumber('en', d.value)}</li>))}
      </ul>
    </div>);
}
function Kpi({ label, value, icon, sub, onClick }) {
  const Tag = onClick ? 'button' : 'div';
  return (
    <Tag className="kpi" onClick={onClick} type={onClick ? 'button' : undefined}>
      <span className="kpi-icon" aria-hidden="true">{icon}</span>
      <span className="kpi-label">{label}</span>
      <span className="kpi-value">{value}</span>
      {sub && <span className="kpi-sub">{sub}</span>}
    </Tag>);
}
function pickNumber(obj, names) {
  if (!obj || typeof obj !== 'object') return null;
  for (const n of names) {
    const v = obj[n] ?? obj.kpis?.[n] ?? obj.summary?.[n] ?? obj.data?.[n];
    if (v != null && !Number.isNaN(Number(v))) return Number(v);
  }
  return null;
}
const statusLabel = (t) => (v) => (t(`status_${v}`) !== `status_${v}` ? t(`status_${v}`) : v);
function downloadCsv(filename, text) {
  const blob = new Blob(['\uFEFF' + text], { type: 'text/csv;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a'); a.href = url; a.download = filename; a.click();
  URL.revokeObjectURL(url);
}

// ---------- Landing ----------
function Landing() {
  const { t, locale, user } = useCtx();
  const features = [1, 2, 3, 4, 5, 6];
  const steps = [1, 2, 3, 4, 5];
  return (
    <div className="landing">
      <header className="landing-nav">
        <Logo onClick={() => navigate('/')} />
        <nav className="landing-links">
          <a href="#features">{t('navFeatures')}</a><a href="#workflow">{t('navWorkflow')}</a>
          <a href="#hosting">{t('navHosting')}</a><a href="#faq">{t('navFaq')}</a>
        </nav>
        <div className="landing-actions">
          <LanguageSelector />
          {user
            ? <button className="btn btn-primary" onClick={() => navigate('/app/dashboard')}>{t('view_dashboard')}</button>
            : <>
                <button className="btn btn-ghost" onClick={() => navigate('/login')}>{t('signIn')}</button>
                <button className="btn btn-primary" onClick={() => navigate('/register')}>{t('getStarted')}</button>
              </>}
        </div>
      </header>
      <section className="hero">
        <div className="hero-copy">
          <span className="hero-badge">{t('heroBadge')}</span>
          <h1>{t('heroTitle')}</h1><p>{t('heroSub')}</p>
          <div className="hero-ctas">
            <button className="btn btn-primary btn-lg" onClick={() => navigate('/register')}>{t('heroCta')}</button>
            <a className="btn btn-outline btn-lg" href="#features">{t('heroSecondary')}</a>
          </div>
          <p className="hero-note">{t('heroNote')}</p>
          <dl className="hero-stats">
            <div><dt>{fmtNumber(locale, Object.keys(MODULES).length)}</dt><dd>{t('statModules')}</dd></div>
            <div><dt>{fmtNumber(locale, 3)}</dt><dd>{t('statLanguages')}</dd></div>
            <div><dt>{fmtNumber(locale, 2)}</dt><dd>{t('statHosting')}</dd></div>
            <div><dt>{fmtNumber(locale, 5)}</dt><dd>{t('statApprovals')}</dd></div>
          </dl>
        </div>
        <div className="hero-card" aria-hidden="true">
          <h3>{t('heroCardTitle')}</h3>
          <div className="hero-flow">
            {['tabIncoming', 'tabApprovals', 'module_tenders', 'module_purchase_orders', 'module_ap_invoices']
              .map((k, i) => (
                <React.Fragment key={k}>
                  {i > 0 && <span className="hero-arrow">→</span>}
                  <span className="hero-chip">{t(k)}</span>
                </React.Fragment>))}
          </div>
          <div className="hero-bars">
            {[72, 48, 86, 34, 60].map((w, i) => (
              <span key={i} className="bar-track"><span className="bar-fill" style={{ width: `${w}%` }} /></span>))}
          </div>
          <p className="muted">{t('heroCardNote')}</p>
        </div>
      </section>
      <section id="features" className="section">
        <h2>{t('featuresTitle')}</h2><p className="section-sub">{t('featuresSub')}</p>
        <div className="card-grid">
          {features.map((i) => (
            <article className="card" key={i}><h3>{t(`f${i}t`)}</h3><p>{t(`f${i}d`)}</p></article>))}
        </div>
      </section>
      <section id="workflow" className="section section-alt">
        <h2>{t('workflowTitle')}</h2>
        <ol className="steps">
          {steps.map((i) => (
            <li key={i}><span className="step-num">{fmtNumber(locale, i)}</span>
              <h3>{t(`w${i}t`)}</h3><p>{t(`w${i}d`)}</p></li>))}
        </ol>
      </section>
      <section id="hosting" className="section">
        <h2>{t('hostingTitle')}</h2><p className="section-sub">{t('hostingSub')}</p>
        <div className="card-grid card-grid-2">
          <article className="card card-accent"><h3>☁ {t('cloudTitle')}</h3><p>{t('cloudDesc')}</p>
            <button className="btn btn-primary" onClick={() => navigate('/register?hosting=cloud')}>{t('getStarted')}</button></article>
          <article className="card"><h3>🖥 {t('selfTitle')}</h3><p>{t('selfDesc')}</p>
            <button className="btn btn-outline" onClick={() => navigate('/register?hosting=self_hosted')}>{t('getStarted')}</button></article>
        </div>
      </section>
      <section id="faq" className="section section-alt">
        <h2>{t('faqTitle')}</h2>
        <div className="faq">
          {[1, 2, 3, 4].map((i) => (
            <details key={i}><summary>{t(`q${i}`)}</summary><p>{t(`a${i}`)}</p></details>))}
        </div>
      </section>
      <section className="cta">
        <h2>{t('ctaTitle')}</h2><p>{t('ctaSub')}</p>
        <button className="btn btn-amber btn-lg" onClick={() => navigate('/register')}>{t('heroCta')}</button>
      </section>
      <footer className="landing-footer"><Logo onClick={() => navigate('/')} /><span>{t('footerNote')}</span></footer>
    </div>
  );
}

// ---------- Auth ----------
const SSO_TRANSACTION_KEY = 'nova_procurement_oidc_transaction';
function SsoButton() {
  const { t } = useCtx();
  const [transaction, setTransaction] = useState(null);
  useEffect(() => {
    let alive = true;
    const redirectUri = `${window.location.origin}${window.location.pathname}#/auth/sso/callback`;
    api.get(`/identity/config?redirect_uri=${encodeURIComponent(redirectUri)}`, { auth: false })
      .then((cfg) => { if (alive && cfg?.enabled && cfg?.launch_url) setTransaction(cfg); })
      .catch(() => { /* SSO simply not offered when unconfigured */ });
    return () => { alive = false; };
  }, []);
  if (!transaction) return null;
  return <button type="button" className="btn btn-outline btn-block"
    onClick={() => {
      try {
        sessionStorage.setItem(SSO_TRANSACTION_KEY, JSON.stringify({
          state: transaction.state, nonce: transaction.nonce,
          code_verifier: transaction.code_verifier, redirect_uri: transaction.redirect_uri,
        }));
        window.location.assign(transaction.launch_url);
      } catch { /* browser storage unavailable: stay on the login screen */ }
    }}>{t('ssoSignIn')}</button>;
}
function AuthShell({ title, sub, children }) {
  return (
    <div className="auth-page">
      <header className="landing-nav"><Logo onClick={() => navigate('/')} /><LanguageSelector /></header>
      <main className="auth-card"><h1>{title}</h1><p className="muted">{sub}</p>{children}</main>
    </div>
  );
}
function useAuthSuccess() {
  const { setUser, setCompany } = useCtx();
  return (data, fallbackUser) => {
    const token = extractToken(data);
    if (token) setToken(token);
    const u = extractUser(data) || fallbackUser || null;
    if (u) { setUser(u); try { localStorage.setItem(USER_KEY, JSON.stringify(u)); } catch { /* noop */ } }
    const c = extractCompany(data);
    if (c) setCompany(c);
    return Boolean(token || u);
  };
}
function Login() {
  const { t } = useCtx();
  const onSuccess = useAuthSuccess();
  const [form, setForm] = useState({ email: '', password: '' });
  const [error, setError] = useState(null); const [busy, setBusy] = useState(false);
  const submit = async (e) => {
    e.preventDefault(); setBusy(true); setError(null);
    try {
      let data;
      try { data = await api.post('/auth/login', form, { auth: false }); }
      catch (err) { if (is404(err)) data = await api.post('/login', form, { auth: false }); else throw err; }
      onSuccess(data, { email: form.email });
      navigate('/app/dashboard');
    } catch (err) { setError(err); } finally { setBusy(false); }
  };
  return (
    <AuthShell title={t('loginTitle')} sub={t('loginSub')}>
      <form onSubmit={submit} className="form">
        <ErrorBanner error={error} />
        <label>{t('email')}<input type="email" required autoComplete="email" value={form.email}
          onChange={(e) => setForm({ ...form, email: e.target.value })} /></label>
        <label>{t('password')}<input type="password" required autoComplete="current-password" value={form.password}
          onChange={(e) => setForm({ ...form, password: e.target.value })} /></label>
        <button className="btn btn-primary btn-block" disabled={busy}>{busy ? t('loading') : t('signIn')}</button>
        <SsoButton />
        <p className="muted center">{t('noAccount')}{' '}
          <button type="button" className="link" onClick={() => navigate('/register')}>{t('createAccount')}</button></p>
      </form>
    </AuthShell>
  );
}
function HostingPicker({ value, onChange }) {
  const { t } = useCtx();
  return (
    <fieldset className="hosting-picker">
      <legend>{t('hostingMode')}</legend>
      {[['cloud', 'hostingCloud', 'hostingCloudDesc', '☁'],
        ['self_hosted', 'hostingSelf', 'hostingSelfDesc', '🖥']].map(([v, label, desc, icon]) => (
        <label key={v} className={`hosting-option ${value === v ? 'selected' : ''}`}>
          <input type="radio" name="hosting" value={v} checked={value === v}
            onChange={() => onChange(v)} />
          <span className="hosting-icon" aria-hidden="true">{icon}</span>
          <span><strong>{t(label)}</strong><small>{t(desc)}</small></span>
        </label>))}
    </fieldset>
  );
}
function Register({ params }) {
  const { t } = useCtx();
  const onSuccess = useAuthSuccess();
  const [form, setForm] = useState({
    name: '', email: '', password: '', company_name: '', slug: '', country: '',
    currency: 'USD', hosting_mode: params.get('hosting') === 'self_hosted' ? 'self_hosted' : 'cloud',
  });
  const [error, setError] = useState(null); const [busy, setBusy] = useState(false);
  const set = (k) => (e) => setForm({ ...form, [k]: e.target.value });
  const submit = async (e) => {
    e.preventDefault(); setBusy(true); setError(null);
    const payload = { ...form, company: { name: form.company_name, slug: form.slug,
      country: form.country, currency: form.currency, hosting_mode: form.hosting_mode } };
    try {
      let data;
      try { data = await api.post('/auth/register', payload, { auth: false }); }
      catch (err) {
        if (is404(err)) data = await api.post('/companies/register', payload, { auth: false });
        else throw err;
      }
      onSuccess(data, { name: form.name, email: form.email, role: 'owner' });
      navigate(`/onboarding?hosting=${form.hosting_mode}`);
    } catch (err) { setError(err); } finally { setBusy(false); }
  };
  return (
    <AuthShell title={t('registerTitle')} sub={t('registerSub')}>
      <form onSubmit={submit} className="form">
        <ErrorBanner error={error} />
        <div className="form-grid">
          <label>{t('fullName')}<input required value={form.name} onChange={set('name')} autoComplete="name" /></label>
          <label>{t('email')}<input type="email" required value={form.email} onChange={set('email')} autoComplete="email" /></label>
          <label>{t('password')}<input type="password" required value={form.password} onChange={set('password')} autoComplete="new-password" /></label>
          <label>{t('companyName')}<input required value={form.company_name} onChange={set('company_name')} /></label>
          <label>{t('companySlug')}<input value={form.slug} onChange={set('slug')} placeholder="acme-procurement" /></label>
          <label>{t('country')}<input value={form.country} onChange={set('country')} /></label>
          <label>{t('currency')}<input value={form.currency} onChange={set('currency')} maxLength={3} /></label>
        </div>
        <HostingPicker value={form.hosting_mode}
          onChange={(v) => setForm({ ...form, hosting_mode: v })} />
        <button className="btn btn-primary btn-block" disabled={busy}>{busy ? t('loading') : t('createAccount')}</button>
        <p className="muted center">{t('haveAccount')}{' '}
          <button type="button" className="link" onClick={() => navigate('/login')}>{t('signIn')}</button></p>
      </form>
    </AuthShell>
  );
}
function Onboarding({ params }) {
  const { t, toast } = useCtx();
  const [step, setStep] = useState(0);
  const [form, setForm] = useState({
    hosting_mode: params.get('hosting') === 'self_hosted' ? 'self_hosted' : 'cloud',
    company_name: '', industry: '', team_size: '', currency: 'USD',
    approval_levels: 2, invite_emails: '',
  });
  const [error, setError] = useState(null); const [busy, setBusy] = useState(false);
  const set = (k) => (e) => setForm({ ...form, [k]: e.target.value });
  const finish = async () => {
    setBusy(true); setError(null);
    const payload = { ...form, approval_levels: Number(form.approval_levels) || 1,
      invites: form.invite_emails.split(',').map((s) => s.trim()).filter(Boolean) };
    try {
      await api.patch('/company', { hosting_mode: payload.hosting_mode, currency: payload.currency,
        settings: { industry: payload.industry, team_size: payload.team_size, approval_levels: payload.approval_levels } });
      for (const email of payload.invites) await api.post('/user-invites', { email, role: 'requester' });
      toast(t('setupSaved')); navigate('/app/dashboard');
    } catch (e) {
      if (isDown(e)) { toast(t('localDraft')); navigate('/app/dashboard'); }
      else setError(e);
    } finally { setBusy(false); }
  };
  const steps = ['stepHosting', 'stepCompany', 'stepTeam'];
  return (
    <AuthShell title={t('onboardingTitle')} sub={t('onboardingSub')}>
      <ol className="stepper">
        {steps.map((s, i) => (
          <li key={s} className={i === step ? 'active' : i < step ? 'done' : ''}>
            <span>{i + 1}</span>{t(s)}</li>))}
      </ol>
      <ErrorBanner error={error} />
      {step === 0 && <HostingPicker value={form.hosting_mode}
        onChange={(v) => setForm({ ...form, hosting_mode: v })} />}
      {step === 1 && (
        <div className="form form-grid">
          <label>{t('companyName')}<input value={form.company_name} onChange={set('company_name')} /></label>
          <label>{t('industry')}<input value={form.industry} onChange={set('industry')} /></label>
          <label>{t('teamSize')}<input value={form.team_size} onChange={set('team_size')} inputMode="numeric" /></label>
          <label>{t('defaultCurrency')}<input value={form.currency} onChange={set('currency')} maxLength={3} /></label>
          <label>{t('approvalLevels')}<input type="number" min="1" max="5" value={form.approval_levels} onChange={set('approval_levels')} /></label>
        </div>)}
      {step === 2 && (
        <div className="form">
          <label>{t('inviteEmails')}<textarea rows={3} value={form.invite_emails} onChange={set('invite_emails')} /></label>
          <p className="muted">{form.hosting_mode === 'cloud' ? t('hostingCloudDesc') : t('hostingSelfDesc')}</p>
        </div>)}
      <div className="row-actions">
        {step > 0 && <button className="btn btn-ghost" onClick={() => setStep(step - 1)}>{t('back')}</button>}
        {step < 2
          ? <button className="btn btn-primary" onClick={() => setStep(step + 1)}>{t('next')}</button>
          : <button className="btn btn-primary" disabled={busy} onClick={finish}>{busy ? t('loading') : t('finishSetup')}</button>}
      </div>
    </AuthShell>
  );
}
function PendingAccess() {
  const { t } = useCtx();
  return <AuthShell title={t('brand')} sub="Your NOVA Identity account is verified, but a company administrator must assign your company and role before you can access procurement data.">
    <p className="muted">No company membership or permissions were granted automatically.</p>
    <button className="btn btn-primary btn-block" onClick={() => navigate('/login')}>{t('signIn')}</button>
  </AuthShell>;
}

function SsoCallback({ params }) {
  const { t } = useCtx();
  const onSuccess = useAuthSuccess();
  const [error, setError] = useState(null);
  useEffect(() => {
    const code = params.get('code');
    const returnedState = params.get('state');
    const providerError = params.get('error');
    (async () => {
      try {
        if (providerError) throw new Error(params.get('error_description') || providerError);
        const raw = sessionStorage.getItem(SSO_TRANSACTION_KEY);
        sessionStorage.removeItem(SSO_TRANSACTION_KEY);
        const tx = raw ? JSON.parse(raw) : null;
        if (!tx || !code || !returnedState || returnedState !== tx.state ||
            !tx.nonce || !tx.code_verifier || !tx.redirect_uri) {
          throw new Error('Invalid or expired SSO transaction. Please sign in again.');
        }
        const data = await api.post('/auth/sso/callback', {
          code, state: returnedState, nonce: tx.nonce,
          code_verifier: tx.code_verifier, redirect_uri: tx.redirect_uri,
        }, { auth: false });
        onSuccess(data); navigate(data?.pending ? '/pending' : '/app/dashboard');
      } catch (err) { setError(new Error(err?.message || t('ssoFailed'))); }
    })();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  return (
    <AuthShell title={t('brand')} sub={t('ssoCallback')}>
      <ErrorBanner error={error} />
      {error && <button className="btn btn-primary btn-block" onClick={() => navigate('/login')}>{t('signIn')}</button>}
    </AuthShell>
  );
}

// ---------- Generic resource CRUD ----------
function FieldInput({ field, value, onChange }) {
  const { t } = useCtx();
  const label = t(`field_${field.name}`);
  if (field.type === 'checkbox') return (
    <label className="check"><input type="checkbox" checked={Boolean(value)}
      onChange={(e) => onChange(e.target.checked)} />{label}</label>);
  if (field.type === 'select') return (
    <label>{label}{field.required ? ' *' : ''}
      <select value={value ?? ''} required={field.required} onChange={(e) => onChange(e.target.value)}>
        <option value="">{t('select')}</option>
        {(field.options || []).map((o) => {
          const k = field.name === 'status' ? `status_${o}` : field.name === 'role' ? `role_${o}` : `opt_${o}`;
          return <option key={o} value={o}>{t(k) !== k ? t(k) : o}</option>;
        })}
      </select></label>);
  if (field.type === 'textarea') return (
    <label className="span-2">{label}<textarea rows={3} value={value ?? ''}
      onChange={(e) => onChange(e.target.value)} /></label>);
  const type = { number: 'number', money: 'number', date: 'date', datetime: 'datetime-local' }[field.type] || field.type || 'text';
  return (
    <label>{label}{field.required ? ' *' : ''}
      <input type={type} step={field.type === 'money' || field.type === 'number' ? 'any' : undefined}
        required={field.required} value={value ?? ''}
        onChange={(e) => onChange(e.target.value)} /></label>);
}
function buildPayload(fields, form, preset = {}) {
  const out = { ...preset };
  for (const f of fields) {
    let v = form[f.name];
    if (v === '' || v == null) continue;
    if (f.type === 'number' || f.type === 'money') v = Number(v);
    if (f.name.endsWith('_id') && !Number.isNaN(Number(v))) v = Number(v);
    out[f.name] = v;
  }
  return out;
}
function Modal({ title, onClose, children, wide }) {
  const { t } = useCtx();
  return (
    <div className="modal-backdrop" role="presentation" onClick={onClose}>
      <div className={`modal ${wide ? 'modal-wide' : ''}`} role="dialog" aria-modal="true" aria-label={title}
        onClick={(e) => e.stopPropagation()}>
        <header className="modal-head"><h3>{title}</h3>
          <button className="btn btn-ghost btn-sm" onClick={onClose} aria-label={t('close')}>✕</button></header>
        {children}
      </div>
    </div>
  );
}
function ResourceForm({ resource, record, preset = {}, onClose, onSaved }) {
  const { t, toast } = useCtx();
  const mod = MODULES[resource];
  const [form, setForm] = useState(() => ({ ...preset, ...(record || {}) }));
  const [error, setError] = useState(null); const [busy, setBusy] = useState(false);
  const submit = async (e) => {
    e.preventDefault(); setBusy(true); setError(null);
    const payload = buildPayload(mod.fields, form, preset);
    if (record?.id != null && !payload.password) delete payload.password;
    try {
      if (record?.id != null) await crud('PATCH', resource, { id: record.id, body: payload });
      else await crud('POST', resource, { body: payload });
      toast(t('saved')); onSaved?.(); onClose();
    } catch (err) { setError(err); } finally { setBusy(false); }
  };
  return (
    <Modal wide title={`${record ? t('edit') : t('create')} · ${t(moduleKey(resource))}`} onClose={onClose}>
      <form className="form" onSubmit={submit}>
        <ErrorBanner error={error} />
        <div className="form-grid">
          {mod.fields.map((f) => (
            <FieldInput key={f.name} field={f} value={form[f.name]}
              onChange={(v) => setForm({ ...form, [f.name]: v })} />))}
        </div>
        <div className="row-actions">
          <button type="button" className="btn btn-ghost" onClick={onClose}>{t('cancel')}</button>
          <button className="btn btn-primary" disabled={busy}>{busy ? t('saving') : t('save')}</button>
        </div>
      </form>
    </Modal>
  );
}
function DetailModal({ resource, record, onClose, extra }) {
  const { t, locale, currency } = useCtx();
  const mod = MODULES[resource];
  const known = new Set(mod.fields.map((f) => f.name));
  const extras = Object.entries(record || {}).filter(([k, v]) =>
    !known.has(k) && !SECRET_KEY.test(k) && v != null && typeof v !== 'object');
  return (
    <Modal wide title={`${t(moduleKey(resource))} · ${recordTitle(record)}`} onClose={onClose}>
      <dl className="detail-grid">
        {mod.fields.map((f) => (
          <div key={f.name}><dt>{t(`field_${f.name}`)}</dt>
            <dd>{f.name === 'status' ? <StatusBadge value={record[f.name]} />
              : formatValue(locale, t, f, record[f.name], record.currency || currency)}</dd></div>))}
        {extras.map(([k, v]) => (
          <div key={k}><dt>{k}</dt><dd>{String(v)}</dd></div>))}
        {record.created_at && <div><dt>{t('createdAt')}</dt><dd>{fmtDate(locale, record.created_at)}</dd></div>}
        {record.updated_at && <div><dt>{t('updatedAt')}</dt><dd>{fmtDate(locale, record.updated_at)}</dd></div>}
      </dl>
      {extra}
    </Modal>
  );
}
const ACTION_LABELS = { approve: 'approve', reject: 'reject', submit_request: 'submitRequest',
  archive_request: 'archiveRequest', send_order: 'sendOrder', confirm_order: 'confirmOrder',
  cancel_order: 'cancelOrder', archive_order: 'archiveOrder', publish: 'publishTender',
  close: 'closeTender', award: 'awardTender', evaluate: 'evaluateBid', award_bid: 'awardBid',
  reject_bid: 'rejectBid', complete_task: 'completeTask', activate_contract: 'activateContract',
  terminate_contract: 'terminateContract', approve_invoice: 'approveInvoice', pay_invoice: 'payInvoice',
  ship_transfer: 'shipTransfer', receive_transfer: 'receiveTransfer',
  approve_write_off: 'approveWriteOff', complete_count: 'completeCount' };
function ResourceScreen({ resource, preset = {}, filterFn, title, subtitle, extraActions, onRowClick, hideCreate }) {
  const { t, locale, currency, toast } = useCtx();
  const mod = MODULES[resource];
  const { rows, error, loading, reload } = useResource(resource);
  const [query, setQuery] = useState(''); const [status, setStatus] = useState('');
  const [editing, setEditing] = useState(null); const [creating, setCreating] = useState(false);
  const [detail, setDetail] = useState(null); const [page, setPage] = useState(0);
  const statusField = mod.fields.find((f) => f.name === 'status');
  const columns = mod.fields.filter((f) => !f.sensitive && f.type !== 'textarea'
    && f.type !== 'password' && f.name !== 'status').slice(0, 6);
  const visible = useMemo(() => {
    let out = filterFn ? rows.filter(filterFn) : rows;
    if (status) out = out.filter((r) => r.status === status);
    if (query) {
      const q = query.toLowerCase();
      out = out.filter((r) => JSON.stringify(r).toLowerCase().includes(q));
    }
    return out;
  }, [rows, query, status, filterFn]);
  const pageSize = 20;
  const pageRows = visible.slice(page * pageSize, page * pageSize + pageSize);
  const act = async (action, row) => {
    try { await domainAction(resource, row.id, action); toast(t('saved')); reload(); }
    catch (e) { toast(errText(t, e), 'error'); }
  };
  const remove = async (row) => {
    if (!window.confirm(t('confirmDelete'))) return;
    try { await crud('DELETE', resource, { id: row.id }); toast(t('deleted')); reload(); }
    catch (e) { toast(errText(t, e), 'error'); }
  };
  const exportRows = () => {
    const cols = mod.fields.filter((f) => !SECRET_KEY.test(f.name))
      .map((f) => ({ key: f.name, label: t(`field_${f.name}`) }));
    downloadCsv(`${resource}.csv`, toCsv(visible, [{ key: 'id', label: t('id') }, ...cols]));
  };
  return (
    <section className="screen">
      <header className="screen-head">
        <div><h2>{title || t(moduleKey(resource))}</h2>
          {subtitle && <p className="muted">{subtitle}</p>}</div>
        <div className="row-actions">
          <button className="btn btn-ghost" onClick={reload}>{t('refresh')}</button>
          <button className="btn btn-outline" onClick={exportRows} disabled={!visible.length}>{t('exportCsv')}</button>
          {extraActions}
          {!hideCreate && <button className="btn btn-primary" onClick={() => setCreating(true)}>+ {t('addNew')}</button>}
        </div>
      </header>
      <ErrorBanner error={error} onRetry={reload} />
      <div className="toolbar">
        <input className="search-input" placeholder={t('searchPlaceholder')} value={query}
          onChange={(e) => { setQuery(e.target.value); setPage(0); }} aria-label={t('search')} />
        {statusField && (
          <select value={status} onChange={(e) => { setStatus(e.target.value); setPage(0); }} aria-label={t('status')}>
            <option value="">{t('allStatuses')}</option>
            {statusField.options.map((o) => <option key={o} value={o}>{t(`status_${o}`)}</option>)}
          </select>)}
        <span className="muted">{fmtNumber(locale, visible.length)} {t('recordsCount')}</span>
      </div>
      {loading ? <p className="muted">{t('loading')}</p>
        : !visible.length ? (
          <div className="empty"><p>{t('noRecords')}</p><p className="muted">{t('noRecordsHint')}</p></div>)
        : (
          <div className="table-wrap"><table className="table">
            <thead><tr>
              {columns.map((f) => <th key={f.name}>{t(`field_${f.name}`)}</th>)}
              {statusField && <th>{t('status')}</th>}<th>{t('actions')}</th>
            </tr></thead>
            <tbody>
              {pageRows.map((row) => (
                <tr key={row.id ?? JSON.stringify(row)}>
                  {columns.map((f, i) => (
                    <td key={f.name}>
                      {i === 0
                        ? <button className="link" onClick={() => (onRowClick ? onRowClick(row) : setDetail(row))}>
                            {formatValue(locale, t, f, row[f.name], row.currency || currency)}</button>
                        : formatValue(locale, t, f, row[f.name], row.currency || currency)}
                    </td>))}
                  {statusField && <td><StatusBadge value={row.status} /></td>}
                  <td><div className="row-actions row-actions-sm">
                    <button className="btn btn-ghost btn-sm" onClick={() => setDetail(row)}>{t('view')}</button>
                    <button className="btn btn-ghost btn-sm" onClick={() => setEditing(row)}>{t('edit')}</button>
                    {(mod.actions || []).slice(0, 3).map((a) => (
                      <button key={a} className="btn btn-outline btn-sm" onClick={() => act(a, row)}>
                        {t(ACTION_LABELS[a] || a)}</button>))}
                    <button className="btn btn-danger-ghost btn-sm" onClick={() => remove(row)}>{t('delete')}</button>
                  </div></td>
                </tr>))}
            </tbody>
          </table></div>)}
      {visible.length > pageSize && (
        <div className="pager">
          <button className="btn btn-ghost btn-sm" disabled={page === 0} onClick={() => setPage(page - 1)}>{t('previous')}</button>
          <span>{t('page')} {fmtNumber(locale, page + 1)}</span>
          <button className="btn btn-ghost btn-sm" disabled={(page + 1) * pageSize >= visible.length}
            onClick={() => setPage(page + 1)}>{t('nextPage')}</button>
        </div>)}
      {creating && <ResourceForm resource={resource} preset={preset}
        onClose={() => setCreating(false)} onSaved={reload} />}
      {editing && <ResourceForm resource={resource} record={editing}
        onClose={() => setEditing(null)} onSaved={reload} />}
      {detail && <DetailModal resource={resource} record={detail} onClose={() => setDetail(null)} />}
    </section>
  );
}
function TabsScreen({ tabs, extra = null, initial }) {
  const { t } = useCtx();
  const [tab, setTab] = useState(initial || tabs[0]);
  const active = tabs.includes(tab) ? tab : tabs[0];
  return (
    <div>
      <div className="tabs" role="tablist">
        {tabs.map((r) => (
          <button key={r} role="tab" aria-selected={active === r}
            className={`tab ${active === r ? 'active' : ''}`} onClick={() => setTab(r)}>
            {MODULES[r]?.icon} {t(moduleKey(r))}</button>))}
      </div>
      {extra && extra(active)}
      <ResourceScreen key={active} resource={active} />
    </div>
  );
}
function QueueCard({ title, rows, view, emptyText }) {
  const { t, locale } = useCtx();
  return (
    <article className="card queue">
      <header><h3>{title}</h3>
        <button className="link" onClick={() => navigate(`/app/${view}`)}>{t('viewAll')}</button></header>
      {!rows.length ? <p className="muted">{emptyText || t('emptyQueue')}</p> : (
        <ul className="queue-list">
          {rows.slice(0, 6).map((r) => (
            <li key={r.id ?? recordTitle(r)}>
              <span className="queue-title">{recordTitle(r)}</span>
              <span className="muted">{r.due_date || r.needed_by || r.submission_deadline
                ? fmtDate(locale, r.due_date || r.needed_by || r.submission_deadline) : ''}</span>
              <StatusBadge value={r.status} />
            </li>))}
        </ul>)}
    </article>
  );
}

// ---------- Dashboard ----------
function Dashboard() {
  const { t, locale, currency } = useCtx();
  const names = ['purchase_requests', 'purchase_orders', 'tenders', 'ap_invoices', 'contracts',
    'partners', 'tasks', 'stock_levels', 'approvals'];
  const { data, error, loading, reload } = useResources(names);
  const remote = useFetch(async () => {
    try { return await api.get('/dashboard'); }
    catch (e) { if (is404(e)) return null; throw e; }
  }, []);
  const reqs = data.purchase_requests || []; const orders = data.purchase_orders || [];
  const tenders = data.tenders || []; const invoices = data.ap_invoices || [];
  const contracts = data.contracts || []; const tasks = data.tasks || [];
  const openReqs = reqs.filter((r) => !['approved', 'rejected', 'cancelled', 'archived', 'converted'].includes(r.status));
  const pending = reqs.filter((r) => ['submitted', 'pending_approval'].includes(r.status));
  const openOrders = orders.filter((o) => !['received', 'closed', 'cancelled', 'archived', 'invoiced'].includes(o.status));
  const outstanding = invoices.filter((i) => !['paid', 'cancelled'].includes(i.status))
    .reduce((a, i) => a + Math.max(0, (Number(i.total_amount) || 0) - (Number(i.paid_amount) || 0)), 0);
  const overdueInv = invoices.filter((i) => i.status === 'overdue' || (isExpired(i.due_date) && !['paid', 'cancelled'].includes(i.status)));
  const expiring = contracts.filter((c) => isExpiringSoon(c.end_date, 45) && c.status === 'active');
  const lowStock = (data.stock_levels || []).filter(isLowStock);
  const d = remote.data;
  const kpi = (names2, fallback) => pickNumber(d, names2) ?? fallback;
  if (loading && !reqs.length) return <p className="muted">{t('loading')}</p>;
  return (
    <section className="screen">
      <header className="screen-head">
        <div><h2>{t('view_dashboard')}</h2><p className="muted">{t('view_dashboard_sub')}</p></div>
        <div className="row-actions">
          <button className="btn btn-outline" onClick={() => navigate('/app/tenders')}>+ {t('newTender')}</button>
          <button className="btn btn-outline" onClick={() => navigate('/app/purchase-orders')}>+ {t('newOrder')}</button>
          <button className="btn btn-primary" onClick={() => navigate('/app/purchase-requests')}>+ {t('newRequest')}</button>
        </div>
      </header>
      <ErrorBanner error={error || (isDown(remote.error) ? remote.error : null)} onRetry={reload} />
      <div className="kpi-grid">
        <Kpi icon="📝" label={t('kpiOpenRequests')} value={fmtNumber(locale, kpi(['open_requests', 'open_purchase_requests'], openReqs.length))}
          onClick={() => navigate('/app/purchase-requests')} />
        <Kpi icon="✔" label={t('kpiPendingApprovals')} value={fmtNumber(locale, kpi(['pending_approvals'], pending.length))}
          onClick={() => navigate('/app/purchase-requests')} />
        <Kpi icon="🛒" label={t('kpiOpenOrders')} value={fmtNumber(locale, kpi(['open_orders', 'open_purchase_orders'], openOrders.length))}
          sub={fmtMoney(locale, kpi(['open_order_value'], sumBy(openOrders, 'total_amount')), currency)}
          onClick={() => navigate('/app/purchase-orders')} />
        <Kpi icon="⚖" label={t('kpiActiveTenders')} value={fmtNumber(locale, kpi(['active_tenders'],
          tenders.filter((x) => ['published', 'clarification', 'evaluation'].includes(x.status)).length))}
          onClick={() => navigate('/app/tenders')} />
        <Kpi icon="🧾" label={t('kpiPayablesDue')} value={fmtMoney(locale, kpi(['payables_outstanding', 'outstanding_payables'], outstanding), currency)}
          sub={`${fmtNumber(locale, overdueInv.length)} ${t('kpiOverdueInvoices')}`}
          onClick={() => navigate('/app/payables')} />
        <Kpi icon="§" label={t('kpiActiveContracts')} value={fmtNumber(locale, kpi(['active_contracts'],
          contracts.filter((c) => c.status === 'active').length))}
          sub={`${fmtNumber(locale, expiring.length)} ${t('kpiExpiringContracts')}`}
          onClick={() => navigate('/app/contracts')} />
        <Kpi icon="📦" label={t('kpiLowStock')} value={fmtNumber(locale, kpi(['low_stock', 'low_stock_items'], lowStock.length))}
          onClick={() => navigate('/app/inventory')} />
        <Kpi icon="☑" label={t('kpiTasksDue')} value={fmtNumber(locale, kpi(['tasks_due'],
          tasks.filter((x) => !['completed', 'cancelled'].includes(x.status)).length))}
          onClick={() => navigate('/app/tasks')} />
      </div>
      <div className="grid-2">
        <article className="card"><h3>{t('chartRequestsByStatus')}</h3>
          <Donut data={countBy(reqs, 'status')} labelFn={statusLabel(t)} /></article>
        <article className="card"><h3>{t('chartOrdersByStatus')}</h3>
          <BarChart data={countBy(orders, 'status')} labelFn={statusLabel(t)} /></article>
        <article className="card"><h3>{t('chartSpendByPartner')}</h3>
          <BarChart data={sumGrouped(orders, 'partner_id', 'total_amount')
            .map((x) => ({ ...x, label: `#${x.label}` }))} /></article>
        <article className="card"><h3>{t('chartCategory')}</h3>
          <BarChart data={sumGrouped(reqs, 'request_type', 'estimated_total')}
            labelFn={(v) => (t(`opt_${v}`) !== `opt_${v}` ? t(`opt_${v}`) : v)} /></article>
      </div>
      <div className="grid-2">
        <QueueCard title={t('queueApprovals')} rows={pending} view="purchase-requests" />
        <QueueCard title={t('queueReceiving')}
          rows={orders.filter((o) => ['sent', 'confirmed', 'partially_received'].includes(o.status))}
          view="purchase-orders" />
        <QueueCard title={t('queueTenders')}
          rows={tenders.filter((x) => ['published', 'clarification'].includes(x.status))
            .sort((a, b) => String(a.submission_deadline || '').localeCompare(String(b.submission_deadline || '')))}
          view="tenders" />
        <QueueCard title={t('queueInvoices')}
          rows={invoices.filter((i) => ['received', 'under_review', 'overdue'].includes(i.status))}
          view="payables" />
        <QueueCard title={t('queueTasks')}
          rows={tasks.filter((x) => !['completed', 'cancelled'].includes(x.status))} view="tasks" />
        <article className="card"><h3>{t('recentActivity')}</h3>
          <ul className="queue-list">
            {[...reqs.slice(0, 3), ...orders.slice(0, 3)].map((r, i) => (
              <li key={`${r.id}-${i}`}><span className="queue-title">{recordTitle(r)}</span>
                <StatusBadge value={r.status} /></li>))}
            {!reqs.length && !orders.length && <li className="muted">{t('emptyQueue')}</li>}
          </ul></article>
      </div>
    </section>
  );
}

// ---------- Purchase requests ----------
function ItemsEditor({ items, setItems, priceKey = 'estimated_price' }) {
  const { t, locale, currency } = useCtx();
  const update = (i, k, v) => setItems(items.map((it, j) => (j === i ? { ...it, [k]: v } : it)));
  return (
    <div className="items-editor">
      <div className="items-head"><h4>{t('requestItems')}</h4>
        <button type="button" className="btn btn-outline btn-sm"
          onClick={() => setItems([...items, { name: '', quantity: 1, unit: '', [priceKey]: 0 }])}>
          + {t('addItem')}</button></div>
      {items.map((it, i) => (
        <div className="item-row" key={i}>
          <input placeholder={t('itemName')} value={it.name || ''} required
            onChange={(e) => update(i, 'name', e.target.value)} aria-label={t('itemName')} />
          <input type="number" step="any" min="0" value={it.quantity ?? 1} aria-label={t('quantity')}
            onChange={(e) => update(i, 'quantity', e.target.value)} />
          <input placeholder={t('field_unit')} value={it.unit || ''} aria-label={t('field_unit')}
            onChange={(e) => update(i, 'unit', e.target.value)} />
          <input type="number" step="any" min="0" value={it[priceKey] ?? 0} aria-label={t('unitPrice')}
            onChange={(e) => update(i, priceKey, e.target.value)} />
          <span className="item-total">{fmtMoney(locale,
            lineTotal({ quantity: it.quantity, unit_price: it[priceKey] }), currency)}</span>
          <button type="button" className="btn btn-danger-ghost btn-sm"
            onClick={() => setItems(items.filter((_, j) => j !== i))}>{t('removeItem')}</button>
        </div>))}
      <p className="items-total">{t('estimatedTotal')}: <strong>
        {fmtMoney(locale, cartTotals(items.map((i) => ({ ...i, unit_price: i[priceKey] }))).total, currency)}</strong></p>
    </div>
  );
}
function CreateRequestModal({ onClose, onSaved }) {
  const { t, toast, user } = useCtx();
  const [form, setForm] = useState({ title: '', priority: 'medium', request_type: 'goods',
    needed_by: '', department_id: '', cost_center_id: '', project_id: '', justification: '', status: 'draft' });
  const [items, setItems] = useState([{ name: '', quantity: 1, unit: '', estimated_price: 0 }]);
  const [error, setError] = useState(null); const [busy, setBusy] = useState(false);
  const set = (k) => (e) => setForm({ ...form, [k]: e.target.value });
  const submit = async (status) => {
    setBusy(true); setError(null);
    const cleanItems = items.filter((i) => i.name.trim()).map((i) => ({
      name: i.name, quantity: Number(i.quantity) || 1, unit: i.unit || undefined,
      estimated_price: Number(i.estimated_price) || 0,
      line_total: lineTotal({ quantity: i.quantity, unit_price: i.estimated_price }) }));
    const payload = { ...form, status, items: cleanItems,
      estimated_total: cartTotals(cleanItems.map((i) => ({ ...i, unit_price: i.estimated_price }))).total,
      requester_name: user?.name || undefined };
    for (const k of ['department_id', 'cost_center_id', 'project_id']) {
      if (payload[k] === '') delete payload[k]; else payload[k] = Number(payload[k]);
    }
    if (!payload.needed_by) delete payload.needed_by;
    try {
      const created = await crud('POST', 'purchase_requests', { body: payload });
      // If the backend ignores nested items, persist them as child records.
      if (created?.id && !(created.items?.length)) {
        await Promise.allSettled(cleanItems.map((i) =>
          crud('POST', 'purchase_request_items', { body: { ...i, purchase_request_id: created.id } })));
      }
      toast(t('requestCreated')); onSaved?.(); onClose();
    } catch (e) { setError(e); } finally { setBusy(false); }
  };
  return (
    <Modal wide title={t('newRequest')} onClose={onClose}>
      <form className="form" onSubmit={(e) => { e.preventDefault(); submit('submitted'); }}>
        <ErrorBanner error={error} />
        <div className="form-grid">
          <label className="span-2">{t('field_title')} *<input required value={form.title} onChange={set('title')} /></label>
          <label>{t('field_priority')}<select value={form.priority} onChange={set('priority')}>
            {['low', 'medium', 'high', 'urgent'].map((o) => <option key={o} value={o}>{t(`opt_${o}`)}</option>)}</select></label>
          <label>{t('field_request_type')}<select value={form.request_type} onChange={set('request_type')}>
            {['goods', 'services', 'capex', 'opex', 'maintenance', 'other'].map((o) =>
              <option key={o} value={o}>{t(`opt_${o}`)}</option>)}</select></label>
          <label>{t('field_needed_by')}<input type="date" value={form.needed_by} onChange={set('needed_by')} /></label>
          <label>{t('field_department_id')}<input type="number" value={form.department_id} onChange={set('department_id')} /></label>
          <label>{t('field_cost_center_id')}<input type="number" value={form.cost_center_id} onChange={set('cost_center_id')} /></label>
          <label>{t('field_project_id')}<input type="number" value={form.project_id} onChange={set('project_id')} /></label>
          <label className="span-2">{t('field_justification')}
            <textarea rows={2} value={form.justification} onChange={set('justification')} /></label>
        </div>
        <ItemsEditor items={items} setItems={setItems} />
        <div className="row-actions">
          <button type="button" className="btn btn-ghost" onClick={onClose}>{t('cancel')}</button>
          <button type="button" className="btn btn-outline" disabled={busy}
            onClick={() => submit('draft')}>{t('tabDraft')}</button>
          <button className="btn btn-primary" disabled={busy}>{busy ? t('saving') : t('submitRequest')}</button>
        </div>
      </form>
    </Modal>
  );
}
function RequestDetail({ record, onClose, onChanged }) {
  const { t, locale, currency, toast, user } = useCtx();
  const [tab, setTab] = useState('items');
  const [comment, setComment] = useState(''); const [message, setMessage] = useState('');
  const id = record.id;
  const items = useFetch(async () => {
    if (Array.isArray(record.items) && record.items.length) return record.items;
    try {
      const d = await api.get(`/purchase-requests/${id}/items`);
      const rows = normalizeList(d); if (rows.length) return rows;
    } catch { /* fall through to generic child resource */ }
    const all = await listResource('purchase_request_items').catch(() => []);
    return all.filter((i) => String(i.purchase_request_id) === String(id));
  }, [id]);
  const history = useFetch(async () => {
    try { return normalizeList(await api.get(`/purchase-requests/${id}/history`)); }
    catch { return normalizeList(record.history || record.audit_log || []); }
  }, [id]);
  const messages = useFetch(async () => {
    try { return normalizeList(await api.get(`/purchase-requests/${id}/messages`)); }
    catch {
      const all = await listResource('messages').catch(() => []);
      return all.filter((m) => m.entity_type === 'purchase_request' && String(m.entity_id) === String(id));
    }
  }, [id]);
  const docs = useFetch(async () => {
    try { return normalizeList(await api.get(`/purchase-requests/${id}/documents`)); }
    catch {
      const all = await listResource('documents').catch(() => []);
      return all.filter((m) => m.entity_type === 'purchase_request' && String(m.entity_id) === String(id));
    }
  }, [id]);
  const act = async (action) => {
    try {
      await domainAction('purchase_requests', id, action, { comment });
      toast(action === 'approve' ? t('approvedMsg') : action === 'reject' ? t('rejectedMsg') : t('saved'));
      onChanged?.(); onClose();
    } catch (e) { toast(errText(t, e), 'error'); }
  };
  const convert = async () => {
    try {
      try { await api.post(`/purchase-requests/${id}/convert-to-order`, {}); }
      catch (e) {
        if (!is404(e)) throw e;
        await crud('POST', 'purchase_orders', { body: {
          purchase_request_id: id, status: 'draft', total_amount: record.estimated_total,
          currency: record.currency } });
      }
      toast(t('saved')); onChanged?.(); onClose(); navigate('/app/purchase-orders');
    } catch (e) { toast(errText(t, e), 'error'); }
  };
  const sendMessage = async () => {
    if (!message.trim()) return;
    try {
      try { await api.post(`/purchase-requests/${id}/messages`, { body: message }); }
      catch (e) {
        if (!is404(e)) throw e;
        await crud('POST', 'messages', { body: { subject: recordTitle(record), body: message,
          entity_type: 'purchase_request', entity_id: id, sender_name: user?.name, status: 'sent' } });
      }
      setMessage(''); messages.reload();
    } catch (e) { toast(errText(t, e), 'error'); }
  };
  const canApprove = can(user, 'purchase_requests.approve');
  return (
    <Modal wide title={`${t('module_purchase_requests')} · ${recordTitle(record)}`} onClose={onClose}>
      <div className="detail-head">
        <StatusBadge value={record.status} />
        <span>{t('estimatedTotal')}: <strong>{fmtMoney(locale, record.estimated_total, record.currency || currency)}</strong></span>
        {record.needed_by && <span>{t('field_needed_by')}: {fmtDate(locale, record.needed_by)}</span>}
        {record.requester_name && <span>{record.requester_name}</span>}
      </div>
      {record.justification && <p>{record.justification}</p>}
      <div className="tabs" role="tablist">
        {[['items', 'requestItems'], ['history', 'history'], ['messages', 'messagesTab'], ['documents', 'documentsTab']]
          .map(([k, label]) => (
            <button key={k} role="tab" aria-selected={tab === k}
              className={`tab ${tab === k ? 'active' : ''}`} onClick={() => setTab(k)}>{t(label)}</button>))}
      </div>
      {tab === 'items' && (
        items.loading ? <p className="muted">{t('loading')}</p>
        : !(items.data || []).length ? <p className="muted">{t('noRecords')}</p>
        : <div className="table-wrap"><table className="table"><thead><tr>
            <th>{t('itemName')}</th><th>{t('quantity')}</th><th>{t('field_unit')}</th>
            <th>{t('unitPrice')}</th><th>{t('lineTotal')}</th><th>{t('status')}</th></tr></thead>
            <tbody>{items.data.map((i, idx) => (
              <tr key={i.id ?? idx}><td>{i.name || i.product_name || `#${i.product_id ?? ''}`}</td>
                <td>{fmtNumber(locale, i.quantity)}</td><td>{i.unit || '—'}</td>
                <td>{fmtMoney(locale, i.estimated_price ?? i.unit_price, currency)}</td>
                <td>{fmtMoney(locale, i.line_total ?? lineTotal({ quantity: i.quantity, unit_price: i.estimated_price ?? i.unit_price }), currency)}</td>
                <td><StatusBadge value={i.status} /></td></tr>))}</tbody></table></div>)}
      {tab === 'history' && (
        !(history.data || []).length ? <p className="muted">{t('noHistory')}</p>
        : <ul className="timeline">{history.data.map((h, i) => (
            <li key={h.id ?? i}><strong>{h.action || h.event || h.status || '—'}</strong>
              <span className="muted"> {h.actor_name || h.user_name || ''} · {fmtDate(locale, h.created_at || h.at)}</span>
              {h.comment && <p>{h.comment}</p>}</li>))}</ul>)}
      {tab === 'messages' && (
        <div>
          {!(messages.data || []).length ? <p className="muted">{t('noMessages')}</p>
            : <ul className="message-list">{messages.data.map((m, i) => (
                <li key={m.id ?? i}><strong>{m.sender_name || m.subject || '—'}</strong>
                  <span className="muted"> {fmtDate(locale, m.sent_at || m.created_at)}</span>
                  <p>{m.body || m.message}</p></li>))}</ul>}
          <div className="composer">
            <input placeholder={t('writeMessage')} value={message}
              onChange={(e) => setMessage(e.target.value)}
              onKeyDown={(e) => { if (e.key === 'Enter') sendMessage(); }} />
            <button className="btn btn-primary" onClick={sendMessage}>{t('send')}</button>
          </div>
        </div>)}
      {tab === 'documents' && (
        !(docs.data || []).length ? <p className="muted">{t('noDocuments')}</p>
        : <ul className="queue-list">{docs.data.map((d, i) => (
            <li key={d.id ?? i}><span className="queue-title">{recordTitle(d)}</span>
              {d.file_url && <a href={d.file_url} target="_blank" rel="noreferrer">{t('openDocument')}</a>}
              <StatusBadge value={d.status} /></li>))}</ul>)}
      <div className="approve-box">
        <input placeholder={t('approvalComment')} value={comment}
          onChange={(e) => setComment(e.target.value)} aria-label={t('approvalComment')} />
        <div className="row-actions">
          {record.status === 'draft' && <button className="btn btn-outline" onClick={() => act('submit_request')}>{t('submitRequest')}</button>}
          {canApprove && ['submitted', 'pending_approval'].includes(record.status) && <>
            <button className="btn btn-primary" onClick={() => act('approve')}>{t('approve')}</button>
            <button className="btn btn-danger-ghost" onClick={() => act('reject')}>{t('reject')}</button></>}
          {record.status === 'approved' && <button className="btn btn-amber" onClick={convert}>{t('convertToOrder')}</button>}
          {record.status !== 'archived' && <button className="btn btn-ghost" onClick={() => act('archive_request')}>{t('archiveRequest')}</button>}
        </div>
      </div>
    </Modal>
  );
}
const PR_TABS = [
  ['incoming', 'tabIncoming', (r) => !['draft', 'archived'].includes(r.status)],
  ['approvals', 'tabApprovals', (r) => ['submitted', 'pending_approval'].includes(r.status)],
  ['submitted', 'tabSubmitted', (r) => ['submitted', 'pending_approval', 'approved', 'converted'].includes(r.status)],
  ['draft', 'tabDraft', (r) => r.status === 'draft'],
  ['archive', 'tabArchive', (r) => ['archived', 'rejected', 'cancelled'].includes(r.status)],
];
function PurchaseRequests() {
  const { t } = useCtx();
  const [tab, setTab] = useState('incoming');
  const [creating, setCreating] = useState(false);
  const [detail, setDetail] = useState(null);
  const [tick, setTick] = useState(0);
  const filterFn = useCallback(PR_TABS.find(([k]) => k === tab)[2], [tab]);
  return (
    <div>
      <div className="tabs" role="tablist">
        {PR_TABS.map(([k, label]) => (
          <button key={k} role="tab" aria-selected={tab === k}
            className={`tab ${tab === k ? 'active' : ''}`} onClick={() => setTab(k)}>{t(label)}</button>))}
      </div>
      <ResourceScreen key={`${tab}-${tick}`} resource="purchase_requests" filterFn={filterFn}
        title={t('view_purchase_requests')} subtitle={t('view_purchase_requests_sub')}
        onRowClick={setDetail}
        extraActions={<button className="btn btn-amber" onClick={() => setCreating(true)}>+ {t('newRequest')}</button>} />
      {creating && <CreateRequestModal onClose={() => setCreating(false)}
        onSaved={() => setTick((x) => x + 1)} />}
      {detail && <RequestDetail record={detail} onClose={() => setDetail(null)}
        onChanged={() => setTick((x) => x + 1)} />}
    </div>
  );
}

// ---------- Purchase orders + cart ----------
function useCart() {
  const [cart, setCart] = useState(() => {
    try { return JSON.parse(localStorage.getItem(CART_KEY) || '[]'); } catch { return []; }
  });
  const save = (next) => { setCart(next); try { localStorage.setItem(CART_KEY, JSON.stringify(next)); } catch { /* noop */ } };
  return [cart, save];
}
function CartPanel() {
  const { t, locale, currency, toast } = useCtx();
  const [cart, saveCart] = useCart();
  const [partnerId, setPartnerId] = useState(''); const [busy, setBusy] = useState(false);
  const { data } = useResources(['catalog_items', 'products', 'partners']);
  const totals = cartTotals(cart);
  const add = (item) => saveCart([...cart, { ...item, quantity: 1 }]);
  const checkout = async () => {
    setBusy(true);
    const payload = { partner_id: partnerId ? Number(partnerId) : undefined, status: 'draft',
      subtotal: totals.subtotal, tax_amount: totals.tax_amount, total_amount: totals.total, currency,
      items: cart.map((i) => ({ name: i.name, product_id: i.product_id, quantity: Number(i.quantity) || 1,
        unit: i.unit, unit_price: Number(i.unit_price) || 0,
        line_total: lineTotal(i) })) };
    try {
      const created = await crud('POST', 'purchase_orders', { body: payload });
      if (created?.id && !(created.items?.length)) {
        await Promise.allSettled(payload.items.map((i) =>
          crud('POST', 'purchase_order_items', { body: { ...i, purchase_order_id: created.id } })));
      }
      saveCart([]); toast(t('saved'));
    } catch (e) { toast(errText(t, e), 'error'); } finally { setBusy(false); }
  };
  return (
    <section className="screen">
      <header className="screen-head"><div><h2>{t('tabCart')}</h2>
        <p className="muted">{t('localDraft')}</p></div></header>
      <div className="grid-2">
        <article className="card"><h3>{t('pickFromCatalog')}</h3>
          <ul className="queue-list">
            {(data.catalog_items || []).slice(0, 12).map((i) => (
              <li key={`c${i.id}`}><span className="queue-title">{recordTitle(i)}</span>
                <span>{fmtMoney(locale, i.price, i.currency || currency)}</span>
                <button className="btn btn-outline btn-sm" onClick={() => add({
                  name: recordTitle(i), product_id: i.product_id, unit: i.unit,
                  unit_price: Number(i.price) || 0 })}>{t('addToCart')}</button></li>))}
            {(data.products || []).slice(0, 12).map((p) => (
              <li key={`p${p.id}`}><span className="queue-title">{recordTitle(p)}</span>
                <span>{fmtMoney(locale, p.unit_price, p.currency || currency)}</span>
                <button className="btn btn-outline btn-sm" onClick={() => add({
                  name: recordTitle(p), product_id: p.id, unit: p.unit,
                  unit_price: Number(p.unit_price) || 0 })}>{t('addToCart')}</button></li>))}
            {!(data.catalog_items || []).length && !(data.products || []).length
              && <li className="muted">{t('noRecords')}</li>}
          </ul></article>
        <article className="card"><h3>{t('orderItems')}</h3>
          {!cart.length ? <p className="muted">{t('cartEmpty')}</p> : (
            <>
              {cart.map((i, idx) => (
                <div className="item-row" key={idx}>
                  <span className="queue-title">{i.name}</span>
                  <input type="number" step="any" min="0" value={i.quantity} aria-label={t('quantity')}
                    onChange={(e) => saveCart(cart.map((c, j) => (j === idx ? { ...c, quantity: e.target.value } : c)))} />
                  <input type="number" step="any" min="0" value={i.unit_price} aria-label={t('unitPrice')}
                    onChange={(e) => saveCart(cart.map((c, j) => (j === idx ? { ...c, unit_price: e.target.value } : c)))} />
                  <span className="item-total">{fmtMoney(locale, lineTotal(i), currency)}</span>
                  <button className="btn btn-danger-ghost btn-sm"
                    onClick={() => saveCart(cart.filter((_, j) => j !== idx))}>{t('removeItem')}</button>
                </div>))}
              <dl className="totals">
                <div><dt>{t('subtotal')}</dt><dd>{fmtMoney(locale, totals.subtotal, currency)}</dd></div>
                <div><dt>{t('tax')}</dt><dd>{fmtMoney(locale, totals.tax_amount, currency)}</dd></div>
                <div className="grand"><dt>{t('grandTotal')}</dt><dd>{fmtMoney(locale, totals.total, currency)}</dd></div>
              </dl>
              <label>{t('choosePartner')}
                <select value={partnerId} onChange={(e) => setPartnerId(e.target.value)}>
                  <option value="">{t('select')}</option>
                  {(data.partners || []).map((p) => <option key={p.id} value={p.id}>{recordTitle(p)}</option>)}
                </select></label>
              <div className="row-actions">
                <button className="btn btn-ghost" onClick={() => saveCart([])}>{t('clearCart')}</button>
                <button className="btn btn-primary" disabled={busy} onClick={checkout}>
                  {busy ? t('saving') : t('checkoutOrder')}</button>
              </div>
            </>)}
        </article>
      </div>
    </section>
  );
}
const PO_TABS = [
  ['cart', 'tabCart', null],
  ['draft', 'tabDraft', (r) => r.status === 'draft'],
  ['active', 'tabActive', (r) => ['pending_approval', 'approved', 'sent', 'confirmed', 'partially_received'].includes(r.status)],
  ['archive', 'tabArchive', (r) => ['received', 'invoiced', 'closed', 'cancelled', 'archived'].includes(r.status)],
  ['receivings', 'tabReceivings', 'receivings'],
  ['returns', 'tabReturns', 'purchase_returns'],
];
function PurchaseOrders() {
  const { t } = useCtx();
  const [tab, setTab] = useState('active');
  const def = PO_TABS.find(([k]) => k === tab);
  const filterFn = useCallback(typeof def[2] === 'function' ? def[2] : () => true, [tab]); // eslint-disable-line
  return (
    <div>
      <div className="tabs" role="tablist">
        {PO_TABS.map(([k, label]) => (
          <button key={k} role="tab" aria-selected={tab === k}
            className={`tab ${tab === k ? 'active' : ''}`} onClick={() => setTab(k)}>{t(label)}</button>))}
      </div>
      {tab === 'cart' ? <CartPanel />
        : typeof def[2] === 'string'
          ? <ResourceScreen key={tab} resource={def[2]} />
          : <ResourceScreen key={tab} resource="purchase_orders" filterFn={filterFn}
              title={t('view_purchase_orders')} subtitle={t('view_purchase_orders_sub')} />}
    </div>
  );
}

// ---------- Tenders / partners / projects extras ----------
function BidRanking() {
  const { t, locale, currency } = useCtx();
  const { rows, error } = useResource('bids');
  const ranked = rankBids(rows);
  if (error && isDown(error)) return null;
  return (
    <article className="card" style={{ marginBottom: '1rem' }}>
      <h3>{t('bidRanking')}</h3>
      {!ranked.length ? <p className="muted">{t('noRecords')}</p> : (
        <div className="table-wrap"><table className="table"><thead><tr>
          <th>#</th><th>{t('field_partner_id')}</th><th>{t('field_tender_id')}</th>
          <th>{t('field_bid_amount')}</th><th>{t('field_technical_score')}</th>
          <th>{t('field_commercial_score')}</th><th>{t('field_total_score')}</th><th>{t('status')}</th>
        </tr></thead><tbody>
          {ranked.slice(0, 15).map((b, i) => (
            <tr key={b.id ?? i} className={i === 0 ? 'row-best' : ''}>
              <td>{fmtNumber(locale, i + 1)}{i === 0 ? ` · ${t('bestBid')}` : ''}</td>
              <td>{b.partner_name || `#${b.partner_id ?? '—'}`}</td>
              <td>{b.tender_title || `#${b.tender_id ?? '—'}`}</td>
              <td>{fmtMoney(locale, b.bid_amount, b.currency || currency)}</td>
              <td>{fmtNumber(locale, b.technical_score)}</td>
              <td>{fmtNumber(locale, b.commercial_score)}</td>
              <td><strong>{fmtNumber(locale, bidScore(b))}</strong></td>
              <td><StatusBadge value={b.status} /></td></tr>))}
        </tbody></table></div>)}
    </article>
  );
}
function ContractExpiry() {
  const { t, locale } = useCtx();
  const { rows } = useResource('contracts');
  const soon = rows.filter((c) => c.end_date && (isExpiringSoon(c.end_date, 60) || isExpired(c.end_date))
    && !['terminated', 'renewed'].includes(c.status));
  if (!soon.length) return null;
  return (
    <article className="card" style={{ marginBottom: '1rem' }}>
      <h3>{t('kpiExpiringContracts')}</h3>
      <ul className="queue-list">{soon.map((c) => {
        const days = Math.ceil((new Date(c.end_date) - new Date()) / 86400000);
        return <li key={c.id}><span className="queue-title">{recordTitle(c)}</span>
          <span className={days < 0 ? 'text-bad' : 'text-warn'}>
            {days < 0 ? t('expired') : `${fmtNumber(locale, days)} ${t('daysLeft')}`}</span>
          <span className="muted">{fmtDate(locale, c.end_date)}</span>
          <StatusBadge value={c.status} /></li>;
      })}</ul>
    </article>
  );
}
function ProjectBudgets() {
  const { t, locale, currency } = useCtx();
  const { rows } = useResource('projects');
  if (!rows.length) return null;
  return (
    <div className="card-grid" style={{ marginBottom: '1rem' }}>
      {rows.slice(0, 6).map((p) => {
        const u = budgetUsage((Number(p.spent_amount) || 0) + (Number(p.committed_amount) || 0),
          p.budget_amount || p.estimated_amount);
        return (
          <article className="card" key={p.id}>
            <h3>{recordTitle(p)}</h3>
            <div className="budget-bar"><span style={{ width: `${Math.min(100, u.ratio * 100)}%` }}
              className={u.over ? 'over' : ''} /></div>
            <p className="muted">{t('budgetUsed')}: {fmtPercent(locale, u.ratio)} ·{' '}
              {fmtMoney(locale, u.spent, p.currency || currency)} / {fmtMoney(locale, u.budget, p.currency || currency)}
              {u.over && <strong className="text-bad"> · {t('overBudget')}</strong>}</p>
            <p className="muted">{t('field_estimated_amount')}: {fmtMoney(locale, p.estimated_amount, p.currency || currency)}
              {' · '}{t('committed')}: {fmtMoney(locale, p.committed_amount, p.currency || currency)}
              {' · '}{t('remaining')}: {fmtMoney(locale, u.remaining, p.currency || currency)}</p>
          </article>);
      })}
    </div>
  );
}
function PayablesSummary() {
  const { t, locale, currency } = useCtx();
  const { rows } = useResource('ap_invoices');
  const aging = agingBuckets(rows);
  const outstanding = Object.values(aging).reduce((a, v) => a + v, 0);
  return (
    <div className="kpi-grid" style={{ marginBottom: '1rem' }}>
      <Kpi icon="🧾" label={t('outstanding')} value={fmtMoney(locale, outstanding, currency)} />
      <Kpi icon="✓" label={t('paid')} value={fmtMoney(locale, sumBy(rows, 'paid_amount'), currency)} />
      <Kpi icon="⚠" label={t('aging90')} value={fmtMoney(locale, aging.d90_plus, currency)} />
      <Kpi icon="◐" label={t('threeWayMatch')}
        value={fmtNumber(locale, rows.filter((r) => r.three_way_matched).length)} />
    </div>
  );
}

// ---------- Analytics ----------
function Analytics() {
  const { t, locale, currency } = useCtx();
  const [report, setReport] = useState(REPORT_NAMES[0]);
  const [from, setFrom] = useState(''); const [to, setTo] = useState('');
  const [group, setGroup] = useState('partner');
  const [serverRows, setServerRows] = useState(null); const [serverErr, setServerErr] = useState(null);
  const [busy, setBusy] = useState(false);
  const { data, error } = useResources(['purchase_orders', 'purchase_requests', 'ap_invoices',
    'tenders', 'contracts', 'stock_levels', 'products', 'projects']);
  const inRange = (r) => {
    const d = String(r.order_date || r.created_at || r.issue_date || '').slice(0, 10);
    return (!from || d >= from) && (!to || d <= to);
  };
  const orders = (data.purchase_orders || []).filter(inRange);
  const requests = (data.purchase_requests || []).filter(inRange);
  const invoices = (data.ap_invoices || []).filter(inRange);
  // Older vs newer: split the selected window at its midpoint (or last 90 days).
  const end = to ? new Date(to) : new Date();
  const start = from ? new Date(from) : new Date(end - 90 * 86400000);
  const mid = new Date((start.getTime() + end.getTime()) / 2);
  const splitOrders = periodSplit(orders, 'order_date', mid);
  const splitReqs = periodSplit(requests, 'created_at', mid);
  const comparisons = [
    ['spend', sumBy(splitOrders.newer, 'total_amount'), sumBy(splitOrders.older, 'total_amount'), true],
    ['module_purchase_orders', splitOrders.newer.length, splitOrders.older.length, false],
    ['module_purchase_requests', splitReqs.newer.length, splitReqs.older.length, false],
    ['kpiPendingApprovals',
      requests.filter((r) => ['submitted', 'pending_approval'].includes(r.status)).length,
      requests.filter((r) => r.status === 'approved').length, false],
  ].map(([label, newer, older, money]) => ({ label, money, ...comparePeriods(newer, older) }));
  const groupKey = { partner: 'partner_id', department: 'department_id', category: 'request_type',
    status: 'status', month: null }[group];
  const grouped = group === 'month'
    ? sumGrouped(orders.map((o) => ({ ...o, _m: String(o.order_date || o.created_at || '').slice(0, 7) })), '_m', 'total_amount')
    : group === 'category'
      ? sumGrouped(requests, 'request_type', 'estimated_total')
      : sumGrouped(orders, groupKey, 'total_amount');
  const aging = agingBuckets(invoices);
  const runServer = async () => {
    setBusy(true); setServerErr(null);
    try {
      const d = await api.get(`/analytics/${report}${qs({ from, to, group_by: group })}`);
      setServerRows(normalizeList(d));
    } catch (e) { setServerRows(null); setServerErr(e); } finally { setBusy(false); }
  };
  const exportAll = () => {
    const rows = comparisons.map((c) => ({ metric: t(c.label), older: c.older, newer: c.newer,
      delta: c.delta, change: c.change == null ? '' : round2(c.change * 100) }));
    downloadCsv(`analytics-${report}.csv`, toCsv(rows, [
      { key: 'metric', label: t('metric') }, { key: 'older', label: t('olderPeriod') },
      { key: 'newer', label: t('newerPeriod') }, { key: 'delta', label: t('change') },
      { key: 'change', label: '%' }]));
  };
  const fmtVal = (v, money) => (money ? fmtMoney(locale, v, currency) : fmtNumber(locale, v));
  return (
    <section className="screen">
      <header className="screen-head">
        <div><h2>{t('analyticsTitle')}</h2><p className="muted">{t('view_analytics_sub')}</p></div>
        <div className="row-actions">
          <button className="btn btn-outline" onClick={exportAll}>{t('exportCsv')}</button>
          <button className="btn btn-primary" disabled={busy} onClick={runServer}>
            {busy ? t('loading') : t('runReport')}</button>
        </div>
      </header>
      <ErrorBanner error={error} />
      <div className="toolbar card">
        <label>{t('reportFilters')}
          <select value={report} onChange={(e) => setReport(e.target.value)}>
            {REPORT_NAMES.map((r) => <option key={r} value={r}>{t(`report_${r.replace(/-/g, '_')}`)}</option>)}
          </select></label>
        <label>{t('from')}<input type="date" value={from} onChange={(e) => setFrom(e.target.value)} /></label>
        <label>{t('to')}<input type="date" value={to} onChange={(e) => setTo(e.target.value)} /></label>
        <label>{t('groupByLabel')}
          <select value={group} onChange={(e) => setGroup(e.target.value)}>
            <option value="partner">{t('byPartner')}</option>
            <option value="department">{t('byDepartment')}</option>
            <option value="category">{t('byCategory')}</option>
            <option value="status">{t('byStatus')}</option>
            <option value="month">{t('byMonth')}</option>
          </select></label>
        {(from || to) && <button className="btn btn-ghost" onClick={() => { setFrom(''); setTo(''); }}>{t('clearFilters')}</button>}
      </div>
      <article className="card">
        <h3>{t('compareOlderNewer')} · {fmtDate(locale, start)} – {fmtDate(locale, mid)} / {fmtDate(locale, mid)} – {fmtDate(locale, end)}</h3>
        <div className="table-wrap"><table className="table"><thead><tr>
          <th>{t('metric')}</th><th>{t('olderPeriod')}</th><th>{t('newerPeriod')}</th><th>{t('change')}</th>
        </tr></thead><tbody>
          {comparisons.map((c) => (
            <tr key={c.label}><td>{t(c.label)}</td><td>{fmtVal(c.older, c.money)}</td>
              <td>{fmtVal(c.newer, c.money)}</td>
              <td className={c.delta > 0 ? 'text-warn' : c.delta < 0 ? 'text-good' : ''}>
                {c.delta > 0 ? '▲' : c.delta < 0 ? '▼' : '—'} {fmtVal(Math.abs(c.delta), c.money)}
                {c.change != null && ` (${fmtPercent(locale, c.change)})`}</td></tr>))}
        </tbody></table></div>
      </article>
      <div className="grid-2">
        <article className="card"><h3>{t('spend')} · {t(`by${group[0].toUpperCase()}${group.slice(1)}`)}</h3>
          <BarChart data={grouped} /></article>
        <article className="card"><h3>{t('aging')}</h3>
          <BarChart data={[
            { label: t('agingCurrent'), value: aging.current },
            { label: t('aging1_30'), value: aging.d1_30 },
            { label: t('aging31_60'), value: aging.d31_60 },
            { label: t('aging61_90'), value: aging.d61_90 },
            { label: t('aging90'), value: aging.d90_plus }]} /></article>
        <article className="card"><h3>{t('chartRequestsByStatus')}</h3>
          <Donut data={countBy(requests, 'status')} labelFn={statusLabel(t)} /></article>
        <article className="card"><h3>{t('report_tender_outcomes')}</h3>
          <BarChart data={countBy(data.tenders || [], 'status')} labelFn={statusLabel(t)} /></article>
      </div>
      {serverErr && <p className="muted">{t('localReportNote')} ({errText(t, serverErr)})</p>}
      {serverRows && (
        <article className="card"><h3>{t('serverReport')} · {t(`report_${report.replace(/-/g, '_')}`)}</h3>
          {!serverRows.length ? <p className="muted">{t('noRecords')}</p> : (
            <div className="table-wrap"><table className="table"><thead><tr>
              {Object.keys(serverRows[0]).slice(0, 8).map((k) => <th key={k}>{k}</th>)}
            </tr></thead><tbody>
              {serverRows.slice(0, 50).map((r, i) => (
                <tr key={i}>{Object.keys(serverRows[0]).slice(0, 8).map((k) => (
                  <td key={k}>{typeof r[k] === 'object' ? JSON.stringify(r[k]) : String(r[k] ?? '—')}</td>))}</tr>))}
            </tbody></table></div>)}
          <button className="btn btn-outline btn-sm" onClick={() => {
            const cols = Object.keys(serverRows[0] || {}).map((k) => ({ key: k, label: k }));
            downloadCsv(`${report}.csv`, toCsv(serverRows, cols));
          }}>{t('exportCsv')}</button>
        </article>)}
    </section>
  );
}

// ---------- Import ----------
function ImportScreen() {
  const { t, locale, toast } = useCtx();
  const [kind, setKind] = useState(IMPORT_KINDS[0]);
  const [text, setText] = useState(''); const [result, setResult] = useState(null);
  const [busy, setBusy] = useState(false);
  const parsed = useMemo(() => parseCsv(text), [text]);
  const templateCols = MODULES[kind].fields.filter((f) => f.type !== 'password').map((f) => f.name);
  const onFile = (e) => {
    const file = e.target.files?.[0]; if (!file) return;
    file.text().then(setText).catch(() => toast(t('errorGeneric'), 'error'));
  };
  const run = async () => {
    setBusy(true); setResult(null);
    const records = parsed.records;
    try {
      const d = await api.post(`/import/${endpointFor(kind).slice(1)}`, { records });
      const imported = d?.imported ?? d?.created ?? records.length;
      const failed = d?.failed ?? d?.errors?.length ?? 0;
      setResult({ imported, failed });
    } catch (e) {
      if (!is404(e) && !isDown(e)) { toast(errText(t, e), 'error'); setBusy(false); return; }
      // Fallback: create row by row through the generic resource endpoint.
      let imported = 0; let failed = 0;
      for (const rec of records) {
        const payload = {};
        for (const f of MODULES[kind].fields) {
          const v = rec[f.name]; if (v === '' || v == null) continue;
          payload[f.name] = (f.type === 'number' || f.type === 'money' || f.name.endsWith('_id'))
            && !Number.isNaN(Number(v)) ? Number(v)
            : f.type === 'checkbox' ? ['true', '1', 'yes'].includes(String(v).toLowerCase()) : v;
        }
        try { await crud('POST', kind, { body: payload }); imported += 1; }
        catch { failed += 1; }
      }
      setResult({ imported, failed });
    } finally { setBusy(false); }
  };
  return (
    <section className="screen">
      <header className="screen-head">
        <div><h2>{t('importTitle')}</h2><p className="muted">{t('importHint')}</p></div>
        <button className="btn btn-outline" onClick={() =>
          downloadCsv(`${kind}-template.csv`, templateCols.join(',') + '\n')}>{t('downloadTemplate')}</button>
      </header>
      <div className="toolbar card">
        <label>{t('importKind')}
          <select value={kind} onChange={(e) => setKind(e.target.value)}>
            {IMPORT_KINDS.map((k) => <option key={k} value={k}>{t(moduleKey(k))}</option>)}
          </select></label>
        <label className="file-label">{t('chooseFile')}
          <input type="file" accept=".csv,text/csv" onChange={onFile} /></label>
      </div>
      <p className="muted">{t('expectedColumns')}: <code>{templateCols.join(', ')}</code></p>
      <textarea className="csv-input" rows={8} placeholder={t('pasteCsv')} value={text}
        onChange={(e) => setText(e.target.value)} dir="ltr" />
      {parsed.records.length > 0 && (
        <article className="card">
          <h3>{t('preview')} · {fmtNumber(locale, parsed.records.length)} {t('rowsFound')}</h3>
          <div className="table-wrap"><table className="table"><thead><tr>
            {parsed.headers.map((h) => <th key={h}>{h}</th>)}</tr></thead>
            <tbody>{parsed.records.slice(0, 10).map((r, i) => (
              <tr key={i}>{parsed.headers.map((h) => <td key={h}>{r[h]}</td>)}</tr>))}</tbody>
          </table></div>
          <button className="btn btn-primary" disabled={busy} onClick={run}>
            {busy ? t('loading') : t('startImport')}</button>
        </article>)}
      {result && (
        <div className="banner banner-good" role="status">
          <strong>{t('importDone')}:</strong>
          <span>{fmtNumber(locale, result.imported)} {t('importedRows')} ·{' '}
            {fmtNumber(locale, result.failed)} {t('importFailedRows')}</span>
        </div>)}
    </section>
  );
}

// ---------- Settings ----------
function OrgSettings() {
  const { t, toast, company, setCompany } = useCtx();
  const [form, setForm] = useState({ name: company?.name || '', slug: company?.slug || '',
    country: '', currency: company?.currency || 'USD', tax_number: '', address: '', phone: '',
    website: '', hosting_mode: company?.hosting_mode || 'cloud', approval_threshold: '' });
  const [error, setError] = useState(null); const [busy, setBusy] = useState(false);
  useEffect(() => {
    let alive = true;
    (async () => {
      for (const path of ['/company']) {
        try {
          const d = await api.get(path);
          const org = d?.organization || d?.company || d;
          if (alive && org && typeof org === 'object') {
            setForm((f) => ({ ...f, ...Object.fromEntries(
              Object.entries(org).filter(([k]) => k in f)), ...(org.settings || {}) }));
          }
          return;
        } catch { /* try next shape */ }
      }
    })();
    return () => { alive = false; };
  }, []);
  const set = (k) => (e) => setForm({ ...form, [k]: e.target.value });
  const submit = async (e) => {
    e.preventDefault(); setBusy(true); setError(null);
    const payload = { ...form, approval_threshold: form.approval_threshold === ''
      ? undefined : Number(form.approval_threshold) };
    try {
      const { tax_number, address, phone, website, approval_threshold, industry, team_size, ...rest } = payload;
      const saved = await api.patch('/company', {
        name: rest.name, slug: rest.slug, currency: rest.currency, country: rest.country,
        hosting_mode: rest.hosting_mode,
        settings: { tax_number, address, phone, website, approval_threshold, industry, team_size },
      });
      setCompany(saved); toast(t('saved'));
    } catch (err) { setError(err); } finally { setBusy(false); }
  };
  return (
    <form className="form card" onSubmit={submit}>
      <ErrorBanner error={error} />
      <div className="form-grid">
        <label>{t('orgName')}<input value={form.name} onChange={set('name')} /></label>
        <label>{t('orgSlug')}<input value={form.slug} onChange={set('slug')} /></label>
        <label>{t('country')}<input value={form.country} onChange={set('country')} /></label>
        <label>{t('defaultCurrency')}<input value={form.currency} onChange={set('currency')} maxLength={3} /></label>
        <label>{t('taxNumber')}<input value={form.tax_number} onChange={set('tax_number')} /></label>
        <label>{t('phone')}<input value={form.phone} onChange={set('phone')} /></label>
        <label>{t('website')}<input value={form.website} onChange={set('website')} /></label>
        <label>{t('approvalThreshold')}<input type="number" step="any" value={form.approval_threshold} onChange={set('approval_threshold')} /></label>
        <label className="span-2">{t('address')}<textarea rows={2} value={form.address} onChange={set('address')} /></label>
      </div>
      <HostingPicker value={form.hosting_mode} onChange={(v) => setForm({ ...form, hosting_mode: v })} />
      <p className="muted">{t('apiBase')}: <code dir="ltr">{API_BASE || t('sameOrigin')}</code></p>
      <div className="row-actions"><button className="btn btn-primary" disabled={busy}>
        {busy ? t('saving') : t('save')}</button></div>
    </form>
  );
}
function ProfileSettings() {
  const { t, user, setUser, toast } = useCtx();
  const [form, setForm] = useState({ name: user?.name || '', email: user?.email || '',
    phone: user?.phone || '', job_title: user?.job_title || '' });
  const [pw, setPw] = useState({ current_password: '', new_password: '' });
  const [emailNotif, setEmailNotif] = useState(user?.email_notifications ?? true);
  const [error, setError] = useState(null);
  const save = async (e) => {
    e.preventDefault(); setError(null);
    try {
      const saved = await api.patch('/auth/me', { ...form, email_notifications: emailNotif });
      const next = { ...user, ...saved }; setUser(next);
      try { localStorage.setItem(USER_KEY, JSON.stringify(next)); } catch { /* noop */ }
      toast(t('saved'));
    } catch (err) { setError(err); }
  };
  const changePw = async (e) => {
    e.preventDefault(); setError(null);
    try {
      await api.post('/auth/change-password', pw);
      setPw({ current_password: '', new_password: '' }); toast(t('saved'));
    } catch (err) { setError(err); }
  };
  return (
    <div className="grid-2">
      <form className="form card" onSubmit={save}>
        <h3>{t('settingsProfile')}</h3><ErrorBanner error={error} />
        <label>{t('profileName')}<input value={form.name}
          onChange={(e) => setForm({ ...form, name: e.target.value })} /></label>
        <label>{t('email')}<input type="email" value={form.email}
          onChange={(e) => setForm({ ...form, email: e.target.value })} /></label>
        <label>{t('phone')}<input value={form.phone}
          onChange={(e) => setForm({ ...form, phone: e.target.value })} /></label>
        <label>{t('jobTitle')}<input value={form.job_title}
          onChange={(e) => setForm({ ...form, job_title: e.target.value })} /></label>
        <label>{t('field_role')}<input value={user?.role ? t(`role_${user.role}`) : '—'} disabled /></label>
        <label className="check"><input type="checkbox" checked={emailNotif}
          onChange={(e) => setEmailNotif(e.target.checked)} />{t('emailNotifications')}</label>
        <div><span className="muted">{t('language')}: </span><LanguageSelector /></div>
        <button className="btn btn-primary">{t('save')}</button>
      </form>
      <form className="form card" onSubmit={changePw}>
        <h3>{t('changePassword')}</h3>
        <label>{t('currentPassword')}<input type="password" required value={pw.current_password}
          autoComplete="current-password"
          onChange={(e) => setPw({ ...pw, current_password: e.target.value })} /></label>
        <label>{t('newPassword')}<input type="password" required value={pw.new_password}
          autoComplete="new-password"
          onChange={(e) => setPw({ ...pw, new_password: e.target.value })} /></label>
        <button className="btn btn-outline">{t('changePassword')}</button>
        <p className="muted">{t('hostingInfo')}: {t('hostingCloud')} / {t('hostingSelf')}</p>
      </form>
    </div>
  );
}
const SETTINGS_TABS = [
  ['org', 'settingsOrg', null], ['departments', 'settingsDepartments', 'departments'],
  ['cost_centers', 'settingsCostCenters', 'cost_centers'], ['branches', 'settingsBranches', 'branches'],
  ['users', 'settingsUsers', 'users'], ['roles', 'rolesTab', 'roles'],
  ['warehouses', 'settingsWarehouses', 'warehouses'], ['tags', 'settingsTags', 'tags'],
  ['user_groups', 'settingsGroups', 'user_groups'], ['profile', 'settingsProfile', null],
];
function Settings() {
  const { t } = useCtx();
  const [tab, setTab] = useState('org');
  const def = SETTINGS_TABS.find(([k]) => k === tab);
  return (
    <div>
      <header className="screen-head"><div><h2>{t('view_settings')}</h2>
        <p className="muted">{t('view_settings_sub')}</p></div></header>
      <div className="tabs" role="tablist">
        {SETTINGS_TABS.map(([k, label]) => (
          <button key={k} role="tab" aria-selected={tab === k}
            className={`tab ${tab === k ? 'active' : ''}`} onClick={() => setTab(k)}>{t(label)}</button>))}
      </div>
      {tab === 'org' ? <OrgSettings /> : tab === 'profile' ? <ProfileSettings />
        : <ResourceScreen key={tab} resource={def[2]} />}
    </div>
  );
}

// ---------- Shell ----------
const NAV_GROUPS = [
  ['work', ['dashboard', 'tasks', 'messages']],
  ['buying', ['purchase-requests', 'purchase-orders', 'catalogs']],
  ['sourcing', ['tenders', 'partners', 'contracts']],
  ['inventory', ['inventory', 'warehouses']],
  ['finance', ['payables', 'analytics']],
  ['projects', ['projects', 'assets']],
  ['organization', ['documents', 'import', 'settings']],
];
const VIEW_ICONS = { dashboard: '⌂', tasks: '☑', messages: '💬', 'purchase-requests': '📝',
  'purchase-orders': '🛒', catalogs: '📖', tenders: '⚖', partners: '🤝', contracts: '§',
  inventory: '📦', warehouses: '🏬', payables: '🧾', analytics: '📊', projects: '🏗',
  assets: '🏭', documents: '🗂', import: '⬆', settings: '⚙' };
const SEARCH_RESOURCES = [['purchase_requests', 'purchase-requests'], ['purchase_orders', 'purchase-orders'],
  ['partners', 'partners'], ['tenders', 'tenders'], ['contracts', 'contracts'],
  ['products', 'inventory'], ['ap_invoices', 'payables'], ['projects', 'projects']];
function GlobalSearch() {
  const { t } = useCtx();
  const [query, setQuery] = useState(''); const [results, setResults] = useState([]);
  const [open, setOpen] = useState(false); const timer = useRef(null);
  const search = (q) => {
    setQuery(q); clearTimeout(timer.current);
    if (q.trim().length < 2) { setResults([]); setOpen(false); return; }
    timer.current = setTimeout(async () => {
      const found = [];
      await Promise.all(SEARCH_RESOURCES.map(async ([resource, view]) => {
        try {
          let rows;
          try { rows = normalizeList(await api.get(`/search${qs({ q, resource })}`)); }
          catch { rows = await listResource(resource, { search: q }); }
          rows.filter((r) => JSON.stringify(r).toLowerCase().includes(q.toLowerCase()))
            .slice(0, 4).forEach((r) => found.push({ resource, view, row: r }));
        } catch { /* resource unavailable: skip */ }
      }));
      setResults(found.slice(0, 12)); setOpen(true);
    }, 300);
  };
  return (
    <div className="global-search">
      <input placeholder={t('searchPlaceholder')} value={query} aria-label={t('search')}
        onChange={(e) => search(e.target.value)} onFocus={() => results.length && setOpen(true)}
        onBlur={() => setTimeout(() => setOpen(false), 200)} />
      {open && (
        <ul className="search-results">
          {!results.length ? <li className="muted">{t('noRecords')}</li>
            : results.map(({ resource, view, row }, i) => (
              <li key={i}><button onMouseDown={() => { navigate(`/app/${view}`); setOpen(false); }}>
                <span>{MODULES[resource].icon} {recordTitle(row)}</span>
                <small>{t(moduleKey(resource))}</small></button></li>))}
        </ul>)}
    </div>
  );
}
function NotificationsBell() {
  const { t, locale } = useCtx();
  const [open, setOpen] = useState(false);
  const { rows, reload } = useResource('notifications');
  const unread = rows.filter((n) => n.status === 'unread').length;
  const markAll = async () => {
    try { await api.post('/notifications/mark-all-read', {}); }
    catch {
      await Promise.allSettled(rows.filter((n) => n.status === 'unread')
        .map((n) => crud('PATCH', 'notifications', { id: n.id, body: { status: 'read' } })));
    }
    reload();
  };
  return (
    <div className="bell-wrap">
      <button className="icon-btn" aria-label={t('notifications')} onClick={() => setOpen(!open)}>
        🔔{unread > 0 && <span className="bell-badge">{fmtNumber(locale, unread)}</span>}
      </button>
      {open && (
        <div className="bell-panel">
          <header><strong>{t('notifications')}</strong>
            {unread > 0 && <button className="link" onClick={markAll}>{t('markAllRead')}</button>}</header>
          {!rows.length ? <p className="muted">{t('noNotifications')}</p>
            : <ul>{rows.slice(0, 12).map((n) => (
                <li key={n.id} className={n.status === 'unread' ? 'unread' : ''}>
                  <strong>{n.title}</strong><p>{n.message}</p>
                  <small className="muted">{fmtDate(locale, n.created_at)}</small></li>))}</ul>}
        </div>)}
    </div>
  );
}
function Forbidden() {
  const { t } = useCtx();
  return (
    <div className="empty empty-lg"><h2>{t('forbiddenTitle')}</h2><p className="muted">{t('forbiddenHint')}</p>
      <button className="btn btn-primary" onClick={() => navigate('/app/dashboard')}>{t('view_dashboard')}</button></div>
  );
}
function ViewContent({ view }) {
  const { user } = useCtx();
  if (!VIEWS.includes(view)) view = 'dashboard';
  if (!canView(user, view)) return <Forbidden />;
  switch (view) {
    case 'dashboard': return <Dashboard />;
    case 'purchase-requests': return <PurchaseRequests />;
    case 'purchase-orders': return <PurchaseOrders />;
    case 'tenders': return <TabsScreen tabs={VIEW_TABS.tenders}
      extra={(tab) => (tab === 'bids' ? <BidRanking /> : null)} />;
    case 'partners': return <TabsScreen tabs={VIEW_TABS.partners}
      extra={(tab) => (tab === 'contracts' ? <ContractExpiry /> : null)} />;
    case 'contracts': return <div><ContractExpiry /><ResourceScreen resource="contracts" /></div>;
    case 'analytics': return <Analytics />;
    case 'payables': return <div><PayablesSummary /><TabsScreen tabs={VIEW_TABS.payables} /></div>;
    case 'projects': return <div><ProjectBudgets /><TabsScreen tabs={VIEW_TABS.projects} /></div>;
    case 'import': return <ImportScreen />;
    case 'settings': return <Settings />;
    case 'messages': return <ResourceScreen resource="messages" />;
    case 'documents': return <div><p className="muted">{''}</p><ResourceScreen resource="documents" /></div>;
    default: return <TabsScreen tabs={VIEW_TABS[view] || [view]} />;
  }
}
function AppShell({ view }) {
  const { t, user, company, signOut } = useCtx();
  const [menuOpen, setMenuOpen] = useState(false);
  return (
    <div className="shell">
      <aside className={`sidebar ${menuOpen ? 'open' : ''}`}>
        <Logo onClick={() => navigate('/app/dashboard')} />
        {company?.name && <p className="workspace-name">{company.name}</p>}
        <nav aria-label={t('menu')}>
          {NAV_GROUPS.map(([group, views]) => {
            const visible = views.filter((v) => canView(user, v));
            if (!visible.length) return null;
            return (
              <div className="nav-group" key={group}>
                <h4>{t(`group_${group}`)}</h4>
                {visible.map((v) => (
                  <button key={v} className={`nav-item ${view === v ? 'active' : ''}`}
                    onClick={() => { navigate(`/app/${v}`); setMenuOpen(false); }}>
                    <span aria-hidden="true">{VIEW_ICONS[v]}</span>{t(viewKey(v))}</button>))}
              </div>);
          })}
        </nav>
        <div className="sidebar-foot">
          <div className="user-chip">
            <span className="avatar" aria-hidden="true">{(user?.name || user?.email || 'N').slice(0, 1).toUpperCase()}</span>
            <span><strong>{user?.name || user?.email || t('profile')}</strong>
              <small>{user?.role ? t(`role_${user.role}`) : ''}</small></span>
          </div>
          <button className="btn btn-ghost btn-block" onClick={signOut}>{t('signOut')}</button>
        </div>
      </aside>
      <div className="main-col">
        <header className="topbar">
          <button className="icon-btn menu-btn" aria-label={t('menu')}
            onClick={() => setMenuOpen(!menuOpen)}>☰</button>
          <GlobalSearch />
          <LanguageSelector />
          <NotificationsBell />
        </header>
        <main className="content"><ViewContent view={view} /></main>
      </div>
    </div>
  );
}
export default function App() {
  const [locale, setLocaleState] = useState(() => {
    try { return localStorage.getItem(LOCALE_KEY) || DEFAULT_LOCALE; } catch { return DEFAULT_LOCALE; }
  });
  const [user, setUser] = useState(() => {
    try { return JSON.parse(localStorage.getItem(USER_KEY) || 'null'); } catch { return null; }
  });
  const [company, setCompany] = useState(null);
  const [toastMsg, setToastMsg] = useState(null);
  const [route, setRoute] = useState(() => parseHash());
  const t = useCallback((key) => translate(locale, key), [locale]);
  const setLocale = useCallback((l) => {
    setLocaleState(l);
    try { localStorage.setItem(LOCALE_KEY, l); } catch { /* noop */ }
  }, []);
  useEffect(() => {
    document.documentElement.lang = locale;
    document.documentElement.dir = locale === 'ar' ? 'rtl' : 'ltr';
    document.title = translate(locale, 'brand');
  }, [locale]);
  useEffect(() => {
    const onHash = () => { setRoute(parseHash()); window.scrollTo(0, 0); };
    window.addEventListener('hashchange', onHash);
    return () => window.removeEventListener('hashchange', onHash);
  }, []);
  useEffect(() => {
    if (!getToken()) return;
    let alive = true;
    api.get('/auth/me').then((d) => {
      if (!alive) return;
      const u = extractUser(d); if (u) setUser(u);
      const c = extractCompany(d); if (c) setCompany(c);
    }).catch((e) => {
      if (e instanceof ApiError && e.kind === 'unauthorized') { setToken(null); setUser(null); }
    });
    return () => { alive = false; };
  }, []);
  const toast = useCallback((message, kind = 'good') => {
    setToastMsg({ message, kind, id: Date.now() });
    setTimeout(() => setToastMsg(null), 4200);
  }, []);
  const signOut = useCallback(async () => {
    try { await api.post('/auth/logout', {}); } catch { /* local sign-out regardless */ }
    setToken(null); setUser(null); setCompany(null);
    try { localStorage.removeItem(USER_KEY); } catch { /* noop */ }
    navigate('/');
  }, []);
  const ctx = useMemo(() => ({
    locale, setLocale, t, user, setUser, company, setCompany, toast, signOut,
    currency: company?.currency || user?.currency || 'USD',
  }), [locale, setLocale, t, user, company, toast, signOut]);
  const [head, sub] = route.parts;
  let page;
  if (head === 'login') page = <Login />;
  else if (head === 'register') page = <Register params={route.params} />;
  else if (head === 'pending') page = <PendingAccess />;
  else if (head === 'onboarding') page = <Onboarding params={route.params} />;
  else if (head === 'sso-callback' || (head === 'auth' && sub === 'sso' && route.parts[2] === 'callback')) page = <SsoCallback params={route.params} />;
  else if (head === 'app') {
    page = (user || getToken()) ? <AppShell view={sub || 'dashboard'} /> : <Login />;
  } else page = <Landing />;
  return (
    <Ctx.Provider value={ctx}>
      {page}
      {toastMsg && <div className={`toast toast-${toastMsg.kind}`} role="status">{toastMsg.message}</div>}
    </Ctx.Provider>
  );
}
