
"""Pydantic v2 request and response schemas (multi-tenant SaaS)."""

import re
from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models import FulfillmentType, OrderStatus

SLUG_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{1,46}[a-z0-9]$")


def normalize_mobile_number(raw: str) -> str:
    """Normalize mobile number to WhatsApp E.164 digits without leading '+' (defaults India 91)."""
    digits = re.sub(r"\D", "", raw or "")
    if len(digits) == 10 and digits[0] in "6789":
        return f"91{digits}"
    if len(digits) == 11 and digits.startswith("0") and digits[1] in "6789":
        return f"91{digits[1:]}"
    if 10 <= len(digits) <= 15:
        return digits
    raise ValueError("Invalid mobile number; provide a 10-digit Indian mobile or E.164 number.")


# ----------------------------------------------------------------------
# Superadmin: Multi-Tenant Store Onboarding & Management Schemas
# ----------------------------------------------------------------------
class StoreCreateRequest(BaseModel):
    slug: str = Field(..., min_length=3, max_length=48, description="URL/subdomain slug e.g. 'citycare'")
    store_name: str = Field(..., min_length=2, max_length=150)
    open_time: str = Field(default="09:00 AM", max_length=32)
    close_time: str = Field(default="09:30 PM", max_length=32)
    open_days: str = Field(default="Monday to Sunday", max_length=64)
    store_address: str = Field(default="", max_length=1000)
    store_phone: str = Field(default="", max_length=32)
    order_form_url: str = Field(..., min_length=8, max_length=512)

    # WhatsApp config
    whatsapp_mock_mode: bool = True
    whatsapp_phone_number_id: str | None = Field(default=None, max_length=64)
    whatsapp_access_token: str | None = Field(default=None, max_length=2048)
    whatsapp_verify_token: str | None = Field(default=None, max_length=128)
    whatsapp_app_secret: str | None = Field(default=None, max_length=256)
    pharmacist_whatsapp_number: str | None = Field(default=None, max_length=20)
    whatsapp_greeting_keywords: str = Field(
        default="hi,hello,hey,hii,start,order,menu", max_length=255
    )
    whatsapp_use_templates: bool = True
    whatsapp_template_language: str = Field(default="en", max_length=16)

    # Payment config
    payment_provider: Literal["razorpay", "upi_link", "mock"] = "mock"
    razorpay_key_id: str | None = Field(default=None, max_length=64)
    razorpay_key_secret: str | None = Field(default=None, max_length=256)
    razorpay_webhook_secret: str | None = Field(default=None, max_length=256)
    store_upi_vpa: str | None = Field(default=None, max_length=128)

    # Optional Google Sheets
    google_sheets_enabled: bool = False
    google_sheets_spreadsheet_id: str | None = Field(default=None, max_length=128)
    google_sheets_worksheet_name: str = Field(default="Orders", max_length=64)

    @field_validator("slug")
    @classmethod
    def _validate_slug(cls, value: str) -> str:
        cleaned = value.strip().lower()
        if cleaned in {"api", "www", "admin", "superadmin", "webhooks", "health", "ready"}:
            raise ValueError(f"Store slug '{cleaned}' is reserved.")
        if not SLUG_PATTERN.match(cleaned):
            raise ValueError("Slug must be 3-48 lowercase alphanumeric characters or hyphens.")
        return cleaned

    @field_validator("pharmacist_whatsapp_number")
    @classmethod
    def _validate_pharmacist_phone(cls, value: str | None) -> str | None:
        if not value or not value.strip():
            return None
        return normalize_mobile_number(value)


