"""Comprehensive multi-tenant onboarding & cross-tenant isolation security tests."""

import hashlib
import hmac
import json

from app.models import NotificationLog, NotificationStatus, Order, Store
from app.services.whatsapp import WhatsAppService

CITYCARE_PDF = b"%PDF-1.4\n% CityCare Patient Rx Secret Content\n%%EOF"
LIFECARE_PDF = b"%PDF-1.4\n% LifeCare Patient Rx Secret Content\n%%EOF"


def _sign_hmac(secret: str, payload: bytes, prefix: str = "") -> str:
    digest = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    return f"{prefix}{digest}"


def _provision_two_stores(client, test_settings):
    sa_headers = {"X-Superadmin-API-Key": test_settings.superadmin_api_key}

    citycare_res = client.post(
        "/api/v1/superadmin/stores",
        headers=sa_headers,
        json={
            "slug": "citycare",
            "store_name": "CityCare Pharmacy",
            "open_time": "08:00 AM",
            "close_time": "10:00 PM",
            "store_address": "10 MG Road, Pune",
            "store_phone": "+919111111111",
            "order_form_url": "https://citycare.mymedicals.in/order",
            "whatsapp_mock_mode": True,
            "whatsapp_phone_number_id": "200000000000011",
            "whatsapp_access_token": "citycare-raw-wa-token-secret",
            "whatsapp_app_secret": "citycare-wa-app-secret",
            "pharmacist_whatsapp_number": "919111111111",
            "payment_provider": "mock",
            "razorpay_key_id": "rzp_live_citycare",
            "razorpay_key_secret": "citycare-rzp-key-secret",
            "razorpay_webhook_secret": "citycare-rzp-webhook-secret",
        },
    )
    assert citycare_res.status_code == 201

    lifecare_res = client.post(
        "/api/v1/superadmin/stores",
        headers=sa_headers,
        json={
            "slug": "lifecare",
            "store_name": "LifeCare Medicals",
            "open_time": "09:30 AM",
            "close_time": "11:00 PM",
            "store_address": "25 Ring Road, Surat",
            "store_phone": "+919222222222",
            "order_form_url": "https://lifecare.mymedicals.in/order",
            "whatsapp_mock_mode": True,
            "whatsapp_phone_number_id": "200000000000022",
            "whatsapp_access_token": "lifecare-raw-wa-token-secret",
            "whatsapp_app_secret": "lifecare-wa-app-secret",
            "pharmacist_whatsapp_number": "919222222222",
            "payment_provider": "upi_link",
            "store_upi_vpa": "lifecare@okicici",
            "razorpay_webhook_secret": "lifecare-rzp-webhook-secret",
        },
    )
    assert lifecare_res.status_code == 201

    return citycare_res.json(), lifecare_res.json()


def test_superadmin_onboarding_encryption_at_rest_and_key_rotation(
    client, test_settings, db_manager_fixture
):
    # Unauthenticated superadmin call must be rejected
    assert client.get("/api/v1/superadmin/stores").status_code == 401

    citycare, lifecare = _provision_two_stores(client, test_settings)
    assert citycare["endpoints"]["order_submit"] == "https://api.mymedicals.in/api/v1/citycare/orders/submit"
    assert citycare["endpoints"]["whatsapp_webhook"] == "https://api.mymedicals.in/webhooks/whatsapp/citycare"
    assert citycare["endpoints"]["razorpay_webhook"] == "https://api.mymedicals.in/webhooks/payments/razorpay/citycare"

    # Secrets must be encrypted/hashed in DB — NEVER plaintext
    with db_manager_fixture.session_factory() as db:
        cc_row = db.query(Store).filter(Store.slug == "citycare").first()
        assert cc_row is not None
        assert cc_row.whatsapp_access_token_enc != "citycare-raw-wa-token-secret"
        assert cc_row.whatsapp_app_secret_enc != "citycare-wa-app-secret"
        assert cc_row.razorpay_key_secret_enc != "citycare-rzp-key-secret"
        assert cc_row.razorpay_webhook_secret_enc != "citycare-rzp-webhook-secret"
        assert cc_row.admin_api_key_hash != citycare["admin_api_key"]

    # Superadmin list never exposes secrets
    sa_headers = {"X-Superadmin-API-Key": test_settings.superadmin_api_key}
    stores_list = client.get("/api/v1/superadmin/stores", headers=sa_headers).json()
    slugs = {s["slug"] for s in stores_list}
    assert {"default", "citycare", "lifecare"}.issubset(slugs)
    for item in stores_list:
        assert "whatsapp_access_token" not in item
        assert "razorpay_key_secret" not in item
        assert "admin_api_key" not in item

    # Rotate CityCare admin key -> old key revoked immediately, new key works
    old_key = citycare["admin_api_key"]
    assert client.get("/api/v1/admin/me", headers={"X-Admin-API-Key": old_key}).status_code == 200
    rot = client.post(
        "/api/v1/superadmin/stores/citycare/rotate-admin-key", headers=sa_headers
    )
    assert rot.status_code == 200
    new_key = rot.json()["admin_api_key"]
    assert new_key != old_key
    assert client.get("/api/v1/admin/me", headers={"X-Admin-API-Key": old_key}).status_code == 401
    assert client.get("/api/v1/admin/me", headers={"X-Admin-API-Key": new_key}).status_code == 200


