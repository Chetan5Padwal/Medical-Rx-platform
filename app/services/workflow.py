"""Tenant-scoped 4-stage medical store automation workflow orchestrator."""

from datetime import datetime, timezone
from decimal import Decimal
import json
import logging
import secrets
from typing import Any

from fastapi import HTTPException, UploadFile, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import (
    FulfillmentType,
    Order,
    OrderAuditLog,
    OrderStatus,
    PaymentStatus,
    ProcessedWebhook,
    Store,
)
from app.schemas import (
    FulfillmentStatusUpdateRequest,
    OrderIntakeWebhookRequest,
    PharmacistConfirmRequest,
    PharmacistRejectRequest,
    normalize_mobile_number,
)
from app.security import StoreRuntimeContext, build_store_context
from app.services.payments import PaymentService
from app.services.sheets import GoogleSheetsService
from app.services.storage import PrescriptionStorageService
from app.services.whatsapp import WhatsAppService

logger = logging.getLogger(__name__)


def generate_order_id(store_slug: str) -> str:
    prefix = "".join(ch for ch in store_slug.upper() if ch.isalnum())[:4] or "MM"
    date_part = datetime.now(timezone.utc).strftime("%Y%m%d")
    token = secrets.token_hex(3).upper()
    return f"{prefix}-{date_part}-{token}"


