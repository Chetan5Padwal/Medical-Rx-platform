"""Multi-tenant SQLAlchemy ORM models for the 4-stage medical store automation SaaS."""

from datetime import datetime, timezone
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class FulfillmentType(StrEnum):
    DELIVERY = "delivery"
    STORE_PICKUP = "store_pickup"


class OrderStatus(StrEnum):
    PENDING_VERIFICATION = "PENDING_VERIFICATION"
    AWAITING_PAYMENT = "AWAITING_PAYMENT"
    PAID = "PAID"
    READY_FOR_PICKUP = "READY_FOR_PICKUP"
    OUT_FOR_DELIVERY = "OUT_FOR_DELIVERY"
    COMPLETED = "COMPLETED"
    REJECTED = "REJECTED"


class PaymentStatus(StrEnum):
    UNPAID = "UNPAID"
    LINK_SENT = "LINK_SENT"
    PAID = "PAID"
    FAILED = "FAILED"


class NotificationStatus(StrEnum):
    PENDING = "PENDING"
    SENT = "SENT"
    FAILED = "FAILED"


class Store(Base):
    """Represents a single onboarded medical store tenant (supports 20..100+ stores)."""

    __tablename__ = "stores"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    slug: Mapped[str] = mapped_column(String(48), unique=True, index=True, nullable=False)
    store_name: Mapped[str] = mapped_column(String(150), nullable=False)
    open_time: Mapped[str] = mapped_column(String(32), default="09:00 AM", nullable=False)
    close_time: Mapped[str] = mapped_column(String(32), default="09:30 PM", nullable=False)
    open_days: Mapped[str] = mapped_column(String(64), default="Monday to Sunday", nullable=False)
    store_address: Mapped[str] = mapped_column(Text, default="", nullable=False)
    store_phone: Mapped[str] = mapped_column(String(32), default="", nullable=False)
    order_form_url: Mapped[str] = mapped_column(String(512), nullable=False)

    # Per-store WhatsApp Business Cloud API credentials (secrets encrypted with Fernet at rest)
    whatsapp_mock_mode: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    whatsapp_phone_number_id: Mapped[str | None] = mapped_column(
        String(64), unique=True, index=True, nullable=True
    )
    whatsapp_access_token_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    whatsapp_verify_token: Mapped[str] = mapped_column(String(128), nullable=False)
    whatsapp_app_secret_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    pharmacist_whatsapp_number: Mapped[str | None] = mapped_column(String(20), nullable=True)
    whatsapp_greeting_keywords: Mapped[str] = mapped_column(
        String(255), default="hi,hello,hey,hii,start,order,menu", nullable=False
    )
    whatsapp_use_templates: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    whatsapp_template_language: Mapped[str] = mapped_column(String(16), default="en", nullable=False)
    whatsapp_template_payment_request: Mapped[str] = mapped_column(
        String(128), default="mymedicals_order_payment_request", nullable=False
    )
    whatsapp_template_payment_confirmed: Mapped[str] = mapped_column(
        String(128), default="mymedicals_payment_confirmed", nullable=False
    )
    whatsapp_template_order_ready_pickup: Mapped[str] = mapped_column(
        String(128), default="mymedicals_order_ready_pickup", nullable=False
    )
    whatsapp_template_order_out_for_delivery: Mapped[str] = mapped_column(
        String(128), default="mymedicals_order_out_for_delivery", nullable=False
    )
    whatsapp_template_order_completed: Mapped[str] = mapped_column(
        String(128), default="mymedicals_order_completed", nullable=False
    )
    whatsapp_template_order_rejected: Mapped[str] = mapped_column(
        String(128), default="mymedicals_order_rejected", nullable=False
    )

    # Per-store Payment Provider credentials (direct settlement into each store's own bank account)
    payment_provider: Mapped[str] = mapped_column(String(20), default="mock", nullable=False)
    razorpay_key_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    razorpay_key_secret_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    razorpay_webhook_secret_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    store_upi_vpa: Mapped[str | None] = mapped_column(String(128), nullable=True)

    # Per-store optional Google Sheets sync
    google_sheets_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    google_sheets_spreadsheet_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    google_sheets_worksheet_name: Mapped[str] = mapped_column(
        String(64), default="Orders", nullable=False
    )

    # Store-scoped authentication hashes (SHA-256 hex digests — raw keys never stored in DB)
    admin_api_key_hash: Mapped[str] = mapped_column(
        String(64), unique=True, index=True, nullable=False
    )
    form_webhook_secret_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    sheets_webhook_secret_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)

    is_active: Mapped[bool] = mapped_column(Boolean, default=True, index=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )


