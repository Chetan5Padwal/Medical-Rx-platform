"""CLI helper to onboard a new medical store client onto the multi-tenant MyMedicals API.

Calls POST /api/v1/superadmin/stores and prints the newly generated credentials and
per-client webhook/API URLs (WhatsApp, Razorpay/UPI, Form Submit, Google Sheets).

Example (Razorpay store):
    python scripts/onboard_client.py \
      --api-url https://api.mymedicals.in \
      --superadmin-key "$SUPERADMIN_API_KEY" \
      --slug citycare \
      --name "CityCare Pharmacy" \
      --form-url "https://citycare.mymedicals.in/order-form" \
      --owner-phone 919876543210 \
      --wa-phone-id 482910374651234 \
      --wa-token "EAAG..." \
      --wa-app-secret "app_secret_here" \
      --payment-provider razorpay \
      --razorpay-key-id "rzp_live_xxx" \
      --razorpay-key-secret "secret_xxx" \
      --razorpay-webhook-secret "whsec_xxx"

Example (Direct UPI Link store — no Razorpay needed):
    python scripts/onboard_client.py \
      --api-url https://api.mymedicals.in \
      --superadmin-key "$SUPERADMIN_API_KEY" \
      --slug lifecare \
      --name "LifeCare Medicals" \
      --form-url "https://lifecare.mymedicals.in/order-form" \
      --owner-phone 919822334455 \
      --payment-provider upi_link \
      --upi-vpa "lifecare@okicici"
"""

import argparse
import os
import sys

import httpx


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Onboard a new medical store client into MyMedicals Multi-Tenant API."
    )
    parser.add_argument(
        "--api-url",
        default=os.getenv("BASE_URL", "https://api.mymedicals.in"),
        help="Base URL of your deployed FastAPI backend (default: BASE_URL env or https://api.mymedicals.in)",
    )
    parser.add_argument(
        "--superadmin-key",
        default=os.getenv("SUPERADMIN_API_KEY", ""),
        help="Platform X-Superadmin-API-Key (default: SUPERADMIN_API_KEY env)",
    )
    parser.add_argument("--slug", required=True, help="Unique lowercase store slug (e.g. citycare)")
    parser.add_argument("--name", required=True, help="Display name of the medical store")
    parser.add_argument("--form-url", required=True, help="Client's order form URL")
    parser.add_argument("--open-time", default="09:00 AM")
    parser.add_argument("--close-time", default="09:30 PM")
    parser.add_argument("--open-days", default="Monday to Sunday")
    parser.add_argument("--address", default="")
    parser.add_argument("--store-phone", default="")
    parser.add_argument(
        "--owner-phone",
        required=True,
        help="Store owner/pharmacist PERSONAL WhatsApp number (e.g. 919876543210)",
    )
    parser.add_argument("--wa-phone-id", default=None, help="Client's Meta WhatsApp Phone Number ID")
    parser.add_argument("--wa-token", default=None, help="Client's Permanent Meta System User Token")
    parser.add_argument("--wa-app-secret", default=None, help="Client's Meta App Secret")
    parser.add_argument(
        "--wa-mock",
        action="store_true",
        help="Enable WhatsApp mock mode for sandbox testing before going live",
    )
    parser.add_argument(
        "--payment-provider",
        choices=["razorpay", "upi_link", "mock"],
        default="razorpay",
    )
    parser.add_argument("--razorpay-key-id", default=None)
    parser.add_argument("--razorpay-key-secret", default=None)
    parser.add_argument("--razorpay-webhook-secret", default=None)
    parser.add_argument("--upi-vpa", default=None, help="Store UPI ID when --payment-provider=upi_link")
    parser.add_argument("--google-sheet-id", default=None, help="Optional Google Sheet ID for this store")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if not args.superadmin_key:
        print("ERROR: Provide --superadmin-key or set SUPERADMIN_API_KEY env var.", file=sys.stderr)
        return 1

    payload = {
        "slug": args.slug,
        "store_name": args.name,
        "open_time": args.open_time,
        "close_time": args.close_time,
        "open_days": args.open_days,
        "store_address": args.address,
        "store_phone": args.store_phone or f"+{args.owner_phone.lstrip('+')}",
        "order_form_url": args.form_url,
        "whatsapp_mock_mode": args.wa_mock,
        "whatsapp_phone_number_id": args.wa_phone_id,
        "whatsapp_access_token": args.wa_token,
        "whatsapp_app_secret": args.wa_app_secret,
        "pharmacist_whatsapp_number": args.owner_phone,
        "payment_provider": args.payment_provider,
        "razorpay_key_id": args.razorpay_key_id,
        "razorpay_key_secret": args.razorpay_key_secret,
        "razorpay_webhook_secret": args.razorpay_webhook_secret,
        "store_upi_vpa": args.upi_vpa,
        "google_sheets_enabled": bool(args.google_sheet_id),
        "google_sheets_spreadsheet_id": args.google_sheet_id,
    }

    url = f"{args.api_url.rstrip('/')}/api/v1/superadmin/stores"
    response = httpx.post(
        url,
        headers={"X-Superadmin-API-Key": args.superadmin_key},
        json=payload,
        timeout=20.0,
    )
    if response.status_code != 201:
        print(f"FAILED ({response.status_code}): {response.text}", file=sys.stderr)
        return 1

    data = response.json()
    store = data["store"]
    eps = data["endpoints"]

    print("\n" + "=" * 72)
    print(f" CLIENT ONBOARDED SUCCESSFULLY: {store['store_name']} ({store['slug']})")
    print("=" * 72)
    print("\n[SAVE THESE SECRETS NOW — SHOWN ONLY ONCE]")
    print(f"  X-Admin-API-Key        : {data['admin_api_key']}")
    print(f"  X-Form-Webhook-Secret  : {data['form_webhook_secret']}")
    print(f"  X-Sheets-Webhook-Secret: {data['sheets_webhook_secret']}")
    print(f"  WhatsApp Verify Token  : {data['whatsapp_verify_token']}")
    print("\n[PER-CLIENT ENDPOINTS TO CONFIGURE]")
    print(f"  1. Order Form Submit   : {eps['order_submit']}")
    print(f"  2. EC2 Intake Webhook  : {eps['intake_webhook']}")
    print(f"  3. Meta WA Webhook     : {eps['whatsapp_webhook']}")
    print(f"  4. Razorpay Webhook    : {eps['razorpay_webhook']}")
    print(f"  5. Google Sheets Hook  : {eps['sheets_webhook']}")
    print(f"  6. Admin Panel Orders  : {eps['admin_orders']}")
    print("=" * 72 + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