def test_whatsapp_multi_tenant_routing_and_signature_isolation(
    client, test_settings, db_manager_fixture
):
    citycare, lifecare = _provision_two_stores(client, test_settings)

    # Verify token isolation per store
    assert (
        client.get(
            "/webhooks/whatsapp/citycare",
            params={
                "hub.mode": "subscribe",
                "hub.verify_token": lifecare["whatsapp_verify_token"],
                "hub.challenge": "ch-1",
            },
        ).status_code
        == 403
    )
    assert (
        client.get(
            "/webhooks/whatsapp/citycare",
            params={
                "hub.mode": "subscribe",
                "hub.verify_token": citycare["whatsapp_verify_token"],
                "hub.challenge": "ch-1",
            },
        ).status_code
        == 200
    )

    # Per-slug webhook rejects foreign store's HMAC signature
    cc_payload = {
        "entry": [
            {
                "changes": [
                    {
                        "value": {
                            "metadata": {"phone_number_id": "200000000000011"},
                            "messages": [
                                {
                                    "from": "919800000001",
                                    "id": "wamid.cc.hi.1",
                                    "type": "text",
                                    "text": {"body": "Hi"},
                                }
                            ],
                        }
                    }
                ]
            }
        ]
    }
    raw_cc = json.dumps(cc_payload).encode("utf-8")
    wrong_sig = _sign_hmac("lifecare-wa-app-secret", raw_cc, prefix="sha256=")
    assert (
        client.post(
            "/webhooks/whatsapp/citycare",
            content=raw_cc,
            headers={"Content-Type": "application/json", "X-Hub-Signature-256": wrong_sig},
        ).status_code
        == 403
    )

    right_sig = _sign_hmac("citycare-wa-app-secret", raw_cc, prefix="sha256=")
    ok_cc = client.post(
        "/webhooks/whatsapp/citycare",
        content=raw_cc,
        headers={"Content-Type": "application/json", "X-Hub-Signature-256": right_sig},
    )
    assert ok_cc.status_code == 200
    assert ok_cc.json()["store_slug"] == "citycare"
    assert ok_cc.json()["replied"] == 1

    # Unified /webhooks/whatsapp auto-routes to LifeCare using metadata.phone_number_id
    lc_payload = {
        "entry": [
            {
                "changes": [
                    {
                        "value": {
                            "metadata": {"phone_number_id": "200000000000022"},
                            "messages": [
                                {
                                    "from": "919800000002",
                                    "id": "wamid.lc.hi.1",
                                    "type": "text",
                                    "text": {"body": "Hi"},
                                }
                            ],
                        }
                    }
                ]
            }
        ]
    }
    raw_lc = json.dumps(lc_payload).encode("utf-8")
    lc_sig = _sign_hmac("lifecare-wa-app-secret", raw_lc, prefix="sha256=")
    ok_lc = client.post(
        "/webhooks/whatsapp",
        content=raw_lc,
        headers={"Content-Type": "application/json", "X-Hub-Signature-256": lc_sig},
    )
    assert ok_lc.status_code == 200
    assert ok_lc.json()["store_slug"] == "lifecare"
    assert ok_lc.json()["replied"] == 1

    # Confirm each customer received ONLY that store's name & form URL
    with db_manager_fixture.session_factory() as db:
        cc_log = db.query(NotificationLog).filter(NotificationLog.recipient_phone == "919800000001").first()
        lc_log = db.query(NotificationLog).filter(NotificationLog.recipient_phone == "919800000002").first()
        assert "CityCare Pharmacy" in cc_log.payload_json
        assert "https://citycare.mymedicals.in/order" in cc_log.payload_json
        assert "LifeCare Medicals" in lc_log.payload_json
        assert "https://lifecare.mymedicals.in/order" in lc_log.payload_json