class Order(Base):
    __tablename__ = "orders"
    __table_args__ = (
        UniqueConstraint("store_id", "external_reference", name="uq_orders_store_external_ref"),
        Index("ix_orders_store_status", "store_id", "status"),
        Index("ix_orders_store_created", "store_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    store_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("stores.id"), index=True, nullable=False
    )
    order_id: Mapped[str] = mapped_column(String(32), unique=True, index=True, nullable=False)
    external_reference: Mapped[str | None] = mapped_column(
        String(128), index=True, nullable=True
    )

    # Customer details (Stage 2)
    customer_name: Mapped[str] = mapped_column(String(150), nullable=False)
    mobile_number: Mapped[str] = mapped_column(String(20), index=True, nullable=False)
    fulfillment_type: Mapped[str] = mapped_column(String(20), nullable=False)
    delivery_address: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Secure prescription metadata (Stage 2)
    prescription_storage_backend: Mapped[str] = mapped_column(String(20), nullable=False)
    prescription_path: Mapped[str] = mapped_column(String(512), nullable=False)
    prescription_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    prescription_content_type: Mapped[str] = mapped_column(String(100), nullable=False)
    prescription_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)

    # Workflow state
    status: Mapped[str] = mapped_column(
        String(32), default=OrderStatus.PENDING_VERIFICATION.value, index=True, nullable=False
    )

    # Pharmacist verification fields (Stage 3 — strictly manual pharmacist action)
    verified_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    stock_verified: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    medicines_details: Mapped[str | None] = mapped_column(Text, nullable=True)
    pharmacist_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    rejection_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    final_bill_amount: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)
    currency: Mapped[str] = mapped_column(String(8), default="INR", nullable=False)

    # Payment details (Stage 4)
    payment_provider: Mapped[str | None] = mapped_column(String(32), nullable=True)
    payment_request_id: Mapped[str | None] = mapped_column(
        String(128), index=True, nullable=True
    )
    payment_link_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    payment_status: Mapped[str] = mapped_column(
        String(20), default=PaymentStatus.UNPAID.value, nullable=False
    )
    payment_reference: Mapped[str | None] = mapped_column(String(128), nullable=True)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Optional Google Sheets row pointer
    sheet_row_number: Mapped[int | None] = mapped_column(Integer, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )


class OrderAuditLog(Base):
    __tablename__ = "order_audit_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    store_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("stores.id"), index=True, nullable=False
    )
    order_id: Mapped[str] = mapped_column(String(32), index=True, nullable=False)
    actor_type: Mapped[str] = mapped_column(String(32), nullable=False)
    actor_name: Mapped[str] = mapped_column(String(120), nullable=False)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    previous_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    new_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    details_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )


class NotificationLog(Base):
    """Tracks every outbound WhatsApp notification per store for deduplication and retries."""

    __tablename__ = "notification_logs"
    __table_args__ = (
        Index("ix_notification_logs_store_status", "store_id", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    store_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("stores.id"), index=True, nullable=False
    )
    idempotency_key: Mapped[str] = mapped_column(
        String(180), unique=True, index=True, nullable=False
    )
    order_id: Mapped[str | None] = mapped_column(String(32), index=True, nullable=True)
    recipient_phone: Mapped[str] = mapped_column(String(20), nullable=False)
    channel: Mapped[str] = mapped_column(String(20), default="whatsapp", nullable=False)
    notification_type: Mapped[str] = mapped_column(String(64), nullable=False)
    template_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), default=NotificationStatus.PENDING.value, index=True, nullable=False
    )
    provider_message_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )


class ProcessedWebhook(Base):
    """Ensures incoming WhatsApp & payment webhooks are processed at most once per store."""

    __tablename__ = "processed_webhooks"
    __table_args__ = (
        UniqueConstraint(
            "store_id", "provider", "event_id", name="uq_processed_webhooks_store_provider_event"
        ),
        Index("ix_processed_webhooks_store_provider_event", "store_id", "provider", "event_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    store_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("stores.id"), index=True, nullable=False
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    event_id: Mapped[str] = mapped_column(String(160), nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    processed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )


class DemoLead(Base):
    """Inbound prospective shopkeeper leads captured via /get-demo or social/ad buttons."""

    __tablename__ = "demo_leads"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    lead_id: Mapped[str] = mapped_column(String(32), unique=True, index=True, nullable=False)
    owner_name: Mapped[str] = mapped_column(String(150), nullable=False)
    shop_name: Mapped[str] = mapped_column(String(180), nullable=False)
    city: Mapped[str] = mapped_column(String(100), nullable=False)
    business_category: Mapped[str] = mapped_column(String(64), nullable=False)
    whatsapp_number: Mapped[str] = mapped_column(String(20), index=True, nullable=False)
    source: Mapped[str] = mapped_column(String(64), default="direct", nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(24), default="NEW", index=True, nullable=False)
    sheet_synced: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True, nullable=False
    )
