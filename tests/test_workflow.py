"""End-to-end tests covering all 4 stages, webhook signatures, deduplication, and retries."""

import hashlib
import hmac
import json

from app.models import NotificationLog, NotificationStatus, Store
from app.services.whatsapp import WhatsAppService

SAMPLE_PDF_BYTES = b"%PDF-1.4\n1 0 obj << /Type /Catalog >> endobj\n%%EOF"
SAMPLE_PNG_BYTES = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDRfake-png-content"


def _sign_hmac(secret: str, payload: bytes, prefix: str = "") -> str:
    digest = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    return f"{prefix}{digest}"


def test_health_and_ready(client):
    assert client.get("/health").status_code == 200
    assert client.get("/ready").status_code == 200


def test_stage1_whatsapp_webhook_verification(client):
    ok = client.get(
        "/webhooks/whatsapp",
        params={
            "hub.mode": "subscribe",
            "hub.verify_token": "test-wa-verify-token",
            "hub.challenge": "challenge-12345",
        },
    )
    assert ok.status_code == 200
    assert ok.text == "challenge-12345"

    bad = client.get(
        "/webhooks/whatsapp",
        params={
            "hub.mode": "subscribe",
            "hub.verify_token": "wrong-token",
            "hub.challenge": "challenge-12345",
        },
    )
    assert bad.status_code == 403


def test_stage1_whatsapp_hi_auto_reply_and_deduplication(client, test_settings, db_manager_fixture):
    payload = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "changes": [
                    {
                        "value": {
                            "metadata": {"phone_number_id": test_settings.whatsapp_phone_number_id},
                            "messages": [
                                {
                                    "from": "919876543210",
                                    "id": "wamid.inbound.001",
                                    "type": "text",
                                    "text": {"body": "Hi"},
                                }
                            ],
                        }
                    }
                ]
            }
        ],
    }
    raw = json.dumps(payload).encode("utf-8")

    bad_sig = client.post(
        "/webhooks/whatsapp",
        content=raw,
        headers={"Content-Type": "application/json", "X-Hub-Signature-256": "sha256=bad"},
    )
    assert bad_sig.status_code == 403

    sig = _sign_hmac(test_settings.whatsapp_app_secret, raw, prefix="sha256=")
    res1 = client.post(
        "/webhooks/whatsapp",
        content=raw,
        headers={"Content-Type": "application/json", "X-Hub-Signature-256": sig},
    )
    assert res1.status_code == 200
    assert res1.json() == {"status": "ok", "store_slug": "default", "replied": 1, "skipped": 0}

    res2 = client.post(
        "/webhooks/whatsapp",
        content=raw,
        headers={"Content-Type": "application/json", "X-Hub-Signature-256": sig},
    )
    assert res2.status_code == 200
    assert res2.json() == {"status": "ok", "store_slug": "default", "replied": 0, "skipped": 1}

    with db_manager_fixture.session_factory() as db:
        logs = db.query(NotificationLog).all()
        assert len(logs) == 1
        sent_body = json.loads(logs[0].payload_json)["text"]["body"]
        assert test_settings.store_name in sent_body
        assert test_settings.store_open_time in sent_body
        assert test_settings.existing_order_form_url in sent_body


