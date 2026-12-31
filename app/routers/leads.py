"""Public agency demo lead capture endpoint (/api/v1/public/demo-leads) with Sheet & WhatsApp sync."""

from datetime import datetime, timedelta, timezone
import logging
import secrets
from urllib.parse import quote

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.database import get_db
from app.models import DemoLead, Store
from app.schemas import DemoLeadCreateRequest, DemoLeadResponse, normalize_mobile_number
from app.security import build_store_context
from app.services.whatsapp import WhatsAppService

logger = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))

LEAD_SHEET_HEADERS = [
    "Lead ID",
    "Created At (IST)",
    "Owner Name",
    "Shop Name",
    "City",
    "Business Category",
    "WhatsApp Number",
    "Source",
    "Status",
    "Quick WhatsApp Link",
    "Notes",
]

router = APIRouter(prefix="/api/v1/public", tags=["Agency Demo Lead Capture (/get-demo)"])


def _generate_lead_id() -> str:
    date_part = datetime.now(IST).strftime("%Y%m%d")
    return f"LEAD-{date_part}-{secrets.token_hex(3).upper()}"


def _sync_lead_to_agency_sheet(settings: Settings, lead: DemoLead) -> bool:
    if not (settings.agency_leads_spreadsheet_id and settings.google_service_account_file):
        return False

    try:
        import gspread
        from google.oauth2.service_account import Credentials

        scopes = ["https://www.googleapis.com/auth/spreadsheets"]
        creds = Credentials.from_service_account_file(
            settings.google_service_account_file, scopes=scopes
        )
        client = gspread.authorize(creds)
        spreadsheet = client.open_by_key(settings.agency_leads_spreadsheet_id)
        try:
            ws = spreadsheet.worksheet(settings.agency_leads_worksheet_name)
            if not ws.row_values(1):
                ws.append_row(LEAD_SHEET_HEADERS, value_input_option="RAW")
        except gspread.WorksheetNotFound:
            ws = spreadsheet.add_worksheet(
                title=settings.agency_leads_worksheet_name,
                rows=1000,
                cols=len(LEAD_SHEET_HEADERS),
            )
            ws.append_row(LEAD_SHEET_HEADERS, value_input_option="RAW")

        dt = lead.created_at
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        created_ist = dt.astimezone(IST).strftime("%Y-%m-%d %H:%M:%S")

        intro = quote(
            f"Namaskar {lead.owner_name}! Thank you for requesting a free WhatsApp ordering demo for {lead.shop_name}."
        )
        wa_link = f"https://wa.me/{lead.whatsapp_number}?text={intro}"

        ws.append_row(
            [
                lead.lead_id,
                created_ist,
                lead.owner_name,
                lead.shop_name,
                lead.city,
                lead.business_category,
                lead.whatsapp_number,
                lead.source,
                lead.status,
                wa_link,
                lead.notes or "",
            ],
            value_input_option="USER_ENTERED",
        )
        return True
    except Exception as exc:  # noqa: BLE001
        logger.error(
            "Agency leads Google Sheet sync failed",
            extra={"extra_data": {"lead_id": lead.lead_id, "error": str(exc)}},
        )
        return False


async def _notify_agency_owner_whatsapp(
    db: Session, settings: Settings, lead: DemoLead
) -> None:
    if not settings.agency_owner_whatsapp_number.strip():
        return

    try:
        owner_phone = normalize_mobile_number(settings.agency_owner_whatsapp_number)
    except ValueError:
        return

    default_store = (
        db.query(Store).filter(Store.slug == settings.default_store_slug.lower()).first()
    )
    if default_store is None:
        return

    ctx = build_store_context(settings, default_store)
    wa = WhatsAppService(settings, ctx)
    body = (
        f"New Demo Lead — {settings.agency_brand_name}\n"
        f"Lead ID: {lead.lead_id}\n"
        f"Owner: {lead.owner_name}\n"
        f"Shop: {lead.shop_name} ({lead.city})\n"
        f"Category: {lead.business_category}\n"
        f"WhatsApp: +{lead.whatsapp_number}\n"
        f"Source: {lead.source}\n"
        f"Tap to Chat: https://wa.me/{lead.whatsapp_number}"
    )
    await wa.send_text_message(
        db,
        idempotency_key=f"demo_lead:{lead.lead_id}:owner_alert",
        recipient_phone=owner_phone,
        notification_type="agency_demo_lead_alert",
        body=body,
        preview_url=False,
    )


@router.post("/demo-leads", response_model=DemoLeadResponse, status_code=status.HTTP_201_CREATED)
async def create_demo_lead(
    payload: DemoLeadCreateRequest,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> DemoLeadResponse:
    """Capture an inbound prospective shopkeeper lead from /get-demo, Reels, or Meta Ads."""
    lead = DemoLead(
        lead_id=_generate_lead_id(),
        owner_name=payload.owner_name.strip(),
        shop_name=payload.shop_name.strip(),
        city=payload.city.strip(),
        business_category=payload.business_category.strip(),
        whatsapp_number=payload.whatsapp_number,
        source=(payload.source or "direct").strip()[:64],
        notes=payload.notes.strip() if payload.notes else None,
        status="NEW",
        sheet_synced=False,
    )
    db.add(lead)
    db.commit()
    db.refresh(lead)

    if _sync_lead_to_agency_sheet(settings, lead):
        lead.sheet_synced = True
        db.commit()
        db.refresh(lead)

    await _notify_agency_owner_whatsapp(db, settings, lead)

    base = settings.base_url.rstrip("/")
    sample_url = f"{base}/order/{settings.default_store_slug.lower()}"

    chat_url: str | None = None
    if settings.agency_owner_whatsapp_number.strip():
        try:
            agency_phone = normalize_mobile_number(settings.agency_owner_whatsapp_number)
            pre = quote(
                f"Hi! I just requested a free demo for {lead.shop_name} ({lead.city}). Lead ID: {lead.lead_id}"
            )
            chat_url = f"https://wa.me/{agency_phone}?text={pre}"
        except ValueError:
            chat_url = None

    return DemoLeadResponse(
        lead_id=lead.lead_id,
        status=lead.status,
        message=(
            f"Thank you, {lead.owner_name}! We will send a personalized live demo link for "
            f"{lead.shop_name} on WhatsApp shortly."
        ),
        sample_order_form_url=sample_url,
        agency_whatsapp_chat_url=chat_url,
        created_at=lead.created_at,
    )
