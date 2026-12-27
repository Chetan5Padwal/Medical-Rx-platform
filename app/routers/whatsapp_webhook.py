"""Stage 1: Multi-tenant WhatsApp Business Cloud API webhooks (per-slug & unified routing)."""

import json

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.database import get_db
from app.models import Store
from app.security import (
    build_store_context,
    resolve_active_store_by_slug,
    verify_store_whatsapp_signature,
)
from app.services.workflow import WorkflowService

router = APIRouter(prefix="/webhooks/whatsapp", tags=["Stage 1: WhatsApp Inquiry (Multi-Tenant)"])


def _extract_phone_number_id(payload: dict) -> str | None:
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            phone_id = ((change.get("value") or {}).get("metadata") or {}).get("phone_number_id")
            if phone_id:
                return str(phone_id)
    return None


@router.get("/{store_slug}")
def verify_store_webhook(
    store_slug: str,
    hub_mode: str | None = Query(default=None, alias="hub.mode"),
    hub_verify_token: str | None = Query(default=None, alias="hub.verify_token"),
    hub_challenge: str | None = Query(default=None, alias="hub.challenge"),
    db: Session = Depends(get_db),
) -> Response:
    """Meta WhatsApp Cloud API verification handshake for a specific store slug."""
    store = resolve_active_store_by_slug(db, store_slug)
    if hub_mode == "subscribe" and hub_verify_token == store.whatsapp_verify_token and hub_challenge:
        return Response(content=hub_challenge, media_type="text/plain", status_code=200)
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Webhook verification failed.")


@router.post("/{store_slug}")
async def receive_store_whatsapp_event(
    store_slug: str,
    request: Request,
    x_hub_signature_256: str | None = Header(default=None, alias="X-Hub-Signature-256"),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict[str, int | str]:
    """Receive incoming WhatsApp messages scoped strictly to a specific store."""
    store = resolve_active_store_by_slug(db, store_slug)
    raw_body = await request.body()
    ctx = build_store_context(settings, store)
    verify_store_whatsapp_signature(settings, ctx, raw_body, x_hub_signature_256)

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid JSON payload."
        ) from exc

    workflow = WorkflowService(settings, store)
    result = await workflow.handle_whatsapp_webhook(db, payload)
    return {"status": "ok", "store_slug": store.slug, **result}


@router.get("")
def verify_unified_webhook(
    hub_mode: str | None = Query(default=None, alias="hub.mode"),
    hub_verify_token: str | None = Query(default=None, alias="hub.verify_token"),
    hub_challenge: str | None = Query(default=None, alias="hub.challenge"),
    db: Session = Depends(get_db),
) -> Response:
    """Unified Meta verification handshake (matches any active store's verify token)."""
    if hub_mode == "subscribe" and hub_verify_token and hub_challenge:
        matched = (
            db.query(Store)
            .filter(Store.whatsapp_verify_token == hub_verify_token, Store.is_active.is_(True))
            .first()
        )
        if matched is not None:
            return Response(content=hub_challenge, media_type="text/plain", status_code=200)
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Webhook verification failed.")


@router.post("")
async def receive_unified_whatsapp_event(
    request: Request,
    x_hub_signature_256: str | None = Header(default=None, alias="X-Hub-Signature-256"),
    x_store_slug: str | None = Header(default=None, alias="X-Store-Slug"),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict[str, int | str]:
    """Unified Meta webhook: routes automatically by metadata.phone_number_id, X-Store-Slug, or default."""
    raw_body = await request.body()
    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid JSON payload."
        ) from exc

    store: Store | None = None
    phone_number_id = _extract_phone_number_id(payload)
    if phone_number_id:
        store = (
            db.query(Store)
            .filter(
                Store.whatsapp_phone_number_id == phone_number_id,
                Store.is_active.is_(True),
            )
            .first()
        )
    if store is None:
        slug = (x_store_slug or settings.default_store_slug).strip().lower()
        store = resolve_active_store_by_slug(db, slug)

    ctx = build_store_context(settings, store)
    verify_store_whatsapp_signature(settings, ctx, raw_body, x_hub_signature_256)

    workflow = WorkflowService(settings, store)
    result = await workflow.handle_whatsapp_webhook(db, payload)
    return {"status": "ok", "store_slug": store.slug, **result}