def test_full_delivery_workflow_end_to_end(client, test_settings, db_manager_fixture):
    admin_headers = {"X-Admin-API-Key": test_settings.admin_api_key}

    submit_res = client.post(
        "/api/v1/orders/submit",
        data={
            "full_name": "Rohan Verma",
            "mobile_number": "9876543210",
            "fulfillment_type": "delivery",
            "delivery_address": "42 Park Lane, Jaipur",
        },
        files={"prescription": ("rx_rohan.pdf", SAMPLE_PDF_BYTES, "application/pdf")},
    )
    assert submit_res.status_code == 201
    order_id = submit_res.json()["order_id"]
    assert submit_res.json()["status"] == "PENDING_VERIFICATION"

    assert client.get("/api/v1/admin/orders").status_code == 401

    list_res = client.get(
        "/api/v1/admin/orders", params={"status": "PENDING_VERIFICATION"}, headers=admin_headers
    )
    assert list_res.status_code == 200
    assert len(list_res.json()) == 1
    assert list_res.json()[0]["order_id"] == order_id

    rx_res = client.get(f"/api/v1/admin/orders/{order_id}/prescription", headers=admin_headers)
    assert rx_res.status_code == 200
    assert rx_res.content == SAMPLE_PDF_BYTES
    assert rx_res.headers["cache-control"] == "no-store"

    bad_confirm = client.post(
        f"/api/v1/admin/orders/{order_id}/confirm",
        json={
            "pharmacist_name": "Dr. Amit",
            "stock_verified": False,
            "medicines_details": "Paracetamol 500mg x 10",
            "final_bill_amount": "245.50",
        },
        headers=admin_headers,
    )
    assert bad_confirm.status_code == 422

    confirm_payload = {
        "pharmacist_name": "Dr. Amit",
        "stock_verified": True,
        "medicines_details": "Paracetamol 500mg x 10, Cetirizine 10mg x 5",
        "final_bill_amount": "245.50",
        "pharmacist_notes": "All items in stock",
    }
    confirm_res = client.post(
        f"/api/v1/admin/orders/{order_id}/confirm",
        json=confirm_payload,
        headers=admin_headers,
    )
    assert confirm_res.status_code == 200
    confirm_data = confirm_res.json()
    assert confirm_data["order"]["status"] == "AWAITING_PAYMENT"
    assert confirm_data["payment_link_url"]
    assert confirm_data["notification_status"] == "SENT"

    # Double-clicking Confirm Order is idempotent
    assert (
        client.post(
            f"/api/v1/admin/orders/{order_id}/confirm",
            json=confirm_payload,
            headers=admin_headers,
        ).status_code
        == 200
    )

    # Cannot mark OUT_FOR_DELIVERY before payment is confirmed
    assert (
        client.post(
            f"/api/v1/admin/orders/{order_id}/status",
            json={"pharmacist_name": "Dr. Amit", "status": "OUT_FOR_DELIVERY"},
            headers=admin_headers,
        ).status_code
        == 409
    )

    rzp_event = {
        "event": "payment_link.paid",
        "payload": {
            "payment_link": {
                "entity": {
                    "id": confirm_data["order"]["payment_request_id"],
                    "reference_id": order_id,
                    "amount_paid": 24550,
                }
            },
            "payment": {"entity": {"id": "pay_TestRazorpay123", "amount": 24550}},
        },
    }
    raw_rzp = json.dumps(rzp_event).encode("utf-8")
    assert (
        client.post(
            "/webhooks/payments/razorpay",
            content=raw_rzp,
            headers={"Content-Type": "application/json", "X-Razorpay-Signature": "invalid"},
        ).status_code
        == 403
    )

    rzp_sig = _sign_hmac(test_settings.razorpay_webhook_secret, raw_rzp)
    paid_res = client.post(
        "/webhooks/payments/razorpay",
        content=raw_rzp,
        headers={"Content-Type": "application/json", "X-Razorpay-Signature": rzp_sig},
    )
    assert paid_res.status_code == 200
    assert paid_res.json() == {"status": "paid", "order_id": order_id}

    paid_dup = client.post(
        "/webhooks/payments/razorpay",
        content=raw_rzp,
        headers={"Content-Type": "application/json", "X-Razorpay-Signature": rzp_sig},
    )
    assert paid_dup.status_code == 200
    assert paid_dup.json()["status"] == "duplicate"

    out_res = client.post(
        f"/api/v1/admin/orders/{order_id}/status",
        json={
            "pharmacist_name": "Dr. Amit",
            "status": "OUT_FOR_DELIVERY",
            "note": "Rider Rajesh",
        },
        headers=admin_headers,
    )
    assert out_res.status_code == 200
    assert out_res.json()["status"] == "OUT_FOR_DELIVERY"

    done_res = client.post(
        f"/api/v1/admin/orders/{order_id}/status",
        json={"pharmacist_name": "Dr. Amit", "status": "COMPLETED"},
        headers=admin_headers,
    )
    assert done_res.status_code == 200
    assert done_res.json()["status"] == "COMPLETED"

    detail = client.get(f"/api/v1/admin/orders/{order_id}", headers=admin_headers).json()
    notif_types = [n["notification_type"] for n in detail["notifications"]]
    assert notif_types == [
        "pharmacist_new_order",
        "payment_request",
        "payment_confirmed",
        "pharmacist_payment_received",
        "out_for_delivery",
        "order_completed",
    ]


