"""Pytest fixtures for isolated multi-tenant SQLite + temporary prescription storage testing."""

from pathlib import Path

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
import pytest

from app.config import Settings, get_settings
from app.database import DatabaseManager, get_db
from app.main import app
from app.services.bootstrap import ensure_default_store


@pytest.fixture()
def test_settings(tmp_path: Path) -> Settings:
    db_path = tmp_path / "test_mymedicals.db"
    rx_dir = tmp_path / "secure_rx"
    rx_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        app_env="test",
        base_url="https://api.mymedicals.in",
        database_url=f"sqlite:///{db_path.as_posix()}",
        prescription_storage_dir=rx_dir,
        superadmin_api_key="test-superadmin-secret",
        master_encryption_key=Fernet.generate_key().decode("utf-8"),
        auto_bootstrap_default_store=True,
        default_store_slug="default",
        store_name="MyMedicals Default",
        existing_order_form_url="https://mymedicals.in/order-form",
        admin_api_key="test-admin-secret",
        form_webhook_secret="test-form-secret",
        sheets_webhook_secret="test-sheets-secret",
        whatsapp_mock_mode=True,
        whatsapp_phone_number_id="100000000000001",
        whatsapp_verify_token="test-wa-verify-token",
        whatsapp_app_secret="test-wa-app-secret",
        whatsapp_use_templates=True,
        pharmacist_whatsapp_number="919999888877",
        payment_provider="mock",
        razorpay_webhook_secret="test-rzp-webhook-secret",
        http_max_retries=2,
        http_retry_backoff_seconds=0.1,
    )


@pytest.fixture()
def db_manager_fixture(test_settings: Settings) -> DatabaseManager:
    manager = DatabaseManager(test_settings)
    manager.create_tables()
    with manager.session_factory() as db:
        ensure_default_store(db, test_settings)
    yield manager
    manager.engine.dispose()


@pytest.fixture()
def client(test_settings: Settings, db_manager_fixture: DatabaseManager):
    app.dependency_overrides[get_settings] = lambda: test_settings
    app.dependency_overrides[get_db] = db_manager_fixture.get_session
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
