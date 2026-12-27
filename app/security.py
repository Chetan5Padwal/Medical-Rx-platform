"""Multi-tenant authentication, Fernet secret encryption, and HMAC webhook verification."""

import base64
from dataclasses import dataclass
import hashlib
import hmac
import secrets

from cryptography.fernet import Fernet
from fastapi import Depends, Header, HTTPException, status
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.database import get_db
from app.models import Store


def hash_api_key(raw_key: str) -> str:
    """Return SHA-256 hex digest for constant-time DB lookup of store API keys/secrets."""
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def generate_api_key(prefix: str = "mm_live_") -> str:
    return f"{prefix}{secrets.token_urlsafe(32)}"


def _get_fernet(settings: Settings) -> Fernet:
    if settings.master_encryption_key.strip():
        return Fernet(settings.master_encryption_key.strip().encode("utf-8"))
    if settings.app_env == "production":
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="MASTER_ENCRYPTION_KEY must be configured in production.",
        )
    # Deterministic dev/test Fernet key derived from superadmin_api_key
    derived = hashlib.sha256(settings.superadmin_api_key.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(derived))


def encrypt_secret(settings: Settings, plaintext: str | None) -> str | None:
    if not plaintext:
        return None
    return _get_fernet(settings).encrypt(plaintext.encode("utf-8")).decode("utf-8")


def decrypt_secret(settings: Settings, ciphertext: str | None) -> str:
    if not ciphertext:
        return ""
    return _get_fernet(settings).decrypt(ciphertext.encode("utf-8")).decode("utf-8")


@dataclass
class StoreRuntimeContext:
    """Resolved, decrypted runtime configuration for a single tenant store."""

    store: Store
    whatsapp_access_token: str
    whatsapp_app_secret: str
    razorpay_key_secret: str
    razorpay_webhook_secret: str

    @property
    def store_id(self) -> int:
        return self.store.id

    @property
    def slug(self) -> str:
        return self.store.slug

    @property
    def greeting_keywords_set(self) -> set[str]:
        return {
            kw.strip().lower()
            for kw in self.store.whatsapp_greeting_keywords.split(",")
            if kw.strip()
        }


def build_store_context(settings: Settings, store: Store) -> StoreRuntimeContext:
    return StoreRuntimeContext(
        store=store,
        whatsapp_access_token=decrypt_secret(settings, store.whatsapp_access_token_enc),
        whatsapp_app_secret=decrypt_secret(settings, store.whatsapp_app_secret_enc),
        razorpay_key_secret=decrypt_secret(settings, store.razorpay_key_secret_enc),
        razorpay_webhook_secret=decrypt_secret(settings, store.razorpay_webhook_secret_enc),
    )


def verify_hmac_sha256(secret: str, payload: bytes, received_signature: str, prefix: str = "") -> bool:
    """Constant-time verification of HMAC-SHA256 webhook signatures."""
    if not secret or not received_signature:
        return False
    expected = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    expected_full = f"{prefix}{expected}"
    return hmac.compare_digest(expected_full, received_signature.strip())


def verify_store_whatsapp_signature(
    settings: Settings, ctx: StoreRuntimeContext, payload: bytes, signature_header: str | None
) -> None:
    """Verify Meta X-Hub-Signature-256 header against this store's decrypted app secret."""
    if not ctx.whatsapp_app_secret:
        if settings.app_env == "production":
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Store whatsapp_app_secret must be configured in production.",
            )
        return

    if not signature_header or not verify_hmac_sha256(
        ctx.whatsapp_app_secret, payload, signature_header, prefix="sha256="
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid WhatsApp webhook signature.",
        )


def verify_store_razorpay_signature(
    settings: Settings, ctx: StoreRuntimeContext, payload: bytes, signature_header: str | None
) -> None:
    """Verify Razorpay X-Razorpay-Signature header against this store's webhook secret."""
    if not ctx.razorpay_webhook_secret:
        if settings.app_env == "production":
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Store razorpay_webhook_secret must be configured in production.",
            )
        return

    if not signature_header or not verify_hmac_sha256(
        ctx.razorpay_webhook_secret, payload, signature_header, prefix=""
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid Razorpay webhook signature.",
        )


def verify_store_form_webhook_secret(
    settings: Settings, store: Store, x_form_secret: str | None
) -> None:
    """Verify per-store shared secret for JSON intake webhooks."""
    if not store.form_webhook_secret_hash:
        if settings.app_env == "production":
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Store form_webhook_secret must be configured in production.",
            )
        return
    if not x_form_secret or not hmac.compare_digest(
        hash_api_key(x_form_secret), store.form_webhook_secret_hash
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing X-Form-Webhook-Secret header.",
        )


def verify_store_sheets_webhook_secret(
    settings: Settings, store: Store, x_sheets_secret: str | None
) -> None:
    """Verify per-store shared secret for Google Sheets Apps Script triggers."""
    if not store.sheets_webhook_secret_hash:
        if settings.app_env == "production":
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Store sheets_webhook_secret must be configured in production.",
            )
        return
    if not x_sheets_secret or not hmac.compare_digest(
        hash_api_key(x_sheets_secret), store.sheets_webhook_secret_hash
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing X-Sheets-Webhook-Secret header.",
        )


def require_superadmin_api_key(
    x_superadmin_api_key: str | None = Header(default=None, alias="X-Superadmin-API-Key"),
    settings: Settings = Depends(get_settings),
) -> str:
    """Protect platform-level store onboarding & tenant management endpoints."""
    if not x_superadmin_api_key or not hmac.compare_digest(
        x_superadmin_api_key, settings.superadmin_api_key
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing X-Superadmin-API-Key header.",
        )
    return x_superadmin_api_key


def resolve_active_store_by_slug(db: Session, slug: str) -> Store:
    store = (
        db.query(Store)
        .filter(Store.slug == slug.strip().lower(), Store.is_active.is_(True))
        .first()
    )
    if store is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Active store '{slug}' not found.",
        )
    return store


def get_current_admin_store(
    x_admin_api_key: str | None = Header(default=None, alias="X-Admin-API-Key"),
    db: Session = Depends(get_db),
) -> Store:
    """Authenticate pharmacist admin requests and bind the request to exactly ONE active store."""
    if not x_admin_api_key:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing X-Admin-API-Key header.",
        )
    key_hash = hash_api_key(x_admin_api_key)
    store = (
        db.query(Store)
        .filter(Store.admin_api_key_hash == key_hash, Store.is_active.is_(True))
        .first()
    )
    if store is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or inactive store X-Admin-API-Key.",
        )
    return store