def test_strict_cross_tenant_isolation_orders_prescriptions_payments_and_retries(
    client, test_settings, db_manager_fixture, monkeypatch
):
    citycare, lifecare = _provision_two_stores(client, test_settings)
    cc_admin = {"X-Admin-API-Key": citycare["admin_api_key"]}
    lc_admin = {"X-Admin-API-Key": lifecare["admin_api_key"]}

    # 1. Submit one order to CityCare (path slug) and one to LifeCare (wildcard X-Store-Slug header)
    cc_submit = client.post(
        "/api/v1/citycare/orders/submit",
        data={
            "full_name": "City Patient",
            "mobile_number": "9810000001",
            "fulfillment_type": "delivery",
            "delivery_address": "11 Pune Rd",
        },
        files={"prescription": ("city_rx.pdf", CITYCARE_PDF, "application/pdf")},
    )
    assert cc_submit.status_code == 201
    cc_order_id = cc_submit.json()["order_id"]
    assert cc_submit.json()["store_slug"] == "citycare"

    lc_submit = client.post(
        "/api/v1/orders/submit",
        headers={"X-Store-Slug": "lifecare"},
        data={
            "full_name": "Life Patient",
            "mobile_number": "9820000002",
            "fulfillment_type": "store_pickup",
        },
        files={"prescription": ("life_rx.pdf", LIFECARE_PDF, "application/pdf")},
    )
    assert lc_submit.status_code == 201
    lc_order_id = lc_submit.json()["order_id"]
    assert lc_submit.json()["store_slug"] == "lifecare"

    # 2. Verify storage paths are strictly partitioned per store_slug & owner alerts went to each store's own phone
    with db_manager_fixture.session_factory() as db:
        cc_order = db.query(Order).filter(Order.order_id == cc_order_id).first()
        lc_order = db.query(Order).filter(Order.order_id == lc_order_id).first()
        assert cc_order.prescription_path.startswith("citycare/")
        assert lc_order.prescription_path.startswith("lifecare/")
        assert cc_order.store_id != lc_order.store_id

        cc_owner_alert = (
            db.query(NotificationLog)
            .filter(
                NotificationLog.order_id == cc_order_id,
                NotificationLog.notification_type == "pharmacist_new_order",
            )
            .first()
        )
        lc_owner_alert = (
            db.query(NotificationLog)
            .filter(
                NotificationLog.order_id == lc_order_id,
                NotificationLog.notification_type == "pharmacist_new_order",
            )
            .first()
        )
        assert cc_owner_alert.recipient_phone == "919111111111"
        assert lc_owner_alert.recipient_phone == "919222222222"

    # 3. Same external_reference allowed across different stores without collision; secrets isolated
    ext_body = {
        "full_name": "Shared Ref User",
        "mobile_number": "9830000003",
        "fulfillment_type": "store_pickup",
        "prescription_path": "/ec2/rx.pdf",
        "prescription_filename": "rx.pdf",
        "external_reference": "FORM-777",
    }
    # LifeCare secret rejected on CityCare intake endpoint
    assert (
        client.post(
            "/api/v1/citycare/orders/intake-webhook",
            json=ext_body,
            headers={"X-Form-Webhook-Secret": lifecare["form_webhook_secret"]},
        ).status_code
        == 401
    )
    cc_ext = client.post(
        "/api/v1/citycare/orders/intake-webhook",
        json=ext_body,
        headers={"X-Form-Webhook-Secret": citycare["form_webhook_secret"]},
    )
    lc_ext = client.post(
        "/api/v1/lifecare/orders/intake-webhook",
        json=ext_body,
        headers={"X-Form-Webhook-Secret": lifecare["form_webhook_secret"]},
    )
    assert cc_ext.status_code == 201 and lc_ext.status_code == 201
    assert cc_ext.json()["order_id"] != lc_ext.json()["order_id"]

    # 4. STRICT CROSS-TENANT ADMIN ISOLATION: CityCare CANNOT view, download, confirm, reject, or update LifeCare's order!
    cc_list_ids = {o["order_id"] for o in client.get("/api/v1/admin/orders", headers=cc_admin).json()}
    lc_list_ids = {o["order_id"] for o in client.get("/api/v1/admin/orders", headers=lc_admin).json()}
    assert cc_order_id in cc_list_ids and lc_order_id not in cc_list_ids
    assert lc_order_id in lc_list_ids and cc_order_id not in lc_list_ids

    assert client.get(f"/api/v1/admin/orders/{lc_order_id}", headers=cc_admin).status_code == 404
    assert (
        client.get(f"/api/v1/admin/orders/{lc_order_id}/prescription", headers=cc_admin).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/v1/admin/orders/{lc_order_id}/confirm",
            json={
                "pharmacist_name": "Attacker",
                "stock_verified": True,
                "medicines_details": "Med",
                "final_bill_amount": "10.00",
            },
            headers=cc_admin,
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/v1/admin/orders/{lc_order_id}/reject",
            json={"pharmacist_name": "Attacker", "rejection_reason": "Fake"},
            headers=cc_admin,
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/v1/admin/orders/{lc_order_id}/status",
            json={"pharmacist_name": "Attacker", "status": "COMPLETED"},
            headers=cc_admin,
        ).status_code
        == 404
    )

    # Each store CAN download its own prescription cleanly
    assert (
        client.get(f"/api/v1/admin/orders/{cc_order_id}/prescription", headers=cc_admin).content
        == CITYCARE_PDF
    )
    assert (
        client.get(f"/api/v1/admin/orders/{lc_order_id}/prescription", headers=lc_admin).content
        == LIFECARE_PDF
    )

    # 5. Confirm LifeCare order -> uses LifeCare's UPI VPA (not CityCare's mock provider)
    lc_confirm = client.post(
        f"/api/v1/admin/orders/{lc_order_id}/confirm",
        json={
            "pharmacist_name": "Dr. Mehta",
            "stock_verified": True,
            "medicines_details": "Dolo 650 x 15",
            "final_bill_amount": "120.00",
        },
        headers=lc_admin,
    )
    assert lc_confirm.status_code == 200
    assert "lifecare%40okicici" in lc_confirm.json()["payment_link_url"]

    # 6. PAYMENT & SHEETS WEBHOOK ISOLATION:
    # CityCare's valid Razorpay webhook CANNOT mark LifeCare's order paid!
    cross_rzp = {
        "event": "payment_link.paid",
        "payload": {
            "payment_link": {"entity": {"reference_id": lc_order_id, "amount_paid": 12000}},
            "payment": {"entity": {"id": "pay_CrossTenantAttempt", "amount": 12000}},
        },
    }
    raw_cross = json.dumps(cross_rzp).encode("utf-8")
    cc_rzp_sig = _sign_hmac("citycare-rzp-webhook-secret", raw_cross)
    # Signed with CityCare secret on CityCare endpoint -> must NOT find LifeCare order
    cross_res = client.post(
        "/webhooks/payments/razorpay/citycare",
        content=raw_cross,
        headers={"Content-Type": "application/json", "X-Razorpay-Signature": cc_rzp_sig},
    )
    assert cross_res.status_code == 200
    assert cross_res.json()["status"] == "order_not_found"

    # Signed with CityCare secret on LifeCare endpoint -> 403 Forbidden
    assert (
        client.post(
            "/webhooks/payments/razorpay/lifecare",
            content=raw_cross,
            headers={"Content-Type": "application/json", "X-Razorpay-Signature": cc_rzp_sig},
        ).status_code
        == 403
    )

    # Google Sheets webhook for CityCare cannot act on LifeCare's order
    assert (
        client.post(
            "/webhooks/sheets/citycare/pharmacist-action",
            json={
                "order_id": lc_order_id,
                "action": "reject",
                "pharmacist_name": "Wrong Store",
                "rejection_reason": "Cross-tenant test",
            },
            headers={"X-Sheets-Webhook-Secret": citycare["sheets_webhook_secret"]},
        ).status_code
        == 404
    )

    # LifeCare's order is STILL AWAITING_PAYMENT (completely unaffected!)
    assert (
        client.get(f"/api/v1/admin/orders/{lc_order_id}", headers=lc_admin).json()["order"]["status"]
        == "AWAITING_PAYMENT"
    )

    # 7. Notification Retry Isolation: failing notifications in both stores -> retrying CityCare ONLY retries CityCare
    async def fail_send(_self, _payload):
        raise RuntimeError("Transient outage")

    monkeypatch.setattr(WhatsAppService, "_send_http", fail_send)
    client.post(
        "/api/v1/citycare/orders/submit",
        data={
            "full_name": "Fail CC",
            "mobile_number": "9840000001",
            "fulfillment_type": "store_pickup",
        },
        files={"prescription": ("f1.pdf", CITYCARE_PDF, "application/pdf")},
    )
    client.post(
        "/api/v1/lifecare/orders/submit",
        data={
            "full_name": "Fail LC",
            "mobile_number": "9840000002",
            "fulfillment_type": "store_pickup",
        },
        files={"prescription": ("f2.pdf", LIFECARE_PDF, "application/pdf")},
    )
    monkeypatch.undo()

    cc_retry = client.post("/api/v1/admin/notifications/retry", headers=cc_admin)
    assert cc_retry.status_code == 200
    assert cc_retry.json() == {"attempted": 1, "succeeded": 1, "failed": 0}

    # LifeCare's failed notification must STILL be FAILED until LifeCare retries it
    with db_manager_fixture.session_factory() as db:
        lc_store_id = lifecare["store"]["id"]
        lc_failed = (
            db.query(NotificationLog)
            .filter(
                NotificationLog.store_id == lc_store_id,
                NotificationLog.status == NotificationStatus.FAILED.value,
            )
            .count()
        )
        assert lc_failed == 1

    # 8. Store suspension immediately blocks suspended store without affecting other stores
    sa_headers = {"X-Superadmin-API-Key": test_settings.superadmin_api_key}
    suspend = client.patch(
        "/api/v1/superadmin/stores/citycare",
        json={"is_active": False},
        headers=sa_headers,
    )
    assert suspend.status_code == 200
    assert client.get("/api/v1/admin/orders", headers=cc_admin).status_code == 401
    assert (
        client.post(
            "/api/v1/citycare/orders/submit",
            data={
                "full_name": "Blocked",
                "mobile_number": "9850000001",
                "fulfillment_type": "store_pickup",
            },
            files={"prescription": ("b.pdf", CITYCARE_PDF, "application/pdf")},
        ).status_code
        == 404
    )
    # LifeCare remains completely operational
    assert client.get("/api/v1/admin/orders", headers=lc_admin).status_code == 200


