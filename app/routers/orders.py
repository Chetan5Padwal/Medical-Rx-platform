"""Stage 2: Multi-tenant order intake endpoints (per-slug & wildcard X-Store-Slug header)."""

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, UploadFile, status
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.database import get_db
from app.models import FulfillmentType, Store
from app.schemas import (
    OrderIntakeWebhookRequest,
    OrderSubmitResponse,
    StorePublicInfoResponse,
)
from app.security import resolve_active_store_by_slug, verify_store_form_webhook_secret
from app.services.workflow import WorkflowService

router = APIRouter(prefix="/api/v1", tags=["Stage 2: Existing EC2 Form Integration (Multi-Tenant)"])


@router.get("/{store_slug}/public-info", response_model=StorePublicInfoResponse)
def get_store_public_info(
    store_slug: str,
    db: Session = Depends(get_db),
) -> StorePublicInfoResponse:
    """Return ONLY safe public store name & timings for branding <store_slug>.mymedicals.in."""
    store = resolve_active_store_by_slug(db, store_slug)
    return StorePublicInfoResponse.model_validate(store)


@router.get("/public-info", response_model=StorePublicInfoResponse)
def get_store_public_info_from_header(
    x_store_slug: str | None = Header(default=None, alias="X-Store-Slug"),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> StorePublicInfoResponse:
    """Resolve safe public store info via Nginx wildcard X-Store-Slug header or default."""
    slug = (x_store_slug or settings.default_store_slug).strip().lower()
    store = resolve_active_store_by_slug(db, slug)
    return StorePublicInfoResponse.model_validate(store)


async def _handle_form_submit(
    *,
    store: Store,
    db: Session,
    settings: Settings,
    full_name: str,
    mobile_number: str,
    fulfillment_type: FulfillmentType,
    delivery_address: str | None,
    external_reference: str | None,
    prescription: UploadFile,
) -> OrderSubmitResponse:
    workflow = WorkflowService(settings, store)
    try:
        order = await workflow.create_order_from_form(
            db,
            full_name=full_name,
            mobile_number=mobile_number,
            fulfillment_type=fulfillment_type,
            delivery_address=delivery_address,
            prescription=prescription,
            external_reference=external_reference,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc

    return OrderSubmitResponse(
        store_slug=store.slug,
        order_id=order.order_id,
        status=order.status,
        message=(
            "Prescription received. Our pharmacist will verify your prescription and "
            "send your final bill and payment link on WhatsApp."
        ),
        created_at=order.created_at,
    )


@router.post(
    "/{store_slug}/orders/submit",
    response_model=OrderSubmitResponse,
    status_code=status.HTTP_201_CREATED,
)
async def submit_order_for_store(
    store_slug: str,
    full_name: str = Form(..., min_length=2, max_length=150),
    mobile_number: str = Form(..., min_length=10, max_length=20),
    fulfillment_type: FulfillmentType = Form(...),
    delivery_address: str | None = Form(default=None, max_length=1000),
    external_reference: str | None = Form(default=None, max_length=128),
    prescription: UploadFile = File(...),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> OrderSubmitResponse:
    """Direct multipart upload endpoint scoped to a specific client store slug."""
    store = resolve_active_store_by_slug(db, store_slug)
    return await _handle_form_submit(
        store=store,
        db=db,
        settings=settings,
        full_name=full_name,
        mobile_number=mobile_number,
        fulfillment_type=fulfillment_type,
        delivery_address=delivery_address,
        external_reference=external_reference,
        prescription=prescription,
    )


@router.post(
    "/orders/submit",
    response_model=OrderSubmitResponse,
    status_code=status.HTTP_201_CREATED,
)
async def submit_order_default_or_header(
    full_name: str = Form(..., min_length=2, max_length=150),
    mobile_number: str = Form(..., min_length=10, max_length=20),
    fulfillment_type: FulfillmentType = Form(...),
    delivery_address: str | None = Form(default=None, max_length=1000),
    external_reference: str | None = Form(default=None, max_length=128),
    prescription: UploadFile = File(...),
    x_store_slug: str | None = Header(default=None, alias="X-Store-Slug"),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> OrderSubmitResponse:
    """Resolves store via Nginx wildcard X-Store-Slug header or default_store_slug."""
    slug = (x_store_slug or settings.default_store_slug).strip().lower()
    store = resolve_active_store_by_slug(db, slug)
    return await _handle_form_submit(
        store=store,
        db=db,
        settings=settings,
        full_name=full_name,
        mobile_number=mobile_number,
        fulfillment_type=fulfillment_type,
        delivery_address=delivery_address,
        external_reference=external_reference,
        prescription=prescription,
    )


@router.post(
    "/{store_slug}/orders/intake-webhook",
    response_model=OrderSubmitResponse,
    status_code=status.HTTP_201_CREATED,
)
async def intake_order_for_store(
    store_slug: str,
    payload: OrderIntakeWebhookRequest,
    x_form_secret: str | None = Header(default=None, alias="X-Form-Webhook-Secret"),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> OrderSubmitResponse:
    """JSON webhook for a specific store's existing EC2 backend."""
    store = resolve_active_store_by_slug(db, store_slug)
    verify_store_form_webhook_secret(settings, store, x_form_secret)
    workflow = WorkflowService(settings, store)
    order = await workflow.create_order_from_intake_webhook(db, payload)
    return OrderSubmitResponse(
        store_slug=store.slug,
        order_id=order.order_id,
        status=order.status,
        message="Order registered for pharmacist verification.",
        created_at=order.created_at,
    )


@router.post(
    "/orders/intake-webhook",
    response_model=OrderSubmitResponse,
    status_code=status.HTTP_201_CREATED,
)
async def intake_order_default_or_header(
    payload: OrderIntakeWebhookRequest,
    x_form_secret: str | None = Header(default=None, alias="X-Form-Webhook-Secret"),
    x_store_slug: str | None = Header(default=None, alias="X-Store-Slug"),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> OrderSubmitResponse:
    """JSON webhook resolving store via X-Store-Slug header or default_store_slug."""
    slug = (x_store_slug or settings.default_store_slug).strip().lower()
    store = resolve_active_store_by_slug(db, slug)
    verify_store_form_webhook_secret(settings, store, x_form_secret)
    workflow = WorkflowService(settings, store)
    order = await workflow.create_order_from_intake_webhook(db, payload)
    return OrderSubmitResponse(
        store_slug=store.slug,
        order_id=order.order_id,
        status=order.status,
        message="Order registered for pharmacist verification.",
        created_at=order.created_at,
    )
