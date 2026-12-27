"""FastAPI application entrypoint with lifespan, OpenAI error handlers, and safe logging."""

from __future__ import annotations

import asyncio
import logging
import uuid
from contextlib import asynccontextmanager
from typing import AsyncIterator, Set
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware
from redis.asyncio import Redis

from app.config import Settings, get_settings
from app.deps import ManagementKeyRateLimiter
from app.routers import (
    account,
    auth,
    billing,
    batches,
    catalog,
    chat,
    dashboard,
    health,
    keys,
    models,
    workspace,
    workspace_console,
    embeddings,
    images,
    audio,
    rerank,
    videos,
)
from app.schemas.openai import GatewayError, OpenAIErrorDetail, OpenAIErrorResponse
from app.security import scrub_secrets
from app.services.email_service import RecordingEmailSender, SMTPEmailSender
from app.services.limits import RateLimiter
from app.services.litellm_client import LiteLLMClient
from app.services.modality_clients import ModalityLiteLLMClient
from app.services.modality_router import ModalityRouter
from app.services.provider_router import ProviderRouter
from app.services.payments import BillingService
from app.services.recovery import (
    run_alert_delivery_loop,
    run_hold_reaper_loop,
    run_request_log_retention_loop,
)

logger = logging.getLogger("gateway")