def test_validation_and_rejection_and_sheets_trigger(client, test_settings):
    admin_headers = {"X-Admin-API-Key": test_settings.admin_api_key}

    bad_file = client.post(
        "/api/v1/orders/submit",
        data={
            "full_name": "Meera Joshi",
            "mobile_number": "9812345678",
            "fulfillment_type": "store_pickup",
        },
        files={"prescription": ("fake.pdf", b"not-a-real-pdf", "application/pdf")},
    )
    assert bad_file.status_code == 400

    no_addr = client.post(
        "/api/v1/orders/submit",
        data={
            "full_name": "Meera Joshi",
            "mobile_number": "9812345678",
            "fulfillment_type": "delivery",
        },
        files={"prescription": ("rx.png", SAMPLE_PNG_BYTES, "image/png")},
    )
    assert no_addr.status_code == 422

    pickup = client.post(
        "/api/v1/orders/submit",
        data={
            "full_name": "Meera Joshi",
            "mobile_number": "9812345678",
            "fulfillment_type": "store_pickup",
        },
        files={"prescription": ("rx.png", SAMPLE_PNG_BYTES, "image/png")},
    )
    assert pickup.status_code == 201
    pickup_order_id = pickup.json()["order_id"]

    sheets_res = client.post(
        "/webhooks/sheets/pharmacist-action",
        json={
            "order_id": pickup_order_id,
            "action": "confirm",
            "pharmacist_name": "Pharmacist Neha",
            "stock_verified": True,
            "medicines_details": "Vitamin D3 60K x 4",
            "final_bill_amount": "180.00",
        },
        headers={"X-Sheets-Webhook-Secret": test_settings.sheets_webhook_secret},
    )
    assert sheets_res.status_code == 200
    assert sheets_res.json()["status"] == "AWAITING_PAYMENT"

    rzp_event = {
        "event": "payment_link.paid",
        "payload": {
            "payment_link": {"entity": {"reference_id": pickup_order_id, "amount_paid": 18000}},
            "payment": {"entity": {"id": "pay_Pickup456", "amount": 18000}},
        },
    }
    raw_rzp = json.dumps(rzp_event).encode("utf-8")
    rzp_sig = _sign_hmac(test_settings.razorpay_webhook_secret, raw_rzp)
    assert (
        client.post(
            "/webhooks/payments/razorpay",
            content=raw_rzp,
            headers={"Content-Type": "application/json", "X-Razorpay-Signature": rzp_sig},
        ).status_code
        == 200
    )

    assert (
        client.post(
            f"/api/v1/admin/orders/{pickup_order_id}/status",
            json={"pharmacist_name": "Pharmacist Neha", "status": "OUT_FOR_DELIVERY"},
            headers=admin_headers,
        ).status_code
        == 400
    )

    ready = client.post(
        f"/api/v1/admin/orders/{pickup_order_id}/status",
        json={"pharmacist_name": "Pharmacist Neha", "status": "READY_FOR_PICKUP"},
        headers=admin_headers,
    )
    assert ready.status_code == 200
    assert ready.json()["status"] == "READY_FOR_PICKUP"

    intake = client.post(
        "/api/v1/orders/intake-webhook",
        json={
            "full_name": "Vikram Singh",
            "mobile_number": "9811223344",
            "fulfillment_type": "store_pickup",
            "prescription_path": "/var/ec2/uploads/rx_blurry.jpg",
            "prescription_filename": "rx_blurry.jpg",
            "prescription_content_type": "image/jpeg",
            "external_reference": "EC2-9901",
        },
        headers={"X-Form-Webhook-Secret": test_settings.form_webhook_secret},
    )
    assert intake.status_code == 201
    rej_order_id = intake.json()["order_id"]

    intake_dup = client.post(
        "/api/v1/orders/intake-webhook",
        json={
            "full_name": "Vikram Singh",
            "mobile_number": "9811223344",
            "fulfillment_type": "store_pickup",
            "prescription_path": "/var/ec2/uploads/rx_blurry.jpg",
            "prescription_filename": "rx_blurry.jpg",
            "prescription_content_type": "image/jpeg",
            "external_reference": "EC2-9901",
        },
        headers={"X-Form-Webhook-Secret": test_settings.form_webhook_secret},
    )
    assert intake_dup.json()["order_id"] == rej_order_id

    reject_res = client.post(
        f"/api/v1/admin/orders/{rej_order_id}/reject",
        json={
            "pharmacist_name": "Dr. Amit",
            "rejection_reason": "Prescription image is blurry; please upload a clear photo.",
        },
        headers=admin_headers,
    )
    assert reject_res.status_code == 200
    assert reject_res.json()["status"] == "REJECTED"