def test_public_subdomain_store_identification_exposes_no_secrets(client, test_settings):
    _provision_two_stores(client, test_settings)

    cc_pub = client.get("/api/v1/citycare/public-info")
    assert cc_pub.status_code == 200
    body = cc_pub.json()
    assert body["slug"] == "citycare"
    assert body["store_name"] == "CityCare Pharmacy"
    assert body["open_time"] == "08:00 AM"
    # Must NEVER leak secrets, API keys, or owner personal WhatsApp
    assert "pharmacist_whatsapp_number" not in body
    assert "whatsapp_access_token" not in body
    assert "razorpay_key_id" not in body
    assert "admin_api_key" not in body

    # Also resolves via Nginx wildcard X-Store-Slug header
    lc_pub = client.get("/api/v1/public-info", headers={"X-Store-Slug": "lifecare"})
    assert lc_pub.status_code == 200
    assert lc_pub.json()["store_name"] == "LifeCare Medicals"

    # Unknown store slug returns 404
    assert client.get("/api/v1/nonexistent-store/public-info").status_code == 404

    # Hosted multi-tenant order form renders for active stores and 404s for unknown stores
    form_cc = client.get("/order/citycare")
    assert form_cc.status_code == 200
    assert "text/html" in form_cc.headers["content-type"]
    assert "rxOrderForm" in form_cc.text

    form_header = client.get("/order", headers={"X-Store-Slug": "lifecare"})
    assert form_header.status_code == 200
    assert "rxOrderForm" in form_header.text

    assert client.get("/order/nonexistent-store").status_code == 404


def test_agency_get_demo_page_and_lead_capture_flow(client, test_settings):
    page = client.get("/get-demo")
    assert page.status_code == 200
    assert "demoLeadForm" in page.text

    # Unauthenticated superadmin leads list must be rejected
    assert client.get("/api/v1/superadmin/leads").status_code == 401

    res = client.post(
        "/api/v1/public/demo-leads",
        json={
            "owner_name": "Rajesh Patil",
            "shop_name": "Patil Medicals",
            "city": "Nashik",
            "business_category": "Medical Shop / Pharmacy",
            "whatsapp_number": "9822113344",
            "source": "ig_reel",
        },
    )
    assert res.status_code == 201
    body = res.json()
    assert body["lead_id"].startswith("LEAD-")
    assert body["status"] == "NEW"
    assert "/order/default" in body["sample_order_form_url"]

    sa_headers = {"X-Superadmin-API-Key": test_settings.superadmin_api_key}
    leads = client.get("/api/v1/superadmin/leads", headers=sa_headers)
    assert leads.status_code == 200
    items = leads.json()
    assert len(items) == 1
    assert items[0]["shop_name"] == "Patil Medicals"
    assert items[0]["whatsapp_number"] == "919822113344"
    assert items[0]["source"] == "ig_reel"

