"""Bootstrap helper to seed an initial default store from .env on first startup."""

import logging

from sqlalchemy.orm import Session

from app.config import Settings
from app.models import Store
from app.security import encrypt_secret, hash_api_key

logger = logging.getLogger(__name__)


def ensure_default_store(db: Session, settings: Settings) -> Store | None:
    """Create the initial default tenant from .env if stores table is empty."""
    if not settings.auto_bootstrap_default_store:
        return None

    existing = db.query(Store).filter(Store.slug == settings.default_store_slug.lower()).first()
    if existing is not None:
        return existing

    if db.query(Store).count() > 0:
        return None

    store = Store(
        slug=settings.default_store_slug.lower(),
        store_name=settings.store_name,
        open_time=settings.store_open_time,
        close_time=settings.store_close_time,
        open_days=settings.store_open_days,
        store_address=settings.store_address,
        store_phone=settings.store_phone,
        order_form_url=settings.existing_order_form_url,
        whatsapp_mock_mode=settings.whatsapp_mock_mode,
        whatsapp_phone_number_id=settings.whatsapp_phone_number_id or None,
        whatsapp_access_token_enc=encrypt_secret(settings, settings.whatsapp_access_token),
        whatsapp_verify_token=settings.whatsapp_verify_token,
        whatsapp_app_secret_enc=encrypt_secret(settings, settings.whatsapp_app_secret),
        pharmacist_whatsapp_number=settings.pharmacist_whatsapp_number or None,
        whatsapp_greeting_keywords=settings.whatsapp_greeting_keywords,
        whatsapp_use_templates=settings.whatsapp_use_templates,
        whatsapp_template_language=settings.whatsapp_template_language,
        whatsapp_template_payment_request=settings.whatsapp_template_payment_request,
        whatsapp_template_payment_confirmed=settings.whatsapp_template_payment_confirmed,
        whatsapp_template_order_ready_pickup=settings.whatsapp_template_order_ready_pickup,
        whatsapp_template_order_out_for_delivery=settings.whatsapp_template_order_out_for_delivery,
        whatsapp_template_order_completed=settings.whatsapp_template_order_completed,
        whatsapp_template_order_rejected=settings.whatsapp_template_order_rejected,
        payment_provider=settings.payment_provider,
        razorpay_key_id=settings.razorpay_key_id or None,
        razorpay_key_secret_enc=encrypt_secret(settings, settings.razorpay_key_secret),
        razorpay_webhook_secret_enc=encrypt_secret(settings, settings.razorpay_webhook_secret),
        store_upi_vpa=settings.store_upi_vpa or None,
        google_sheets_enabled=settings.google_sheets_enabled,
        google_sheets_spreadsheet_id=settings.google_sheets_spreadsheet_id or None,
        google_sheets_worksheet_name=settings.google_sheets_worksheet_name,
        admin_api_key_hash=hash_api_key(settings.admin_api_key),
        form_webhook_secret_hash=(
            hash_api_key(settings.form_webhook_secret) if settings.form_webhook_secret else None
        ),
        sheets_webhook_secret_hash=(
            hash_api_key(settings.sheets_webhook_secret)
            if settings.sheets_webhook_secret
            else None
        ),
        is_active=True,
    )
    db.add(store)
    db.commit()
    db.refresh(store)
    logger.info(
        "Bootstrapped default store tenant from environment",
        extra={"extra_data": {"store_id": store.id, "slug": store.slug}},
    )
    return store