class StoreUpdateRequest(BaseModel):
    store_name: str | None = Field(default=None, min_length=2, max_length=150)
    open_time: str | None = Field(default=None, max_length=32)
    close_time: str | None = Field(default=None, max_length=32)
    open_days: str | None = Field(default=None, max_length=64)
    store_address: str | None = Field(default=None, max_length=1000)
    store_phone: str | None = Field(default=None, max_length=32)
    order_form_url: str | None = Field(default=None, min_length=8, max_length=512)
    whatsapp_mock_mode: bool | None = None
    whatsapp_phone_number_id: str | None = Field(default=None, max_length=64)
    whatsapp_access_token: str | None = Field(default=None, max_length=2048)
    whatsapp_app_secret: str | None = Field(default=None, max_length=256)
    pharmacist_whatsapp_number: str | None = Field(default=None, max_length=20)
    whatsapp_use_templates: bool | None = None
    payment_provider: Literal["razorpay", "upi_link", "mock"] | None = None
    razorpay_key_id: str | None = Field(default=None, max_length=64)
    razorpay_key_secret: str | None = Field(default=None, max_length=256)
    razorpay_webhook_secret: str | None = Field(default=None, max_length=256)
    store_upi_vpa: str | None = Field(default=None, max_length=128)
    google_sheets_enabled: bool | None = None
    google_sheets_spreadsheet_id: str | None = Field(default=None, max_length=128)
    is_active: bool | None = None

    @field_validator("pharmacist_whatsapp_number")
    @classmethod
    def _validate_pharmacist_phone(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        return normalize_mobile_number(value)


class StorePublicInfoResponse(BaseModel):
    """Safe public display metadata for branding the existing order form via <slug>.mymedicals.in."""

    model_config = ConfigDict(from_attributes=True)

    slug: str
    store_name: str
    open_time: str
    close_time: str
    open_days: str
    store_address: str
    store_phone: str


class StoreSummaryResponse(BaseModel):
    """Public/Superadmin view of a store (NEVER includes decrypted tokens or secrets)."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    slug: str
    store_name: str
    open_time: str
    close_time: str
    open_days: str
    store_address: str
    store_phone: str
    order_form_url: str
    whatsapp_mock_mode: bool
    whatsapp_phone_number_id: str | None = None
    pharmacist_whatsapp_number: str | None = None
    whatsapp_use_templates: bool
    payment_provider: str
    razorpay_key_id: str | None = None
    store_upi_vpa: str | None = None
    google_sheets_enabled: bool
    google_sheets_spreadsheet_id: str | None = None
    is_active: bool
    created_at: datetime
    updated_at: datetime


class StoreProvisionedResponse(BaseModel):
    """Returned ONCE on store creation with generated plaintext keys & ready-to-paste URLs."""

    store: StoreSummaryResponse
    admin_api_key: str
    form_webhook_secret: str
    sheets_webhook_secret: str
    whatsapp_verify_token: str
    endpoints: dict[str, str]


class RotateAdminKeyResponse(BaseModel):
    slug: str
    admin_api_key: str
    message: str


# ----------------------------------------------------------------------
# Order & Pharmacist Workflow Schemas
# ----------------------------------------------------------------------
class OrderIntakeWebhookRequest(BaseModel):
    """JSON intake payload when an existing EC2 form backend forwards already-saved submissions."""

    full_name: str = Field(..., min_length=2, max_length=150)
    mobile_number: str = Field(..., min_length=10, max_length=20)
    fulfillment_type: FulfillmentType
    delivery_address: str | None = Field(default=None, max_length=1000)
    prescription_path: str = Field(..., min_length=1, max_length=512)
    prescription_filename: str = Field(..., min_length=1, max_length=255)
    prescription_content_type: str = Field(default="application/octet-stream", max_length=100)
    external_reference: str | None = Field(default=None, max_length=128)

    @field_validator("mobile_number")
    @classmethod
    def _validate_mobile(cls, value: str) -> str:
        return normalize_mobile_number(value)

    @model_validator(mode="after")
    def _validate_delivery_address(self):
        if self.fulfillment_type == FulfillmentType.DELIVERY and not (
            self.delivery_address and self.delivery_address.strip()
        ):
            raise ValueError("delivery_address is required when fulfillment_type is 'delivery'.")
        return self


class OrderSubmitResponse(BaseModel):
    store_slug: str
    order_id: str
    status: str
    message: str
    created_at: datetime


class PharmacistConfirmRequest(BaseModel):
    """Payload submitted by an authorized pharmacist to approve and bill an order."""

    pharmacist_name: str = Field(..., min_length=2, max_length=120)
    stock_verified: bool = Field(
        ..., description="Must be true to confirm pharmacist verified prescription and stock."
    )
    medicines_details: str = Field(
        ...,
        min_length=2,
        max_length=4000,
        description="Verified medicines list, quantities, and dosage notes.",
    )
    final_bill_amount: Decimal = Field(..., gt=Decimal("0.00"), max_digits=10, decimal_places=2)
    pharmacist_notes: str | None = Field(default=None, max_length=1000)

    @field_validator("stock_verified")
    @classmethod
    def _require_stock_verified(cls, value: bool) -> bool:
        if not value:
            raise ValueError("stock_verified must be true before confirming an order.")
        return value


class PharmacistRejectRequest(BaseModel):
    pharmacist_name: str = Field(..., min_length=2, max_length=120)
    rejection_reason: str = Field(..., min_length=3, max_length=1000)


class FulfillmentStatusUpdateRequest(BaseModel):
    pharmacist_name: str = Field(..., min_length=2, max_length=120)
    status: Literal[
        OrderStatus.READY_FOR_PICKUP,
        OrderStatus.OUT_FOR_DELIVERY,
        OrderStatus.COMPLETED,
    ]
    note: str | None = Field(default=None, max_length=500)


class SheetsPharmacistActionRequest(BaseModel):
    """Webhook payload from Google Sheets Apps Script when pharmacist verifies an order."""

    order_id: str = Field(..., min_length=3, max_length=32)
    action: Literal["confirm", "reject", "ready_for_pickup", "out_for_delivery", "completed"]
    pharmacist_name: str = Field(..., min_length=2, max_length=120)
    stock_verified: bool = False
    medicines_details: str | None = None
    final_bill_amount: Decimal | None = None
    notes: str | None = None
    rejection_reason: str | None = None


class OrderResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    store_id: int
    order_id: str
    external_reference: str | None = None
    customer_name: str
    mobile_number: str
    fulfillment_type: str
    delivery_address: str | None = None
    prescription_filename: str
    prescription_content_type: str
    prescription_download_url: str | None = None
    status: str
    verified_by: str | None = None
    verified_at: datetime | None = None
    stock_verified: bool
    medicines_details: str | None = None
    pharmacist_notes: str | None = None
    rejection_reason: str | None = None
    final_bill_amount: Decimal | None = None
    currency: str
    payment_provider: str | None = None
    payment_request_id: str | None = None
    payment_link_url: str | None = None
    payment_status: str
    payment_reference: str | None = None
    paid_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class OrderAuditLogResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    store_id: int
    order_id: str
    actor_type: str
    actor_name: str
    action: str
    previous_status: str | None = None
    new_status: str | None = None
    details_json: str | None = None
    created_at: datetime


class NotificationLogResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    store_id: int
    idempotency_key: str
    order_id: str | None = None
    recipient_phone: str
    notification_type: str
    template_name: str | None = None
    status: str
    provider_message_id: str | None = None
    attempts: int
    last_error: str | None = None
    sent_at: datetime | None = None
    created_at: datetime


class OrderDetailResponse(BaseModel):
    order: OrderResponse
    audit_logs: list[OrderAuditLogResponse]
    notifications: list[NotificationLogResponse]


class ConfirmOrderResponse(BaseModel):
    order: OrderResponse
    payment_link_url: str
    notification_status: str
    message: str


class RetryNotificationsResponse(BaseModel):
    attempted: int
    succeeded: int
    failed: int


# ----------------------------------------------------------------------
# Agency Demo Lead Capture (/get-demo)
# ----------------------------------------------------------------------
class DemoLeadCreateRequest(BaseModel):
    owner_name: str = Field(..., min_length=2, max_length=150)
    shop_name: str = Field(..., min_length=2, max_length=180)
    city: str = Field(..., min_length=2, max_length=100)
    business_category: str = Field(..., min_length=2, max_length=64)
    whatsapp_number: str = Field(..., min_length=10, max_length=20)
    source: str = Field(default="direct", max_length=64)
    notes: str | None = Field(default=None, max_length=1000)

    @field_validator("whatsapp_number")
    @classmethod
    def _validate_whatsapp(cls, value: str) -> str:
        return normalize_mobile_number(value)


class DemoLeadResponse(BaseModel):
    lead_id: str
    status: str
    message: str
    sample_order_form_url: str
    agency_whatsapp_chat_url: str | None = None
    created_at: datetime


class DemoLeadSummaryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    lead_id: str
    owner_name: str
    shop_name: str
    city: str
    business_category: str
    whatsapp_number: str
    source: str
    notes: str | None = None
    status: str
    sheet_synced: bool
    created_at: datetime
