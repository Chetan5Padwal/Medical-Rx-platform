"""Optional per-store Google Sheets synchronization for orders & pharmacist verification."""

from datetime import timedelta, timezone
import logging

from app.config import Settings
from app.models import Order, Store

logger = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))

SHEET_HEADERS = [
    "Order ID",
    "Created At (IST)",
    "Customer Name",
    "Mobile Number",
    "Fulfillment",
    "Delivery Address",
    "Prescription File",
    "Status",
    "Stock Verified",
    "Medicines Details",
    "Final Bill (INR)",
    "Pharmacist Name",
    "Payment Status",
    "Payment Link",
    "Payment Ref",
    "Notes / Rejection Reason",
]


class GoogleSheetsService:
    """Syncs orders to a store's configured Google Sheet when enabled for that store."""

    def __init__(self, settings: Settings, store: Store) -> None:
        self.settings = settings
        self.store = store

    @property
    def enabled(self) -> bool:
        return bool(
            self.store.google_sheets_enabled
            and self.store.google_sheets_spreadsheet_id
            and self.settings.google_service_account_file
        )

    def _get_worksheet(self):
        import gspread
        from google.oauth2.service_account import Credentials

        scopes = ["https://www.googleapis.com/auth/spreadsheets"]
        creds = Credentials.from_service_account_file(
            self.settings.google_service_account_file, scopes=scopes
        )
        client = gspread.authorize(creds)
        spreadsheet = client.open_by_key(self.store.google_sheets_spreadsheet_id)
        try:
            ws = spreadsheet.worksheet(self.store.google_sheets_worksheet_name)
            if not ws.row_values(1):
                ws.append_row(SHEET_HEADERS, value_input_option="RAW")
        except gspread.WorksheetNotFound:
            ws = spreadsheet.add_worksheet(
                title=self.store.google_sheets_worksheet_name,
                rows=1000,
                cols=len(SHEET_HEADERS),
            )
            ws.append_row(SHEET_HEADERS, value_input_option="RAW")
        return ws

    def _order_to_row(self, order: Order) -> list[str]:
        created_ist = ""
        if order.created_at:
            dt = order.created_at
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            created_ist = dt.astimezone(IST).strftime("%Y-%m-%d %H:%M:%S")
        return [
            order.order_id,
            created_ist,
            order.customer_name,
            order.mobile_number,
            order.fulfillment_type,
            order.delivery_address or "Store Pickup",
            order.prescription_filename,
            order.status,
            "YES" if order.stock_verified else "NO",
            order.medicines_details or "",
            f"{order.final_bill_amount:.2f}" if order.final_bill_amount is not None else "",
            order.verified_by or "",
            order.payment_status,
            order.payment_link_url or "",
            order.payment_reference or "",
            order.rejection_reason or order.pharmacist_notes or "",
        ]

    def sync_order(self, order: Order) -> int | None:
        if not self.enabled:
            return order.sheet_row_number

        try:
            ws = self._get_worksheet()
            row_values = self._order_to_row(order)
            cell = ws.find(order.order_id, in_column=1)
            if cell is not None:
                ws.update(
                    f"A{cell.row}:P{cell.row}", [row_values], value_input_option="USER_ENTERED"
                )
                return cell.row

            ws.append_row(row_values, value_input_option="USER_ENTERED")
            created_cell = ws.find(order.order_id, in_column=1)
            return created_cell.row if created_cell else None
        except Exception as exc:  # noqa: BLE001
            logger.error(
                "Google Sheets sync failed",
                extra={
                    "extra_data": {
                        "store_slug": self.store.slug,
                        "order_id": order.order_id,
                        "error": str(exc),
                    }
                },
            )
            return order.sheet_row_number
