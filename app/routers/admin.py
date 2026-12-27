"""Stage 3: Store-scoped pharmacist verification endpoints (zero cross-tenant leakage)."""

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.database import get_db
from app.models import NotificationLog, Order, OrderAuditLog, OrderStatus, Store
from app.schemas import (
    ConfirmOrderResponse,
    FulfillmentStatusUpdateRequest,
    NotificationLogResponse,
    OrderAuditLogResponse,
    OrderDetailResponse,
    OrderResponse,
    PharmacistConfirmRequest,
    PharmacistRejectRequest,
    RetryNotificationsResponse,
    StoreSummaryResponse,
)
from app.security import get_current_admin_store
from app.services.workflow import WorkflowService

router = APIRouter(
    prefix="/api/v1/admin",
    tags=["Stage 3: Pharmacist Verification (Strictly Store-Scoped)"],
)


def _to_order_response(order: Order) -> OrderResponse:
    resp = OrderResponse.model_validate(order)
    resp.prescription_download_url = f"/api/v1/admin/orders/{order.order_id}/prescription"
    return resp


@router.get("/me", response_model=StoreSummaryResponse)
def get_authenticated_store_profile(
    store: Store = Depends(get_current_admin_store),
) -> StoreSummaryResponse:
    """Return the authenticated store's own profile metadata."""
    return StoreSummaryResponse.model_validate(store)


@router.get("/orders", response_model=list[OrderResponse])
def list_orders(
    status_filter: OrderStatus | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    store: Store = Depends(get_current_admin_store),
    db: Session = Depends(get_db),
) -> list[OrderResponse]:
    """List ONLY orders belonging to the authenticated store."""
    query = (
        db.query(Order)
        .filter(Order.store_id == store.id)
        .order_by(Order.created_at.desc())
    )
    if status_filter is not None:
        query = query.filter(Order.status == status_filter.value)
    orders = query.offset(offset).limit(limit).all()
    return [_to_order_response(o) for o in orders]


@router.get("/orders/{order_id}", response_model=OrderDetailResponse)
def get_order_detail(
    order_id: str,
    store: Store = Depends(get_current_admin_store),
    db: Session = Depends(get_db),
) -> OrderDetailResponse:
    """View order details, audit logs, and notifications strictly for the authenticated store."""
    order = (
        db.query(Order)
        .filter(Order.store_id == store.id, Order.order_id == order_id)
        .first()
    )
    if order is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found.")

    audits = (
        db.query(OrderAuditLog)
        .filter(OrderAuditLog.store_id == store.id, OrderAuditLog.order_id == order_id)
        .order_by(OrderAuditLog.created_at.asc())
        .all()
    )
    notifs = (
        db.query(NotificationLog)
        .filter(NotificationLog.store_id == store.id, NotificationLog.order_id == order_id)
        .order_by(NotificationLog.created_at.asc())
        .all()
    )
    return OrderDetailResponse(
        order=_to_order_response(order),
        audit_logs=[OrderAuditLogResponse.model_validate(a) for a in audits],
        notifications=[NotificationLogResponse.model_validate(n) for n in notifs],
    )


@router.get("/orders/{order_id}/prescription")
def download_prescription(
    order_id: str,
    store: Store = Depends(get_current_admin_store),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> Response:
    """Securely stream a prescription ONLY if the order belongs to the authenticated store."""
    order = (
        db.query(Order)
        .filter(Order.store_id == store.id, Order.order_id == order_id)
        .first()
    )
    if order is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found.")

    workflow = WorkflowService(settings, store)
    content = workflow.storage.read_prescription(
        store.slug, order.prescription_storage_backend, order.prescription_path
    )
    return Response(
        content=content,
        media_type=order.prescription_content_type,
        headers={
            "Content-Disposition": f'inline; filename="{order.prescription_filename}"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post("/orders/{order_id}/confirm", response_model=ConfirmOrderResponse)
async def confirm_order(
    order_id: str,
    payload: PharmacistConfirmRequest,
    store: Store = Depends(get_current_admin_store),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> ConfirmOrderResponse:
    """Authorized pharmacist confirms prescription & stock, sets final bill, and sends payment link."""
    workflow = WorkflowService(settings, store)
    order, notif_status = await workflow.pharmacist_confirm_order(db, order_id, payload)
    return ConfirmOrderResponse(
        order=_to_order_response(order),
        payment_link_url=order.payment_link_url or "",
        notification_status=notif_status,
        message="Order confirmed by pharmacist. Payment request sent to customer on WhatsApp.",
    )


@router.post("/orders/{order_id}/reject", response_model=OrderResponse)
async def reject_order(
    order_id: str,
    payload: PharmacistRejectRequest,
    store: Store = Depends(get_current_admin_store),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> OrderResponse:
    workflow = WorkflowService(settings, store)
    order = await workflow.pharmacist_reject_order(db, order_id, payload)
    return _to_order_response(order)


@router.post("/orders/{order_id}/status", response_model=OrderResponse)
async def update_order_fulfillment_status(
    order_id: str,
    payload: FulfillmentStatusUpdateRequest,
    store: Store = Depends(get_current_admin_store),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> OrderResponse:
    workflow = WorkflowService(settings, store)
    order = await workflow.update_fulfillment_status(db, order_id, payload)
    return _to_order_response(order)


@router.post("/notifications/retry", response_model=RetryNotificationsResponse)
async def retry_failed_notifications(
    limit: int = Query(default=50, ge=1, le=200),
    store: Store = Depends(get_current_admin_store),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> RetryNotificationsResponse:
    """Retry ONLY THIS store's failed WhatsApp notifications."""
    workflow = WorkflowService(settings, store)
    stats = await workflow.whatsapp.retry_failed_notifications(db, limit=limit)
    return RetryNotificationsResponse(**stats)
