"""FastAPI application entrypoint for MyMedicals Multi-Tenant 4-Step Automation SaaS."""

from contextlib import asynccontextmanager
import logging
import time
import uuid

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.config import get_settings
from app.database import db_manager
from app.logging_config import request_id_ctx, setup_logging
from app.routers import (
    admin,
    frontend,
    health,
    leads,
    orders,
    payment_webhook,
    superadmin,
    whatsapp_webhook,
)
from app.services.bootstrap import ensure_default_store

settings = get_settings()
setup_logging(settings.log_level)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db_manager.create_tables()
    if settings.storage_backend == "local":
        settings.prescription_storage_dir.mkdir(parents=True, exist_ok=True)
    with db_manager.session_factory() as db:
        ensure_default_store(db, settings)
    logger.info(
        "MyMedicals multi-tenant automation backend started",
        extra={
            "extra_data": {
                "env": settings.app_env,
                "storage_backend": settings.storage_backend,
                "default_store_slug": settings.default_store_slug,
            }
        },
    )
    yield


app = FastAPI(
    title=settings.app_name,
    version="2.0.0",
    description=(
        "Multi-tenant 4-stage medical store automation backend (supports 20..100+ isolated stores): "
        "(1) WhatsApp Inquiry Auto-Reply, (2) Existing EC2 Form Order Intake, "
        "(3) Store-Scoped Pharmacist Verification, and "
        "(4) Per-Store Razorpay/UPI Payment Link, Webhook Confirmation & Pickup/Delivery Updates."
    ),
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_origin_regex=settings.cors_allow_origin_regex,
    allow_credentials=False,
    allow_methods=["GET", "POST", "PATCH", "OPTIONS"],
    allow_headers=[
        "Content-Type",
        "X-Admin-API-Key",
        "X-Superadmin-API-Key",
        "X-Form-Webhook-Secret",
        "X-Sheets-Webhook-Secret",
        "X-Store-Slug",
        "X-Request-ID",
    ],
)


@app.middleware("http")
async def request_context_middleware(request: Request, call_next):
    req_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:12]
    token = request_id_ctx.set(req_id)
    start = time.perf_counter()
    try:
        response = await call_next(request)
        duration_ms = round((time.perf_counter() - start) * 1000, 2)
        response.headers["X-Request-ID"] = req_id
        logger.info(
            "HTTP request completed",
            extra={
                "extra_data": {
                    "method": request.method,
                    "path": request.url.path,
                    "status_code": response.status_code,
                    "duration_ms": duration_ms,
                }
            },
        )
        return response
    except Exception:
        logger.exception(
            "Unhandled exception during HTTP request",
            extra={"extra_data": {"method": request.method, "path": request.url.path}},
        )
        return JSONResponse(
            status_code=500,
            content={"detail": "Internal server error", "request_id": req_id},
            headers={"X-Request-ID": req_id},
        )
    finally:
        request_id_ctx.reset(token)


app.include_router(health.router)
app.include_router(frontend.router)
app.include_router(leads.router)
app.include_router(superadmin.router)
app.include_router(whatsapp_webhook.router)
app.include_router(orders.router)
app.include_router(admin.router)
app.include_router(payment_webhook.router)
