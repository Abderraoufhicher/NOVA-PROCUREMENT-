# Integrations — NOVA Procurement

Implemented in-backend: CSV import (partners/products/purchase
requests/purchase orders, idempotent by `external_ref`), analytics CSV
export, document upload/download with SHA-256, notification records.

Adapters requiring external configuration (nothing is claimed working
until configured): NOVA Identity SSO (`IDENTITY_*`, client registration
required — see identity-integration.md), SMTP email sending (`SMTP_*`;
unconfigured = `email_sent:false`), platform product-catalog
registration (`GET /api/config` exposes the entry; registering it is a
platform-admin action). No payment-gateway, e-invoicing/government
submission, or supplier-portal integration is implemented or claimed;
accounts payable records payments, it does not move money.