def create_app(
    settings: Settings | None = None,
    *,
    db_pool=None,
    redis_client: Redis | None = None,
    http_client: httpx.AsyncClient | None = None,
    store_override=None,
    stripe_gateway_override=None,
    email_sender_override=None,
    enable_reaper: bool = True,
) -> FastAPI:
    """Create FastAPI app; accepts optional dependency overrides for deterministic testing."""
    cfg = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        owns_pool = db_pool is None and store_override is None
        owns_redis = redis_client is None
        owns_http = http_client is None

        pool = db_pool
        if pool is None and store_override is None:
            from app.db import create_db_pool, run_migrations

            pool = await create_db_pool(cfg.database_url)
            if cfg.run_migrations_on_startup:
                await run_migrations(pool)

        redis = redis_client or Redis.from_url(cfg.redis_url, decode_responses=False)
        http = http_client or httpx.AsyncClient(timeout=cfg.upstream_timeout_seconds)

        if store_override is not None:
            store = store_override
        else:
            from app.services.ledger import PostgresLedgerStore

            store = PostgresLedgerStore(pool)

        app.state.db_pool = pool
        app.state.redis = redis
        app.state.http_client = http
        app.state.store = store
        app.state.rate_limiter = RateLimiter(redis)
        app.state.management_rate_limiter = ManagementKeyRateLimiter()
        app.state.litellm_client = LiteLLMClient(http, cfg.litellm_base_url, cfg.litellm_master_key)
        app.state.provider_router = ProviderRouter(cfg)
        app.state.modality_client = ModalityLiteLLMClient(http, cfg.litellm_base_url, cfg.litellm_master_key)
        app.state.modality_router = ModalityRouter(
            settings=cfg,
            store=store,
            rate_limiter=app.state.rate_limiter,
            client=app.state.modality_client,
            provider_router=app.state.provider_router,
        )
        app.state.billing_service = BillingService(
            store=store,
            redis=redis,
            settings=cfg,
            stripe_gateway=stripe_gateway_override,
        )
        app.state.email_sender = email_sender_override or (
            SMTPEmailSender(cfg) if cfg.smtp_host else RecordingEmailSender()
        )
        app.state.pending_settlements: Set[asyncio.Task] = set()

        stop_event = asyncio.Event()
        reaper_task = (
            asyncio.create_task(run_hold_reaper_loop(store, cfg.hold_reaper_interval_seconds, stop_event))
            if enable_reaper
            else None
        )
        retention_task = (
            asyncio.create_task(
                run_request_log_retention_loop(store, cfg.request_log_retention_interval_seconds, stop_event)
            )
            if enable_reaper
            else None
        )
        alert_task = (
            asyncio.create_task(
                run_alert_delivery_loop(store, app.state.email_sender, 15.0, stop_event)
            )
            if enable_reaper
            else None
        )

        try:
            yield
        finally:
            stop_event.set()
            if reaper_task is not None:
                reaper_task.cancel()
                await asyncio.gather(reaper_task, return_exceptions=True)
            if retention_task is not None:
                retention_task.cancel()
                await asyncio.gather(retention_task, return_exceptions=True)
            if alert_task is not None:
                alert_task.cancel()
                await asyncio.gather(alert_task, return_exceptions=True)
            if app.state.pending_settlements:
                await asyncio.gather(*list(app.state.pending_settlements), return_exceptions=True)
            if owns_http:
                await http.aclose()
            if owns_redis:
                await redis.aclose()
            if owns_pool and pool is not None:
                await pool.close()

    app = FastAPI(
        title="LLM Gateway API",
        version="0.1.0",
        docs_url="/docs",
        redoc_url=None,
        lifespan=lifespan,
    )

    if cfg.app_env.lower() == "production":
        public_host = urlsplit(cfg.public_web_url).hostname
        allowed_hosts = [public_host] if public_host else ["localhost"]
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts)

    @app.middleware("http")
    async def security_middleware(request: Request, call_next):
        request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
        request.state.request_id = request_id

        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            origin = request.headers.get("Origin")
            referer = request.headers.get("Referer")
            source = origin or (referer if referer else None)
            if source:
                source_origin = urlsplit(source)
                allowed_origin = urlsplit(cfg.public_web_url)
                source_value = (
                    f"{source_origin.scheme}://{source_origin.netloc}"
                    if source_origin.scheme and source_origin.netloc
                    else ""
                )
                allowed_value = (
                    f"{allowed_origin.scheme}://{allowed_origin.netloc}"
                    if allowed_origin.scheme and allowed_origin.netloc
                    else ""
                )
                if not source_value or not allowed_value or source_value != allowed_value:
                    body = OpenAIErrorResponse(
                        error=OpenAIErrorDetail(
                            message="Request origin is not allowed",
                            type="authentication_error",
                            param="origin",
                            code="invalid_origin",
                        )
                    )
                    return JSONResponse(status_code=403, content=body.model_dump())

        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), payment=()"
        response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
        response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        if cfg.app_env.lower() == "production":
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        if request.url.path.startswith("/v1/"):
            response.headers["Cache-Control"] = "no-store"
            response.headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'"
        return response

    @app.exception_handler(GatewayError)
    async def handle_gateway_error(_request: Request, exc: GatewayError) -> JSONResponse:
        body = OpenAIErrorResponse(
            error=OpenAIErrorDetail(
                message=scrub_secrets(exc.message),
                type=exc.error_type,
                param=exc.param,
                code=exc.code,
            )
        )
        return JSONResponse(status_code=exc.status_code, content=body.model_dump())

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(_request: Request, exc: RequestValidationError) -> JSONResponse:
        first_err = exc.errors()[0] if exc.errors() else {}
        loc = ".".join(str(x) for x in first_err.get("loc", ())) or None
        body = OpenAIErrorResponse(
            error=OpenAIErrorDetail(
                message=scrub_secrets(str(first_err.get("msg") or "Invalid request")),
                type="invalid_request_error",
                param=loc,
                code="invalid_request",
            )
        )
        return JSONResponse(status_code=400, content=body.model_dump())

    @app.exception_handler(Exception)
    async def handle_unhandled_error(_request: Request, exc: Exception) -> JSONResponse:
        logger.error("Unhandled gateway exception: %s", scrub_secrets(repr(exc)))
        body = OpenAIErrorResponse(
            error=OpenAIErrorDetail(
                message="An unexpected internal error occurred",
                type="api_error",
                param=None,
                code="internal_error",
            )
        )
        return JSONResponse(status_code=500, content=body.model_dump())

    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(dashboard.router)
    app.include_router(models.router)
    app.include_router(catalog.router)
    app.include_router(catalog.public_router)
    app.include_router(account.router)
    app.include_router(keys.router)
    app.include_router(billing.router)
    app.include_router(chat.router)
    app.include_router(batches.router)
    app.include_router(embeddings.router)
    app.include_router(images.router)
    app.include_router(audio.router)
    app.include_router(rerank.router)
    app.include_router(videos.router)
    app.include_router(workspace.router)
    app.include_router(workspace_console.router)

    return app


app = create_app()
