"""Platform Superadmin endpoints for onboarding and managing 20+ medical store tenants."""

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.database import get_db
from app.models import DemoLead, Store
from app.schemas import (
    DemoLeadSummaryResponse,
    RotateAdminKeyResponse,
    StoreCreateRequest,
    StoreProvisionedResponse,
    StoreSummaryResponse,
    StoreUpdateRequest,
)
from app.security import (
    encrypt_secret,
    generate_api_key,
    hash_api_key,
    require_superadmin_api_key,
)

router = APIRouter(
    prefix="/api/v1/superadmin",
    tags=["Platform Superadmin (Multi-Tenant Store Onboarding)"],
    dependencies=[Depends(require_superadmin_api_key)],
)


@router.post("/stores", response_model=StoreProvisionedResponse, status_code=status.HTTP_201_CREATED)
def onboard_store(
    payload: StoreCreateRequest,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> StoreProvisionedResponse:
    """Onboard a new medical store tenant with encrypted secrets and isolated API keys."""
    if db.query(Store).filter(Store.slug == payload.slug).first() is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Store with slug '{payload.slug}' already exists.",
        )

    if payload.whatsapp_phone_number_id:
        dup_phone = (
            db.query(Store)
            .filter(Store.whatsapp_phone_number_id == payload.whatsapp_phone_number_id)
            .first()
        )
        if dup_phone is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="whatsapp_phone_number_id is already assigned to another store.",
            )

    raw_admin_key = generate_api_key("mm_adm_")
    raw_form_secret = generate_api_key("mm_frm_")
    raw_sheets_secret = generate_api_key("mm_sht_")
    verify_token = payload.whatsapp_verify_token or generate_api_key("mm_wa_")

    store = Store(
        slug=payload.slug,
        store_name=payload.store_name.strip(),
        open_time=payload.open_time,
        close_time=payload.close_time,
        open_days=payload.open_days,
        store_address=payload.store_address,
        store_phone=payload.store_phone,
        order_form_url=payload.order_form_url.strip(),
        whatsapp_mock_mode=payload.whatsapp_mock_mode,
        whatsapp_phone_number_id=payload.whatsapp_phone_number_id,
        whatsapp_access_token_enc=encrypt_secret(settings, payload.whatsapp_access_token),
        whatsapp_verify_token=verify_token,
        whatsapp_app_secret_enc=encrypt_secret(settings, payload.whatsapp_app_secret),
        pharmacist_whatsapp_number=payload.pharmacist_whatsapp_number,
        whatsapp_greeting_keywords=payload.whatsapp_greeting_keywords,
        whatsapp_use_templates=payload.whatsapp_use_templates,
        whatsapp_template_language=payload.whatsapp_template_language,
        payment_provider=payload.payment_provider,
        razorpay_key_id=payload.razorpay_key_id,
        razorpay_key_secret_enc=encrypt_secret(settings, payload.razorpay_key_secret),
        razorpay_webhook_secret_enc=encrypt_secret(settings, payload.razorpay_webhook_secret),
        store_upi_vpa=payload.store_upi_vpa,
        google_sheets_enabled=payload.google_sheets_enabled,
        google_sheets_spreadsheet_id=payload.google_sheets_spreadsheet_id,
        google_sheets_worksheet_name=payload.google_sheets_worksheet_name,
        admin_api_key_hash=hash_api_key(raw_admin_key),
        form_webhook_secret_hash=hash_api_key(raw_form_secret),
        sheets_webhook_secret_hash=hash_api_key(raw_sheets_secret),
        is_active=True,
    )
    db.add(store)
    db.commit()
    db.refresh(store)

    base = settings.base_url.rstrip("/")
    return StoreProvisionedResponse(
        store=StoreSummaryResponse.model_validate(store),
        admin_api_key=raw_admin_key,
        form_webhook_secret=raw_form_secret,
        sheets_webhook_secret=raw_sheets_secret,
        whatsapp_verify_token=verify_token,
        endpoints={
            "order_form": f"{base}/order/{store.slug}",
            "order_submit": f"{base}/api/v1/{store.slug}/orders/submit",
            "intake_webhook": f"{base}/api/v1/{store.slug}/orders/intake-webhook",
            "whatsapp_webhook": f"{base}/webhooks/whatsapp/{store.slug}",
            "razorpay_webhook": f"{base}/webhooks/payments/razorpay/{store.slug}",
            "sheets_webhook": f"{base}/webhooks/sheets/{store.slug}/pharmacist-action",
            "admin_orders": f"{base}/api/v1/admin/orders",
        },
    )


@router.get("/stores", response_model=list[StoreSummaryResponse])
def list_stores(db: Session = Depends(get_db)) -> list[StoreSummaryResponse]:
    stores = db.query(Store).order_by(Store.created_at.asc()).all()
    return [StoreSummaryResponse.model_validate(s) for s in stores]


@router.get("/stores/{store_slug}", response_model=StoreSummaryResponse)
def get_store(store_slug: str, db: Session = Depends(get_db)) -> StoreSummaryResponse:
    store = db.query(Store).filter(Store.slug == store_slug.strip().lower()).first()
    if store is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Store not found.")
    return StoreSummaryResponse.model_validate(store)


@router.patch("/stores/{store_slug}", response_model=StoreSummaryResponse)
def update_store(
    store_slug: str,
    payload: StoreUpdateRequest,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> StoreSummaryResponse:
    store = db.query(Store).filter(Store.slug == store_slug.strip().lower()).first()
    if store is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Store not found.")

    data = payload.model_dump(exclude_unset=True)
    secret_fields = {
        "whatsapp_access_token": "whatsapp_access_token_enc",
        "whatsapp_app_secret": "whatsapp_app_secret_enc",
        "razorpay_key_secret": "razorpay_key_secret_enc",
        "razorpay_webhook_secret": "razorpay_webhook_secret_enc",
    }
    for raw_field, enc_col in secret_fields.items():
        if raw_field in data:
            setattr(store, enc_col, encrypt_secret(settings, data.pop(raw_field)))

    for field_name, field_value in data.items():
        setattr(store, field_name, field_value)

    db.commit()
    db.refresh(store)
    return StoreSummaryResponse.model_validate(store)


@router.post("/stores/{store_slug}/rotate-admin-key", response_model=RotateAdminKeyResponse)
def rotate_store_admin_key(
    store_slug: str, db: Session = Depends(get_db)
) -> RotateAdminKeyResponse:
    """Immediately invalidate the old X-Admin-API-Key and issue a fresh key for this store."""
    store = db.query(Store).filter(Store.slug == store_slug.strip().lower()).first()
    if store is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Store not found.")

    new_key = generate_api_key("mm_adm_")
    store.admin_api_key_hash = hash_api_key(new_key)
    db.commit()
    return RotateAdminKeyResponse(
        slug=store.slug,
        admin_api_key=new_key,
        message="Admin API key rotated. Previous key is now revoked.",
    )


@router.get("/leads", response_model=list[DemoLeadSummaryResponse])
def list_demo_leads(
    limit: int = 100,
    db: Session = Depends(get_db),
) -> list[DemoLeadSummaryResponse]:
    """List recent inbound prospective client leads submitted via /get-demo."""
    rows = (
        db.query(DemoLead)
        .order_by(DemoLead.created_at.desc())
        .limit(max(1, min(limit, 500)))
        .all()
    )
    return [DemoLeadSummaryResponse.model_validate(r) for r in rows]
