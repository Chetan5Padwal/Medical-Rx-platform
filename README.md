# MyMedicals — Multi-Tenant 4-Step Medical Store Automation Platform (v2.0)

A lightweight, multi-tenant Python FastAPI automation backend supporting **1 to 100+ isolated medical store clients** on a single AWS EC2 instance (`api.mymedicals.in` + optional wildcard `*.mymedicals.in`), strictly scoped to the 4-stage Rx workflow (no customer catalog, no shopping cart, no automated Rx approval).

## Multi-Tenant Highlights
- **Per-Store Tenant Table (`stores`)**: Each client pharmacy has its own `slug`, timings, order form URL, WhatsApp bot credentials, owner personal WhatsApp alert number (`pharmacist_whatsapp_number`), Razorpay/UPI credentials, and optional Google Sheet ID.
- **Encryption & Hashing at Rest**: Per-store WhatsApp access tokens, app secrets, and Razorpay secrets are encrypted in PostgreSQL using `cryptography.fernet` (`MASTER_ENCRYPTION_KEY`); store `X-Admin-API-Key` and webhook secrets are stored strictly as SHA-256 hashes.
- **Zero Cross-Tenant Leakage**: Every admin endpoint derives `store_id` strictly from `X-Admin-API-Key` and scopes all order queries, prescription downloads (`prescriptions/<store_slug>/...`), and notification retries to that store.
- **Zero-Restart Client Onboarding**: Onboard Client #2 through #20+ via `POST /api/v1/superadmin/stores` (`X-Superadmin-API-Key`) without editing `.env`, Nginx, or restarting FastAPI.

## Key API Endpoints

### Superadmin Onboarding (`X-Superadmin-API-Key`)
- `POST /api/v1/superadmin/stores` — Provision a new store; returns one-time generated keys + ready-to-paste webhook URLs
- `GET /api/v1/superadmin/stores` / `GET /api/v1/superadmin/stores/{store_slug}` — View onboarded stores (never exposes secrets)
- `PATCH /api/v1/superadmin/stores/{store_slug}` — Update store config or suspend (`is_active: false`)
- `POST /api/v1/superadmin/stores/{store_slug}/rotate-admin-key` — Immediately revoke old `X-Admin-API-Key` and issue a new one

### 4-Stage Store Workflow
- **Stage 1 (WhatsApp Inquiry):** `GET/POST /webhooks/whatsapp/{store_slug}` (or unified `POST /webhooks/whatsapp` routing automatically by Meta's `metadata.phone_number_id`)
- **Stage 2 (Order Intake):** `POST /api/v1/{store_slug}/orders/submit` (multipart Rx upload) and `POST /api/v1/{store_slug}/orders/intake-webhook` (JSON forward); also supports Nginx wildcard `X-Store-Slug` header on `/api/v1/orders/submit`
- **Stage 3 (Pharmacist Verification — `X-Admin-API-Key`):** `GET /api/v1/admin/me`, `GET /api/v1/admin/orders`, `GET /api/v1/admin/orders/{order_id}`, `GET /api/v1/admin/orders/{order_id}/prescription`, `POST .../confirm`, `POST .../reject`, `POST .../status`, `POST /api/v1/admin/notifications/retry`
- **Stage 4 (Payment & Sheets Webhooks):** `POST /webhooks/payments/razorpay/{store_slug}` and `POST /webhooks/sheets/{store_slug}/pharmacist-action`

## Quick Start & Tests

```bash
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
cp .env.example .env
pytest -v
uvicorn app.main:app --reload
```