class WorkflowService:
    """Orchestrates Stages 1-4 strictly scoped to ONE tenant store."""

    def __init__(self, settings: Settings, store: Store) -> None:
        self.settings = settings
        self.store = store
        self.ctx: StoreRuntimeContext = build_store_context(settings, store)
        self.storage = PrescriptionStorageService(settings)
        self.whatsapp = WhatsAppService(settings, self.ctx)
        self.payments = PaymentService(settings, self.ctx)
        self.sheets = GoogleSheetsService(settings, store)

    def _record_audit(
        self,
        db: Session,
        *,
        order_id: str,
        actor_type: str,
        actor_name: str,
        action: str,
        previous_status: str | None,
        new_status: str | None,
        details: dict[str, Any] | None = None,
    ) -> None:
        db.add(
            OrderAuditLog(
                store_id=self.store.id,
                order_id=order_id,
                actor_type=actor_type,
                actor_name=actor_name,
                action=action,
                previous_status=previous_status,
                new_status=new_status,
                details_json=json.dumps(details, default=str) if details else None,
            )
        )

    def _mark_webhook_processed(
        self, db: Session, *, provider: str, event_id: str, event_type: str
    ) -> bool:
        """Return True if this event is new for THIS store; False if already processed."""
        exists = (
            db.query(ProcessedWebhook)
            .filter(
                ProcessedWebhook.store_id == self.store.id,
                ProcessedWebhook.provider == provider,
                ProcessedWebhook.event_id == event_id,
            )
            .first()
        )
        if exists:
            return False
        db.add(
            ProcessedWebhook(
                store_id=self.store.id,
                provider=provider,
                event_id=event_id,
                event_type=event_type,
            )
        )
        try:
            db.commit()
            return True
        except IntegrityError:
            db.rollback()
            return False

    # ------------------------------------------------------------------
    # Stage 1: WhatsApp Customer Inquiry
    # ------------------------------------------------------------------
    async def handle_whatsapp_webhook(self, db: Session, payload: dict[str, Any]) -> dict[str, int]:
        replied = 0
        skipped = 0

        for entry in payload.get("entry", []):
            for change in entry.get("changes", []):
                value = change.get("value") or {}
                meta_phone_id = (value.get("metadata") or {}).get("phone_number_id")
                # If both store & payload specify phone_number_id, enforce exact match
                if (
                    meta_phone_id
                    and self.store.whatsapp_phone_number_id
                    and str(meta_phone_id) != str(self.store.whatsapp_phone_number_id)
                ):
                    skipped += len(value.get("messages") or [])
                    continue

                messages = value.get("messages") or []
                for message in messages:
                    msg_id = message.get("id")
                    sender = message.get("from")
                    msg_type = message.get("type")
                    if not msg_id or not sender:
                        skipped += 1
                        continue

                    if not self._mark_webhook_processed(
                        db, provider="whatsapp", event_id=msg_id, event_type=msg_type or "unknown"
                    ):
                        skipped += 1
                        continue

                    if msg_type != "text":
                        skipped += 1
                        continue

                    body_text = ((message.get("text") or {}).get("body") or "").strip().lower()
                    first_word = body_text.split()[0] if body_text else ""
                    keywords = self.ctx.greeting_keywords_set
                    if body_text in keywords or first_word in keywords:
                        await self.whatsapp.send_text_message(
                            db,
                            idempotency_key=f"inquiry:{msg_id}",
                            recipient_phone=sender,
                            notification_type="welcome_inquiry",
                            body=self.whatsapp.build_welcome_text(),
                        )
                        replied += 1
                    else:
                        skipped += 1

        return {"replied": replied, "skipped": skipped}

    # ------------------------------------------------------------------
    # Stage 2: Existing EC2 Form Submission
    # ------------------------------------------------------------------
    async def create_order_from_form(
        self,
        db: Session,
        *,
        full_name: str,
        mobile_number: str,
        fulfillment_type: FulfillmentType,
        delivery_address: str | None,
        prescription: UploadFile,
        external_reference: str | None = None,
    ) -> Order:
        normalized_mobile = normalize_mobile_number(mobile_number)
        if fulfillment_type == FulfillmentType.DELIVERY and not (
            delivery_address and delivery_address.strip()
        ):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="delivery_address is required when fulfillment_type is 'delivery'.",
            )

        if external_reference:
            existing = (
                db.query(Order)
                .filter(
                    Order.store_id == self.store.id,
                    Order.external_reference == external_reference,
                )
                .first()
            )
            if existing:
                return existing

        order_id = generate_order_id(self.store.slug)
        stored = await self.storage.save_upload(self.store.slug, order_id, prescription)

        order = Order(
            store_id=self.store.id,
            order_id=order_id,
            external_reference=external_reference,
            customer_name=full_name.strip(),
            mobile_number=normalized_mobile,
            fulfillment_type=fulfillment_type.value,
            delivery_address=delivery_address.strip() if delivery_address else None,
            prescription_storage_backend=stored.storage_backend,
            prescription_path=stored.storage_path,
            prescription_filename=stored.original_filename,
            prescription_content_type=stored.content_type,
            prescription_sha256=stored.sha256,
            status=OrderStatus.PENDING_VERIFICATION.value,
            payment_status=PaymentStatus.UNPAID.value,
        )
        db.add(order)
        self._record_audit(
            db,
            order_id=order.order_id,
            actor_type="customer",
            actor_name=order.customer_name,
            action="ORDER_SUBMITTED",
            previous_status=None,
            new_status=order.status,
            details={"fulfillment_type": order.fulfillment_type, "store_slug": self.store.slug},
        )
        db.commit()
        db.refresh(order)

        await self._post_order_intake(db, order)
        return order

    async def create_order_from_intake_webhook(
        self, db: Session, payload: OrderIntakeWebhookRequest
    ) -> Order:
        if payload.external_reference:
            existing = (
                db.query(Order)
                .filter(
                    Order.store_id == self.store.id,
                    Order.external_reference == payload.external_reference,
                )
                .first()
            )
            if existing:
                return existing

        order = Order(
            store_id=self.store.id,
            order_id=generate_order_id(self.store.slug),
            external_reference=payload.external_reference,
            customer_name=payload.full_name.strip(),
            mobile_number=payload.mobile_number,
            fulfillment_type=payload.fulfillment_type.value,
            delivery_address=payload.delivery_address.strip() if payload.delivery_address else None,
            prescription_storage_backend="external",
            prescription_path=payload.prescription_path,
            prescription_filename=payload.prescription_filename,
            prescription_content_type=payload.prescription_content_type,
            status=OrderStatus.PENDING_VERIFICATION.value,
            payment_status=PaymentStatus.UNPAID.value,
        )
        db.add(order)
        self._record_audit(
            db,
            order_id=order.order_id,
            actor_type="customer",
            actor_name=order.customer_name,
            action="ORDER_SUBMITTED_VIA_WEBHOOK",
            previous_status=None,
            new_status=order.status,
            details={
                "external_reference": payload.external_reference,
                "store_slug": self.store.slug,
            },
        )
        db.commit()
        db.refresh(order)

        await self._post_order_intake(db, order)
        return order

    async def _post_order_intake(self, db: Session, order: Order) -> None:
        row_num = self.sheets.sync_order(order)
        if row_num and row_num != order.sheet_row_number:
            order.sheet_row_number = row_num
            db.commit()

        # Notify THIS store owner's personal WhatsApp number
        if self.store.pharmacist_whatsapp_number:
            fulfillment_label = (
                f"Home Delivery ({order.delivery_address})"
                if order.fulfillment_type == FulfillmentType.DELIVERY.value
                else "Store Pickup"
            )
            pharmacist_msg = (
                f"New Prescription Order Received — {self.store.store_name}\n"
                f"Order ID: {order.order_id}\n"
                f"Customer: {order.customer_name} (+{order.mobile_number})\n"
                f"Fulfillment: {fulfillment_label}\n"
                f"Prescription: {order.prescription_filename}\n\n"
                "Please review the prescription and verify stock in your Admin Panel."
            )
            await self.whatsapp.send_text_message(
                db,
                idempotency_key=f"order:{order.order_id}:pharmacist_new_order",
                recipient_phone=self.store.pharmacist_whatsapp_number,
                notification_type="pharmacist_new_order",
                body=pharmacist_msg,
                order_id=order.order_id,
                preview_url=False,
            )

    # ------------------------------------------------------------------
    # Stage 3 & 4a: Pharmacist Verification -> Payment Request via WhatsApp
    # ------------------------------------------------------------------
    async def pharmacist_confirm_order(
        self, db: Session, order_id: str, payload: PharmacistConfirmRequest
    ) -> tuple[Order, str]:
        order = self._get_order_or_404(db, order_id)

        if order.status == OrderStatus.AWAITING_PAYMENT.value and order.payment_link_url:
            notif = await self._send_payment_request_whatsapp(db, order)
            return order, notif.status

        if order.status != OrderStatus.PENDING_VERIFICATION.value:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Order {order.order_id} cannot be confirmed in status '{order.status}'.",
            )

        payment_res = await self.payments.create_payment_link(
            order_id=order.order_id,
            customer_name=order.customer_name,
            mobile_number=order.mobile_number,
            amount_inr=payload.final_bill_amount,
            description=f"{self.store.store_name} Order {order.order_id}",
        )

        previous_status = order.status
        order.verified_by = payload.pharmacist_name.strip()
        order.verified_at = datetime.now(timezone.utc)
        order.stock_verified = True
        order.medicines_details = payload.medicines_details.strip()
        order.pharmacist_notes = (
            payload.pharmacist_notes.strip() if payload.pharmacist_notes else None
        )
        order.final_bill_amount = payload.final_bill_amount
        order.payment_provider = payment_res.provider
        order.payment_request_id = payment_res.payment_request_id
        order.payment_link_url = payment_res.payment_link_url
        order.payment_status = PaymentStatus.LINK_SENT.value
        order.status = OrderStatus.AWAITING_PAYMENT.value

        self._record_audit(
            db,
            order_id=order.order_id,
            actor_type="pharmacist",
            actor_name=order.verified_by,
            action="ORDER_CONFIRMED",
            previous_status=previous_status,
            new_status=order.status,
            details={
                "final_bill_amount": str(order.final_bill_amount),
                "payment_provider": payment_res.provider,
                "payment_request_id": payment_res.payment_request_id,
            },
        )
        db.commit()
        db.refresh(order)

        self.sheets.sync_order(order)
        notif = await self._send_payment_request_whatsapp(db, order)
        return order, notif.status

    async def _send_payment_request_whatsapp(self, db: Session, order: Order):
        amount_str = f"Rs. {order.final_bill_amount:.2f}"
        fallback_text = (
            f"Hello {order.customer_name},\n\n"
            f"Your prescription for Order {order.order_id} has been verified by our pharmacist at {self.store.store_name}.\n"
            f"Final Bill Amount: {amount_str}\n"
            f"Pay securely via UPI/Card: {order.payment_link_url}\n\n"
            "Once payment is confirmed, we will update you immediately."
        )
        return await self.whatsapp.send_utility_template(
            db,
            idempotency_key=f"order:{order.order_id}:payment_request",
            recipient_phone=order.mobile_number,
            notification_type="payment_request",
            template_name=self.store.whatsapp_template_payment_request,
            body_parameters=[
                order.customer_name,
                order.order_id,
                amount_str,
                order.payment_link_url or "",
            ],
            fallback_text=fallback_text,
            order_id=order.order_id,
        )

    async def pharmacist_reject_order(
        self, db: Session, order_id: str, payload: PharmacistRejectRequest
    ) -> Order:
        order = self._get_order_or_404(db, order_id)
        if order.status != OrderStatus.PENDING_VERIFICATION.value:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Order {order.order_id} cannot be rejected in status '{order.status}'.",
            )

        previous_status = order.status
        order.verified_by = payload.pharmacist_name.strip()
        order.verified_at = datetime.now(timezone.utc)
        order.rejection_reason = payload.rejection_reason.strip()
        order.status = OrderStatus.REJECTED.value

        self._record_audit(
            db,
            order_id=order.order_id,
            actor_type="pharmacist",
            actor_name=order.verified_by,
            action="ORDER_REJECTED",
            previous_status=previous_status,
            new_status=order.status,
            details={"rejection_reason": order.rejection_reason},
        )
        db.commit()
        db.refresh(order)

        self.sheets.sync_order(order)

        fallback_text = (
            f"Hello {order.customer_name},\n\n"
            f"We could not process your Order {order.order_id} at {self.store.store_name}.\n"
            f"Reason: {order.rejection_reason}\n"
            f"Please contact us at {self.store.store_phone} or submit a clearer prescription at "
            f"{self.store.order_form_url}."
        )
        await self.whatsapp.send_utility_template(
            db,
            idempotency_key=f"order:{order.order_id}:order_rejected",
            recipient_phone=order.mobile_number,
            notification_type="order_rejected",
            template_name=self.store.whatsapp_template_order_rejected,
            body_parameters=[
                order.customer_name,
                order.order_id,
                order.rejection_reason,
            ],
            fallback_text=fallback_text,
            order_id=order.order_id,
        )
        return order

    # ------------------------------------------------------------------
    # Stage 4b: Payment Verification Webhook (Strictly Store-Scoped)
    # ------------------------------------------------------------------
    async def handle_razorpay_webhook(self, db: Session, payload: dict[str, Any]) -> dict[str, Any]:
        event = payload.get("event") or ""
        if event not in {"payment_link.paid", "payment.captured"}:
            return {"status": "ignored", "event": event}

        pl_entity = ((payload.get("payload") or {}).get("payment_link") or {}).get("entity") or {}
        pay_entity = ((payload.get("payload") or {}).get("payment") or {}).get("entity") or {}

        payment_link_id = pl_entity.get("id")
        payment_id = pay_entity.get("id") or pl_entity.get("id")
        order_id = (
            pl_entity.get("reference_id")
            or (pl_entity.get("notes") or {}).get("order_id")
            or (pay_entity.get("notes") or {}).get("order_id")
        )
        paid_paise = (
            pay_entity.get("amount") or pl_entity.get("amount_paid") or pl_entity.get("amount")
        )

        event_id = f"{event}:{payment_id or payment_link_id or order_id}"
        if not self._mark_webhook_processed(
            db, provider="razorpay", event_id=event_id, event_type=event
        ):
            return {"status": "duplicate", "event_id": event_id}

        # CRITICAL: Always scope order lookup to self.store.id!
        order = None
        if order_id:
            order = (
                db.query(Order)
                .filter(Order.store_id == self.store.id, Order.order_id == order_id)
                .first()
            )
        if order is None and payment_link_id:
            order = (
                db.query(Order)
                .filter(
                    Order.store_id == self.store.id, Order.payment_request_id == payment_link_id
                )
                .first()
            )

        if order is None:
            logger.warning(
                "Payment webhook received for unknown or foreign-store order",
                extra={
                    "extra_data": {
                        "store_slug": self.store.slug,
                        "order_id": order_id,
                        "payment_link_id": payment_link_id,
                    }
                },
            )
            return {"status": "order_not_found", "order_id": order_id}

        if order.payment_status == PaymentStatus.PAID.value:
            return {"status": "already_paid", "order_id": order.order_id}

        if paid_paise is not None and order.final_bill_amount is not None:
            expected_paise = int((order.final_bill_amount * Decimal("100")).quantize(Decimal("1")))
            if int(paid_paise) < expected_paise:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Paid amount is less than expected order bill amount.",
                )

        previous_status = order.status
        order.payment_status = PaymentStatus.PAID.value
        order.payment_reference = payment_id or payment_link_id
        order.paid_at = datetime.now(timezone.utc)
        if order.status == OrderStatus.AWAITING_PAYMENT.value:
            order.status = OrderStatus.PAID.value

        self._record_audit(
            db,
            order_id=order.order_id,
            actor_type="system",
            actor_name="razorpay_webhook",
            action="PAYMENT_CONFIRMED",
            previous_status=previous_status,
            new_status=order.status,
            details={"payment_reference": order.payment_reference, "event": event},
        )
        db.commit()
        db.refresh(order)

        self.sheets.sync_order(order)

        amount_str = f"Rs. {order.final_bill_amount:.2f}" if order.final_bill_amount else "Confirmed"
        next_step = (
            "We are preparing your order for home delivery."
            if order.fulfillment_type == FulfillmentType.DELIVERY.value
            else "We are packing your order for store pickup."
        )
        fallback_text = (
            f"Hello {order.customer_name},\n\n"
            f"Payment of {amount_str} for Order {order.order_id} at {self.store.store_name} is confirmed! "
            f"(Ref: {order.payment_reference})\n"
            f"{next_step}"
        )
        await self.whatsapp.send_utility_template(
            db,
            idempotency_key=f"order:{order.order_id}:payment_confirmed",
            recipient_phone=order.mobile_number,
            notification_type="payment_confirmed",
            template_name=self.store.whatsapp_template_payment_confirmed,
            body_parameters=[
                order.customer_name,
                order.order_id,
                amount_str,
                order.payment_reference or "",
            ],
            fallback_text=fallback_text,
            order_id=order.order_id,
        )

        if self.store.pharmacist_whatsapp_number:
            await self.whatsapp.send_text_message(
                db,
                idempotency_key=f"order:{order.order_id}:pharmacist_payment_received",
                recipient_phone=self.store.pharmacist_whatsapp_number,
                notification_type="pharmacist_payment_received",
                body=(
                    f"Payment Received — {self.store.store_name}\n"
                    f"Order ID: {order.order_id}\n"
                    f"Customer: {order.customer_name}\n"
                    f"Amount: {amount_str}\n"
                    f"Ref: {order.payment_reference}\n"
                    f"Mode: {order.fulfillment_type}"
                ),
                order_id=order.order_id,
                preview_url=False,
            )

        return {"status": "paid", "order_id": order.order_id}

    # ------------------------------------------------------------------
    # Stage 4c: Ready-for-Pickup / Out-for-Delivery / Completed Updates
    # ------------------------------------------------------------------
    async def update_fulfillment_status(
        self, db: Session, order_id: str, payload: FulfillmentStatusUpdateRequest
    ) -> Order:
        order = self._get_order_or_404(db, order_id)
        target = payload.status

        allowed_from: dict[OrderStatus, set[str]] = {
            OrderStatus.READY_FOR_PICKUP: {OrderStatus.PAID.value},
            OrderStatus.OUT_FOR_DELIVERY: {OrderStatus.PAID.value},
            OrderStatus.COMPLETED: {
                OrderStatus.PAID.value,
                OrderStatus.READY_FOR_PICKUP.value,
                OrderStatus.OUT_FOR_DELIVERY.value,
            },
        }

        if order.status == target.value:
            return order

        if order.status not in allowed_from[target]:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Cannot transition order {order.order_id} from '{order.status}' to '{target.value}'. "
                    "Payment must be confirmed before pickup/delivery updates."
                ),
            )

        if (
            target == OrderStatus.READY_FOR_PICKUP
            and order.fulfillment_type != FulfillmentType.STORE_PICKUP.value
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="READY_FOR_PICKUP is only valid for store_pickup orders.",
            )
        if (
            target == OrderStatus.OUT_FOR_DELIVERY
            and order.fulfillment_type != FulfillmentType.DELIVERY.value
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="OUT_FOR_DELIVERY is only valid for delivery orders.",
            )

        previous_status = order.status
        order.status = target.value
        self._record_audit(
            db,
            order_id=order.order_id,
            actor_type="pharmacist",
            actor_name=payload.pharmacist_name.strip(),
            action=f"STATUS_{target.value}",
            previous_status=previous_status,
            new_status=order.status,
            details={"note": payload.note} if payload.note else None,
        )
        db.commit()
        db.refresh(order)

        self.sheets.sync_order(order)
        await self._send_fulfillment_whatsapp(db, order, payload.note)
        return order

    async def _send_fulfillment_whatsapp(
        self, db: Session, order: Order, note: str | None
    ) -> None:
        note_suffix = f"\nNote: {note}" if note else ""

        if order.status == OrderStatus.READY_FOR_PICKUP.value:
            template = self.store.whatsapp_template_order_ready_pickup
            notif_type = "ready_for_pickup"
            params = [
                order.customer_name,
                order.order_id,
                f"{self.store.open_time} - {self.store.close_time}",
                self.store.store_address,
            ]
            fallback = (
                f"Hello {order.customer_name},\n\n"
                f"Your Order {order.order_id} is READY FOR PICKUP at {self.store.store_name}.\n"
                f"Address: {self.store.store_address}\n"
                f"Timings: {self.store.open_time} - {self.store.close_time}{note_suffix}"
            )
        elif order.status == OrderStatus.OUT_FOR_DELIVERY.value:
            template = self.store.whatsapp_template_order_out_for_delivery
            notif_type = "out_for_delivery"
            params = [
                order.customer_name,
                order.order_id,
                order.delivery_address or "",
            ]
            fallback = (
                f"Hello {order.customer_name},\n\n"
                f"Your Order {order.order_id} from {self.store.store_name} is OUT FOR DELIVERY "
                f"to: {order.delivery_address}.{note_suffix}"
            )
        else:
            template = self.store.whatsapp_template_order_completed
            notif_type = "order_completed"
            params = [order.customer_name, order.order_id]
            fallback = (
                f"Hello {order.customer_name},\n\n"
                f"Your Order {order.order_id} from {self.store.store_name} has been completed. "
                "Thank you for trusting us!"
            )

        await self.whatsapp.send_utility_template(
            db,
            idempotency_key=f"order:{order.order_id}:{notif_type}",
            recipient_phone=order.mobile_number,
            notification_type=notif_type,
            template_name=template,
            body_parameters=params,
            fallback_text=fallback,
            order_id=order.order_id,
        )

    def _get_order_or_404(self, db: Session, order_id: str) -> Order:
        """Strictly enforce store_id match so foreign tenants get 404 (zero data leakage)."""
        order = (
            db.query(Order)
            .filter(Order.store_id == self.store.id, Order.order_id == order_id)
            .first()
        )
        if order is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Order '{order_id}' not found.",
            )
        return order
