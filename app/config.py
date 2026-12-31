"""Application settings loaded from environment variables."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # Platform Application
    app_name: str = "MyMedicals Multi-Tenant Automation API"
    app_env: Literal["development", "staging", "production", "test"] = "development"
    log_level: str = "INFO"
    base_url: str = "http://localhost:8000"

    # Multi-tenant Platform Security
    superadmin_api_key: str = "change-me-to-a-strong-superadmin-key"
    master_encryption_key: str = ""
    auto_bootstrap_default_store: bool = True
    default_store_slug: str = "default"

    # Database
    database_url: str = "sqlite:///./data/mymedicals.db"

    # CORS
    cors_allowed_origins: str = "*"
    cors_allow_origin_regex: str | None = None

    # Prescription Storage
    storage_backend: Literal["local", "s3"] = "local"
    prescription_storage_dir: Path = Path("./secure_storage/prescriptions")
    max_prescription_size_mb: int = Field(default=10, ge=1, le=50)
    aws_region: str = "ap-south-1"
    s3_bucket_name: str = ""
    s3_prescription_prefix: str = "prescriptions/"

    # Platform HTTP / API Defaults
    whatsapp_api_version: str = "v21.0"
    payment_link_expire_hours: int = Field(default=24, ge=1, le=168)
    google_service_account_file: str = ""
    http_timeout_seconds: float = Field(default=15.0, ge=2.0, le=60.0)
    http_max_retries: int = Field(default=3, ge=1, le=10)
    http_retry_backoff_seconds: float = Field(default=1.0, ge=0.1, le=30.0)

    # Default Store Bootstrap Settings (used only when auto-bootstrapping an initial store)
    store_name: str = "MyMedicals"
    store_open_time: str = "09:00 AM"
    store_close_time: str = "09:30 PM"
    store_open_days: str = "Monday to Sunday"
    store_address: str = "MyMedicals Store"
    store_phone: str = "+919876543210"
    existing_order_form_url: str = "https://mymedicals.in/order-form"

    admin_api_key: str = "change-me-to-a-strong-random-admin-key"
    form_webhook_secret: str = ""
    sheets_webhook_secret: str = ""

    whatsapp_mock_mode: bool = True
    whatsapp_phone_number_id: str = ""
    whatsapp_access_token: str = ""
    whatsapp_verify_token: str = "change-me-whatsapp-verify-token"
    whatsapp_app_secret: str = ""
    pharmacist_whatsapp_number: str = ""
    whatsapp_greeting_keywords: str = "hi,hello,hey,hii,start,order,menu"
    whatsapp_use_templates: bool = True
    whatsapp_template_language: str = "en"
    whatsapp_template_payment_request: str = "mymedicals_order_payment_request"
    whatsapp_template_payment_confirmed: str = "mymedicals_payment_confirmed"
    whatsapp_template_order_ready_pickup: str = "mymedicals_order_ready_pickup"
    whatsapp_template_order_out_for_delivery: str = "mymedicals_order_out_for_delivery"
    whatsapp_template_order_completed: str = "mymedicals_order_completed"
    whatsapp_template_order_rejected: str = "mymedicals_order_rejected"

    payment_provider: Literal["razorpay", "upi_link", "mock"] = "mock"
    razorpay_key_id: str = ""
    razorpay_key_secret: str = ""
    razorpay_webhook_secret: str = ""
    store_upi_vpa: str = "mymedicals@upi"

    google_sheets_enabled: bool = False
    google_sheets_spreadsheet_id: str = ""
    google_sheets_worksheet_name: str = "Orders"

    # Agency Demo Lead Capture (/get-demo)
    agency_brand_name: str = "MyMedicals Automation"
    agency_owner_whatsapp_number: str = ""
    agency_leads_spreadsheet_id: str = ""
    agency_leads_worksheet_name: str = "Leads"

    @field_validator("prescription_storage_dir", mode="before")
    @classmethod
    def _coerce_path(cls, value: str | Path) -> Path:
        return Path(value)

    @property
    def cors_origins_list(self) -> list[str]:
        if not self.cors_allowed_origins.strip():
            return []
        return [item.strip() for item in self.cors_allowed_origins.split(",") if item.strip()]

    @property
    def greeting_keywords_set(self) -> set[str]:
        return {
            kw.strip().lower()
            for kw in self.whatsapp_greeting_keywords.split(",")
            if kw.strip()
        }

    @property
    def max_prescription_bytes(self) -> int:
        return self.max_prescription_size_mb * 1024 * 1024


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
