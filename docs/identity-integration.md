# NOVA Identity integration — NOVA Procurement

Relying party only; authorization stays product-owned. A central Identity
account alone grants **no** access to any company.

- Client: `nova-procurement`, audience `nova-procurement`, scopes
  `openid profile email`, authorization-code flow with PKCE S256, exact
  redirect-URI allowlist (`IDENTITY_REDIRECT_URIS`).
- `GET /api/auth/sso/config` returns the authorize URL plus
  verifier/state/nonce. `POST /api/auth/sso/callback` exchanges the code
  and validates RS256 ID (and access) tokens against the Identity JWKS:
  signature, issuer, audience, expiry, nonce, subject.
- First SSO login creates a **pending** user (no company, role `pending`);
  tenant endpoints return 403 until an Admin assigns company + role via
  `POST /api/users/{id}/assign`. A verified email matching an existing
  local user links that account instead.
- `POST /api/auth/sso/logout` revokes the refresh token at Identity when
  configured. If Identity is unreachable, SSO returns 503 and existing
  local sessions/login keep working.
- External configuration required before live SSO: register the
  `nova-procurement` client (redirect URIs, scopes, audience) and the
  product-catalog entry (`GET /api/config`) in the platform/Identity
  admin, then set `IDENTITY_ISSUER` (+ secret/JWKS if issued). Listing
  does not mean live SSO is complete until that registration exists.
