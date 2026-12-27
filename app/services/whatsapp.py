"""Multi-tenant WhatsApp Business Cloud API client with retries and deduplication."""

import asyncio
from datetime import datetime, timezone
import json
import logging
from typing import Any
import uuid

import httpx
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import NotificationLog, NotificationStatus
from app.security import StoreRuntimeContext

logger = logging.getLogger(__name__)


class WhatsAppService:
    """Sends tenant-scoped WhatsApp Cloud API messages with idempotency & retry backoff."""

    def __init__(self, settings: Settings, ctx: StoreRuntimeContext) -> None:
        self.settings = settings
        self.ctx = ctx
        self.store = ctx.store

    @property
    def _messages_url(self) -> str:
        return (
            f"https://graph.facebook.com/{self.settings.whatsapp_api_version}/"
            f"{self.store.whatsapp_phone_number_id}/messages"
        )

    def build_welcome_text(self) -> str:
        st = self.store
        return (
            f"Welcome to {st.store_name}!\n\n"
            f"Store Timings: {st.open_time} - {st.close_time} ({st.open_days})\n"
            f"Prescription & Order Form: {st.order_form_url}\n\n"
            "How it works:\n"
            "1. Submit your name, mobile number, prescription (photo/PDF), and delivery or pickup choice on the form.\n"
            "2. Our authorized pharmacist will verify your prescription and medicine stock, then confirm the final bill.\n"
            "3. You will receive your bill and payment link right here on WhatsApp."
        )

    async def send_text_message(
        self,
        db: Session,
        *,
        idempotency_key: str,
        recipient_phone: str,
        notification_type: str,
        body: str,
        order_id: str | None = None,
        preview_url: bool = True,
    ) -> NotificationLog:
        payload: dict[str, Any] = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": recipient_phone,
            "type": "text",
            "text": {
                "preview_url": preview_url,
                "body": body,
            },
        }
        return await self._send_idempotent(
            db,
            idempotency_key=f"store:{self.store.id}:{idempotency_key}",
            order_id=order_id,
            recipient_phone=recipient_phone,
            notification_type=notification_type,
            template_name=None,
            payload=payload,
        )

    async def send_utility_template(
        self,
        db: Session,
        *,
        idempotency_key: str,
        recipient_phone: str,
        notification_type: str,
        template_name: str,
        body_parameters: list[str],
        fallback_text: str,
        order_id: str | None = None,
    ) -> NotificationLog:
        """Send a Meta WhatsApp utility template (or text fallback when templates disabled)."""
        if self.store.whatsapp_use_templates:
            payload: dict[str, Any] = {
                "messaging_product": "whatsapp",
                "recipient_type": "individual",
                "to": recipient_phone,
                "type": "template",
                "template": {
                    "name": template_name,
                    "language": {"code": self.store.whatsapp_template_language},
                    "components": [
                        {
                            "type": "body",
                            "parameters": [
                                {"type": "text", "text": str(param)} for param in body_parameters
                            ],
                        }
                    ],
                },
            }
            used_template: str | None = template_name
        else:
            payload = {
                "messaging_product": "whatsapp",
                "recipient_type": "individual",
                "to": recipient_phone,
                "type": "text",
                "text": {"preview_url": True, "body": fallback_text},
            }
            used_template = None

        return await self._send_idempotent(
            db,
            idempotency_key=f"store:{self.store.id}:{idempotency_key}",
            order_id=order_id,
            recipient_phone=recipient_phone,
            notification_type=notification_type,
            template_name=used_template,
            payload=payload,
        )

    async def _send_idempotent(
        self,
        db: Session,
        *,
        idempotency_key: str,
        order_id: str | None,
        recipient_phone: str,
        notification_type: str,
        template_name: str | None,
        payload: dict[str, Any],
    ) -> NotificationLog:
        existing = (
            db.query(NotificationLog)
            .filter(
                NotificationLog.store_id == self.store.id,
                NotificationLog.idempotency_key == idempotency_key,
            )
            .first()
        )
        if existing and existing.status == NotificationStatus.SENT.value:
            logger.info(
                "Skipped duplicate WhatsApp notification",
                extra={
                    "extra_data": {
                        "store_slug": self.store.slug,
                        "idempotency_key": idempotency_key,
                        "order_id": order_id,
                    }
                },
            )
            return existing

        if existing is None:
            record = NotificationLog(
                store_id=self.store.id,
                idempotency_key=idempotency_key,
                order_id=order_id,
                recipient_phone=recipient_phone,
                channel="whatsapp",
                notification_type=notification_type,
                template_name=template_name,
                payload_json=json.dumps(payload),
                status=NotificationStatus.PENDING.value,
                attempts=0,
            )
            db.add(record)
            try:
                db.commit()
                db.refresh(record)
            except IntegrityError:
                db.rollback()
                existing = (
                    db.query(NotificationLog)
                    .filter(
                        NotificationLog.store_id == self.store.id,
                        NotificationLog.idempotency_key == idempotency_key,
                    )
                    .first()
                )
                if existing and existing.status == NotificationStatus.SENT.value:
                    return existing
                record = existing  # type: ignore[assignment]
        else:
            record = existing
            record.payload_json = json.dumps(payload)
            db.commit()

        await self._dispatch_record(db, record, payload)
        return record

    async def retry_failed_notifications(self, db: Session, limit: int = 50) -> dict[str, int]:
        """Re-attempt delivery ONLY for THIS store's failed WhatsApp notifications."""
        failed_logs = (
            db.query(NotificationLog)
            .filter(
                NotificationLog.store_id == self.store.id,
                NotificationLog.status == NotificationStatus.FAILED.value,
            )
            .order_by(NotificationLog.created_at.asc())
            .limit(limit)
            .all()
        )
        succeeded = 0
        failed = 0
        for record in failed_logs:
            payload = json.loads(record.payload_json)
            await self._dispatch_record(db, record, payload)
            if record.status == NotificationStatus.SENT.value:
                succeeded += 1
            else:
                failed += 1
        return {"attempted": len(failed_logs), "succeeded": succeeded, "failed": failed}

    async def _dispatch_record(
        self, db: Session, record: NotificationLog, payload: dict[str, Any]
    ) -> None:
        last_error: str | None = None
        max_retries = self.settings.http_max_retries

        for attempt in range(1, max_retries + 1):
            record.attempts += 1
            try:
                message_id = await self._send_http(payload)
                record.status = NotificationStatus.SENT.value
                record.provider_message_id = message_id
                record.last_error = None
                record.sent_at = datetime.now(timezone.utc)
                db.commit()
                db.refresh(record)
                logger.info(
                    "WhatsApp notification sent",
                    extra={
                        "extra_data": {
                            "store_slug": self.store.slug,
                            "idempotency_key": record.idempotency_key,
                            "order_id": record.order_id,
                            "notification_type": record.notification_type,
                            "message_id": message_id,
                        }
                    },
                )
                return
            except Exception as exc:  # noqa: BLE001
                last_error = str(exc)
                logger.warning(
                    "WhatsApp send attempt failed",
                    extra={
                        "extra_data": {
                            "store_slug": self.store.slug,
                            "idempotency_key": record.idempotency_key,
                            "attempt": attempt,
                            "max_retries": max_retries,
                            "error": last_error,
                        }
                    },
                )
                if attempt < max_retries:
                    await asyncio.sleep(
                        self.settings.http_retry_backoff_seconds * (2 ** (attempt - 1))
                    )

        record.status = NotificationStatus.FAILED.value
        record.last_error = last_error
        db.commit()
        db.refresh(record)

    async def _send_http(self, payload: dict[str, Any]) -> str:
        if self.store.whatsapp_mock_mode:
            return f"wamid.mock.{self.store.slug}.{uuid.uuid4().hex[:12]}"

        if not self.store.whatsapp_phone_number_id or not self.ctx.whatsapp_access_token:
            raise RuntimeError(
                f"Store '{self.store.slug}' requires whatsapp_phone_number_id and whatsapp_access_token when mock mode is false."
            )

        headers = {
            "Authorization": f"Bearer {self.ctx.whatsapp_access_token}",
            "Content-Type": "application/json",
        }
        async with httpx.AsyncClient(timeout=self.settings.http_timeout_seconds) as client:
            response = await client.post(self._messages_url, headers=headers, json=payload)
            if response.status_code >= 400:
                raise RuntimeError(
                    f"WhatsApp API error {response.status_code}: {response.text[:500]}"
                )
            data = response.json()
            messages = data.get("messages") or []
            return messages[0].get("id", "unknown") if messages else "unknown"
