"""Stage 4 webhooks: Store-scoped Razorpay payment verification & Google Sheets pharmacist triggers."""

import json

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.database import get_db
from app.models import OrderStatus, Store
from app.schemas import (
    FulfillmentStatusUpdateRequest,
    PharmacistConfirmRequest,
    PharmacistRejectRequest,
    SheetsPharmacistActionRequest,
)
from app.security import (
    build_store_context,
    resolve_active_store_by_slug,
    verify_store_razorpay_signature,
    verify_store_sheets_webhook_secret,
)
from app.services.workflow import WorkflowService

router = APIRouter(prefix="/webhooks", tags=["Stage 4: Payment & Sheets Webhooks (Multi-Tenant)"])


async def _process_razorpay(
    *,
    store: Store,
    request: Request,
    x_razorpay_signature: str | None,
    db: Session,
    settings: Settings,
) -> dict:
    raw_body = await request.body()
    ctx = build_store_context(settings, store)
    verify_store_razorpay_signature(settings, ctx, raw_body, x_razorpay_signature)

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid JSON payload."
        ) from exc

    workflow = WorkflowService(settings, store)
    return await workflow.handle_razorpay_webhook(db, payload)


async def _process_sheets_action(
    *,
    store: Store,
    payload: SheetsPharmacistActionRequest,
    x_sheets_secret: str | None,
    db: Session,
    settings: Settings,
) -> dict:
    verify_store_sheets_webhook_secret(settings, store, x_sheets_secret)
    workflow = WorkflowService(settings, store)

    if payload.action == "confirm":
        if payload.final_bill_amount is None or not payload.medicines_details:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="final_bill_amount and medicines_details are required for 'confirm'.",
            )
        req = PharmacistConfirmRequest(
            pharmacist_name=payload.pharmacist_name,
            stock_verified=payload.stock_verified,
            medicines_details=payload.medicines_details,
            final_bill_amount=payload.final_bill_amount,
            pharmacist_notes=payload.notes,
        )
        order, notif_status = await workflow.pharmacist_confirm_order(db, payload.order_id, req)
        return {
            "store_slug": store.slug,
            "status": order.status,
            "order_id": order.order_id,
            "payment_link_url": order.payment_link_url,
            "notification_status": notif_status,
        }

    if payload.action == "reject":
        if not payload.rejection_reason:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="rejection_reason is required for 'reject'.",
            )
        req = PharmacistRejectRequest(
            pharmacist_name=payload.pharmacist_name,
            rejection_reason=payload.rejection_reason,
        )
        order = await workflow.pharmacist_reject_order(db, payload.order_id, req)
        return {"store_slug": store.slug, "status": order.status, "order_id": order.order_id}

    status_map = {
        "ready_for_pickup": OrderStatus.READY_FOR_PICKUP,
        "out_for_delivery": OrderStatus.OUT_FOR_DELIVERY,
        "completed": OrderStatus.COMPLETED,
    }
    req = FulfillmentStatusUpdateRequest(
        pharmacist_name=payload.pharmacist_name,
        status=status_map[payload.action],
        note=payload.notes,
    )
    order = await workflow.update_fulfillment_status(db, payload.order_id, req)
    return {"store_slug": store.slug, "status": order.status, "order_id": order.order_id}


@router.post("/payments/razorpay/{store_slug}")
async def razorpay_payment_webhook_for_store(
    store_slug: str,
    request: Request,
    x_razorpay_signature: str | None = Header(default=None, alias="X-Razorpay-Signature"),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict:
    """Verify Razorpay signature using THIS store's secret and mark ONLY THIS store's order paid."""
    store = resolve_active_store_by_slug(db, store_slug)
    return await _process_razorpay(
        store=store,
        request=request,
        x_razorpay_signature=x_razorpay_signature,
        db=db,
        settings=settings,
    )


@router.post("/payments/razorpay")
async def razorpay_payment_webhook_default(
    request: Request,
    x_razorpay_signature: str | None = Header(default=None, alias="X-Razorpay-Signature"),
    x_store_slug: str | None = Header(default=None, alias="X-Store-Slug"),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict:
    slug = (x_store_slug or settings.default_store_slug).strip().lower()
    store = resolve_active_store_by_slug(db, slug)
    return await _process_razorpay(
        store=store,
        request=request,
        x_razorpay_signature=x_razorpay_signature,
        db=db,
        settings=settings,
    )


@router.post("/sheets/{store_slug}/pharmacist-action")
async def sheets_pharmacist_action_for_store(
    store_slug: str,
    payload: SheetsPharmacistActionRequest,
    x_sheets_secret: str | None = Header(default=None, alias="X-Sheets-Webhook-Secret"),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict:
    """Trigger pharmacist verification from a specific store's Google Sheet."""
    store = resolve_active_store_by_slug(db, store_slug)
    return await _process_sheets_action(
        store=store,
        payload=payload,
        x_sheets_secret=x_sheets_secret,
        db=db,
        settings=settings,
    )


@router.post("/sheets/pharmacist-action")
async def sheets_pharmacist_action_default(
    payload: SheetsPharmacistActionRequest,
    x_sheets_secret: str | None = Header(default=None, alias="X-Sheets-Webhook-Secret"),
    x_store_slug: str | None = Header(default=None, alias="X-Store-Slug"),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict:
    slug = (x_store_slug or settings.default_store_slug).strip().lower()
    store = resolve_active_store_by_slug(db, slug)
    return await _process_sheets_action(
        store=store,
        payload=payload,
        x_sheets_secret=x_sheets_secret,
        db=db,
        settings=settings,
    )
