# NOVA Procurement — frontend

React + Vite SPA. Arabic is the default locale (full RTL), with English and
French at complete key parity (see `test/i18n.test.js`).

## Run
```bash
npm install
npm run dev        # http://localhost:5173
npm test           # i18n parity / RTL / utils / permissions
npm run build      # production bundle in dist/
```

## API
Base URL comes from `VITE_API_BASE_URL` (default `http://localhost:8000`);
an explicitly empty value means same-origin, which is how the self-hosted
Docker image serves the API behind the reverse proxy. All calls go to
`/api/...`: generic resources (`/api/purchase-requests`, `/api/partners`, …)
plus domain endpoints (`/api/dashboard`, `/api/analytics/<report>`,
`/api/purchase-requests/<id>/approve|reject|submit-request|messages|…`,
`/api/import/<kind>`, `/api/identity/config`). When the backend is
unreachable the shell still renders with empty states and an offline banner;
the purchase-order cart is kept as a local draft.
