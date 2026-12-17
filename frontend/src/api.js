// API client for the NOVA Procurement backend.
// Contract: REST JSON under /api, Bearer-token auth, errors as { detail }.
// Base URL: VITE_API_BASE_URL overrides the default; development uses localhost,
// while production defaults to same-origin behind the reverse proxy.
const RAW_BASE = import.meta.env?.VITE_API_BASE_URL;
export const API_BASE = (RAW_BASE ?? (import.meta.env?.PROD ? '' : 'http://localhost:8000')).replace(/\/$/, '');
export const API_PREFIX = '/api';
export const TOKEN_KEY = 'nova_procurement_token';
const TIMEOUT_MS = 20000;

export class ApiError extends Error {
  constructor(message, { status = 0, kind = 'http', data = null } = {}) {
    super(message); this.status = status; this.kind = kind; this.data = data;
  }
}
export function kindForStatus(status) {
  if (status === 401) return 'unauthorized';
  if (status === 403) return 'forbidden';
  if (status === 404) return 'not_found';
  if (status === 409) return 'conflict';
  if (status === 400 || status === 422) return 'validation';
  if (status >= 500) return 'server';
  return 'http';
}
export function getToken() { try { return localStorage.getItem(TOKEN_KEY); } catch { return null; } }
export function setToken(t) {
  try { t ? localStorage.setItem(TOKEN_KEY, t) : localStorage.removeItem(TOKEN_KEY); } catch { /* noop */ }
}
function detailMessage(data, fallback) {
  if (!data) return fallback;
  const d = data.detail ?? data.message ?? data.error;
  if (typeof d === 'string') return d;
  if (Array.isArray(d)) return d.map((e) => (typeof e === 'string' ? e : e?.msg || JSON.stringify(e))).join(' · ') || fallback;
  if (d && typeof d === 'object') return d.message || JSON.stringify(d);
  return fallback;
}
async function request(path, { method = 'GET', body, auth = true } = {}) {
  const headers = {};
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  const token = getToken();
  if (auth && token) headers.Authorization = `Bearer ${token}`;
  const controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
  const timer = controller ? setTimeout(() => controller.abort(), TIMEOUT_MS) : null;
  let res;
  try {
    res = await fetch(`${API_BASE}${API_PREFIX}${path}`, {
      method, headers,
      body: body !== undefined ? JSON.stringify(body) : undefined,
      signal: controller?.signal,
    });
  } catch (e) {
    if (e?.name === 'AbortError') throw new ApiError('timeout', { kind: 'timeout' });
    throw new ApiError('network', { kind: 'network' });
  } finally { if (timer) clearTimeout(timer); }
  if (!res.ok) {
    let data = null;
    try {
      const text = await res.text();
      try { data = JSON.parse(text); } catch { if (text) data = { detail: text.slice(0, 300) }; }
    } catch { /* keep null */ }
    throw new ApiError(detailMessage(data, `HTTP ${res.status}`),
      { status: res.status, kind: kindForStatus(res.status), data });
  }
  if (res.status === 204) return null;
  const text = await res.text();
  if (!text) return null;
  try { return JSON.parse(text); } catch { return text; }
}
export const api = {
  get: (p, o) => request(p, o),
  post: (p, body, o) => request(p, { ...o, method: 'POST', body: body ?? {} }),
  patch: (p, body, o) => request(p, { ...o, method: 'PATCH', body }),
  put: (p, body, o) => request(p, { ...o, method: 'PUT', body }),
  del: (p, o) => request(p, { ...o, method: 'DELETE' }),
};
export function extractToken(data) {
  if (!data || typeof data !== 'object') return null;
  return data.access_token || data.token || data.jwt
    || data.tokens?.access_token || data.data?.access_token || null;
}
export function extractUser(data) {
  if (!data || typeof data !== 'object') return null;
  return data.user || data.me || (data.email || data.name ? data : null);
}
export function extractCompany(data) {
  if (!data || typeof data !== 'object') return null;
  return data.company || data.tenant || data.workspace || data.organization
    || data.user?.company || data.me?.company || null;
}
// NOVA Identity SSO: only follow a launch/authorize URL the backend returns.
export function identityLaunchUrl(config) {
  if (!config || typeof config !== 'object') return null;
  const enabled = config.enabled ?? config.sso_enabled ?? config.identity_enabled;
  if (enabled === false) return null;
  const url = config.launch_url || config.authorize_url || config.authorization_url
    || config.login_url || config.sso_url || config.url;
  if (typeof url === 'string' && /^https?:\/\//.test(url)) return url;
  const issuer = config.issuer || config.issuer_url;
  const clientId = config.client_id || config.clientId;
  if (issuer && clientId) {
    const redirect = config.redirect_uri
      || `${window.location.origin}${window.location.pathname}#/sso-callback`;
    const params = new URLSearchParams({
      client_id: clientId, response_type: 'code',
      scope: config.scope || 'openid profile email', redirect_uri: redirect,
    });
    return `${String(issuer).replace(/\/$/, '')}/authorize?${params}`;
  }
  return null;
}
