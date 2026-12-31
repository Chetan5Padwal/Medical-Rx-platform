"""Hosted multi-tenant prescription order form routes (/order and /order/{store_slug})."""

from pathlib import Path

from fastapi import APIRouter, Depends, Header
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.database import get_db
from app.security import resolve_active_store_by_slug

router = APIRouter(tags=["Hosted Order Form (Multi-Tenant)"])

ORDER_FORM_HTML_PATH = Path(__file__).resolve().parent.parent / "static" / "order_form.html"
GET_DEMO_HTML_PATH = Path(__file__).resolve().parent.parent / "static" / "get_demo.html"


def _read_order_form_html() -> str:
    return ORDER_FORM_HTML_PATH.read_text(encoding="utf-8")


@router.get("/get-demo", response_class=HTMLResponse)
def render_get_demo_page() -> HTMLResponse:
    """Serve the public agency lead-capture page linked from Meta Ads, Reels, and bio links."""
    return HTMLResponse(content=GET_DEMO_HTML_PATH.read_text(encoding="utf-8"))


@router.get("/order/{store_slug}", response_class=HTMLResponse)
def render_store_order_form(
    store_slug: str,
    db: Session = Depends(get_db),
) -> HTMLResponse:
    """Serve the mobile-first Rx upload form branded dynamically for a specific client store."""
    resolve_active_store_by_slug(db, store_slug)
    return HTMLResponse(content=_read_order_form_html())


@router.get("/order", response_class=HTMLResponse)
def render_default_or_header_order_form(
    x_store_slug: str | None = Header(default=None, alias="X-Store-Slug"),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    """Serve the order form using wildcard subdomain X-Store-Slug header or default store."""
    slug = (x_store_slug or settings.default_store_slug).strip().lower()
    resolve_active_store_by_slug(db, slug)
    return HTMLResponse(content=_read_order_form_html())
