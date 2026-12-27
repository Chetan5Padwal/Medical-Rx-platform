"""Multi-tenant payment gateway / UPI payment link generation with retries."""

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import logging
from urllib.parse import urlencode
import uuid

import httpx

from app.config import Settings
from app.security import StoreRuntimeContext

logger = logging.getLogger(__name__)


@dataclass
class PaymentRequestResult:
    provider: str
    payment_request_id: str
    payment_link_url: str


class PaymentService:
    """Generates UPI / payment links using THIS store's own Razorpay or UPI credentials."""

    def __init__(self, settings: Settings, ctx: StoreRuntimeContext) -> None:
        self.settings = settings
        self.ctx = ctx
        self.store = ctx.store

    async def create_payment_link(
        self,
        *,
        order_id: str,
        customer_name: str,
        mobile_number: str,
        amount_inr: Decimal,
        description: str,
    ) -> PaymentRequestResult:
        provider = self.store.payment_provider
        if provider == "razorpay":
            return await self._create_razorpay_payment_link(
                order_id=order_id,
                customer_name=customer_name,
                mobile_number=mobile_number,
                amount_inr=amount_inr,
                description=description,
            )
        if provider == "upi_link":
            return self._create_upi_intent_link(
                order_id=order_id,
                amount_inr=amount_inr,
                description=description,
            )
        return self._create_mock_payment_link(order_id=order_id, amount_inr=amount_inr)

    async def _create_razorpay_payment_link(
        self,
        *,
        order_id: str,
        customer_name: str,
        mobile_number: str,
        amount_inr: Decimal,
        description: str,
    ) -> PaymentRequestResult:
        if not self.store.razorpay_key_id or not self.ctx.razorpay_key_secret:
            raise RuntimeError(
                f"Store '{self.store.slug}' requires razorpay_key_id and razorpay_key_secret."
            )

        amount_paise = int((amount_inr * Decimal("100")).quantize(Decimal("1")))
        expire_by = int(
            (
                datetime.now(timezone.utc)
                + timedelta(hours=self.settings.payment_link_expire_hours)
            ).timestamp()
        )
        contact = mobile_number if mobile_number.startswith("+") else f"+{mobile_number}"
        payload = {
            "amount": amount_paise,
            "currency": "INR",
            "accept_partial": False,
            "expire_by": expire_by,
            "reference_id": order_id,
            "description": description[:200],
            "customer": {"name": customer_name, "contact": contact},
            "notify": {"sms": False, "email": False},
            "reminder_enable": False,
            "upi_link": False,
            "notes": {
                "order_id": order_id,
                "store_slug": self.store.slug,
                "store": self.store.store_name,
            },
        }

        last_exc: Exception | None = None
        for attempt in range(1, self.settings.http_max_retries + 1):
            try:
                async with httpx.AsyncClient(timeout=self.settings.http_timeout_seconds) as client:
                    response = await client.post(
                        "https://api.razorpay.com/v1/payment_links",
                        auth=(self.store.razorpay_key_id, self.ctx.razorpay_key_secret),
                        json=payload,
                    )
                    if response.status_code >= 400:
                        raise RuntimeError(
                            f"Razorpay API error {response.status_code}: {response.text[:500]}"
                        )
                    body = response.json()
                    return PaymentRequestResult(
                        provider="razorpay",
                        payment_request_id=body["id"],
                        payment_link_url=body["short_url"],
                    )
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                logger.warning(
                    "Razorpay payment link attempt failed",
                    extra={
                        "extra_data": {
                            "store_slug": self.store.slug,
                            "order_id": order_id,
                            "attempt": attempt,
                            "error": str(exc),
                        }
                    },
                )
                if attempt < self.settings.http_max_retries:
                    await asyncio.sleep(
                        self.settings.http_retry_backoff_seconds * (2 ** (attempt - 1))
                    )
        raise RuntimeError(f"Failed to create Razorpay payment link: {last_exc}")

    def _create_upi_intent_link(
        self, *, order_id: str, amount_inr: Decimal, description: str
    ) -> PaymentRequestResult:
        vpa = self.store.store_upi_vpa or f"{self.store.slug}@upi"
        params = urlencode(
            {
                "pa": vpa,
                "pn": self.store.store_name,
                "tr": order_id,
                "tn": description[:80],
                "am": f"{amount_inr:.2f}",
                "cu": "INR",
            }
        )
        return PaymentRequestResult(
            provider="upi_link",
            payment_request_id=f"upi_{self.store.slug}_{order_id}_{uuid.uuid4().hex[:6]}",
            payment_link_url=f"upi://pay?{params}",
        )

    def _create_mock_payment_link(
        self, *, order_id: str, amount_inr: Decimal
    ) -> PaymentRequestResult:
        req_id = f"plink_mock_{self.store.slug}_{uuid.uuid4().hex[:8]}"
        url = (
            f"{self.settings.base_url.rstrip('/')}/pay/mock/{self.store.slug}/{order_id}"
            f"?ref={req_id}&amount={amount_inr:.2f}"
        )
        return PaymentRequestResult(
            provider="mock",
            payment_request_id=req_id,
            payment_link_url=url,
        )