def test_failed_notification_retry_handling(client, test_settings, db_manager_fixture, monkeypatch):
    admin_headers = {"X-Admin-API-Key": test_settings.admin_api_key}

    async def always_fail(_self, _payload):
        raise RuntimeError("Simulated Meta Graph API 503 outage")

    monkeypatch.setattr(WhatsAppService, "_send_http", always_fail)

    submit_res = client.post(
        "/api/v1/orders/submit",
        data={
            "full_name": "Anita Rao",
            "mobile_number": "9876001122",
            "fulfillment_type": "store_pickup",
        },
        files={"prescription": ("rx_anita.pdf", SAMPLE_PDF_BYTES, "application/pdf")},
    )
    assert submit_res.status_code == 201
    order_id = submit_res.json()["order_id"]

    with db_manager_fixture.session_factory() as db:
        log = db.query(NotificationLog).filter(NotificationLog.order_id == order_id).first()
        assert log is not None
        assert log.status == NotificationStatus.FAILED.value
        assert log.attempts == test_settings.http_max_retries

    monkeypatch.undo()
    retry_res = client.post("/api/v1/admin/notifications/retry", headers=admin_headers)
    assert retry_res.status_code == 200
    assert retry_res.json() == {"attempted": 1, "succeeded": 1, "failed": 0}

    with db_manager_fixture.session_factory() as db:
        log = db.query(NotificationLog).filter(NotificationLog.order_id == order_id).first()
        assert log.status == NotificationStatus.SENT.value
        assert log.last_error is None


def test_upi_intent_link_and_underpayment_protection(client, test_settings, db_manager_fixture):
    with db_manager_fixture.session_factory() as db:
        store = db.query(Store).filter(Store.slug == "default").first()
        store.payment_provider = "upi_link"
        db.commit()

    admin_headers = {"X-Admin-API-Key": test_settings.admin_api_key}
    submit_res = client.post(
        "/api/v1/orders/submit",
        data={
            "full_name": "Karan Patel",
            "mobile_number": "9820011223",
            "fulfillment_type": "store_pickup",
        },
        files={"prescription": ("rx_karan.pdf", SAMPLE_PDF_BYTES, "application/pdf")},
    )
    order_id = submit_res.json()["order_id"]

    confirm_res = client.post(
        f"/api/v1/admin/orders/{order_id}/confirm",
        json={
            "pharmacist_name": "Dr. Amit",
            "stock_verified": True,
            "medicines_details": "Amoxicillin 500mg x 6",
            "final_bill_amount": "300.00",
        },
        headers=admin_headers,
    )
    assert confirm_res.status_code == 200
    assert confirm_res.json()["payment_link_url"].startswith("upi://pay?")
    assert "am=300.00" in confirm_res.json()["payment_link_url"]

    rzp_underpay = {
        "event": "payment_link.paid",
        "payload": {
            "payment_link": {"entity": {"reference_id": order_id, "amount_paid": 10000}},
            "payment": {"entity": {"id": "pay_Underpay1", "amount": 10000}},
        },
    }
    raw = json.dumps(rzp_underpay).encode("utf-8")
    sig = _sign_hmac(test_settings.razorpay_webhook_secret, raw)
    res = client.post(
        "/webhooks/payments/razorpay",
        content=raw,
        headers={"Content-Type": "application/json", "X-Razorpay-Signature": sig},
    )
    assert res.status_code == 400
