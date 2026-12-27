"""Gateway configuration (UTC enforced, secrets validated)."""

from __future__ import annotations

import os
import socket
from functools import lru_cache
from typing import Dict, List
from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # Deployment configuration must come from process environment variables.
    # The Compose .env file is loaded by Docker and must not silently become
    # an application secret source in a separate process.
    model_config = SettingsConfigDict(extra="ignore")

    app_env: str = Field(default="development")
    tz: str = Field(default="UTC")
    gateway_instance_id: str = Field(default_factory=lambda: f"gw-{socket.gethostname()}-{os.getpid()}")

    database_url: str = Field(default="postgresql://postgres:postgres@postgres:5432/llmgateway")
    redis_url: str = Field(default="redis://redis:6379/0")

    litellm_base_url: str = Field(default="http://litellm:4000")
    litellm_master_key: str = Field(default="sk-internal-litellm-dev-change-me")

    # HMAC pepper for API key hashing (must be 32+ bytes in production)
    api_key_pepper: str = Field(default="dev-pepper-change-me-in-production-32bytes")
    # Admin bootstrap token for Phase 1 key/user provisioning before Phase 3 web auth
    admin_bootstrap_token: str = Field(default="")

    # Request & cost-bounding guardrails
    max_request_bytes: int = Field(default=2 * 1024 * 1024)  # 2 MiB
    default_max_tokens: int = Field(default=4096)
    max_choices_n: int = Field(default=4)
    upstream_timeout_seconds: float = Field(default=120.0)
    hold_grace_seconds: int = Field(default=60)

    # Default per-key rate limits (when key uses defaults)
    default_rpm_limit: int = Field(default=60)
    default_tpm_limit: int = Field(default=100_000)
    default_max_concurrent: int = Field(default=10)
    management_key_rate_limit_daily: int = Field(default=10000)

    # Dedicated modality surfaces (OpenRouter-style dedicated endpoints)
    modality_enabled: List[str] = Field(
        default_factory=lambda: [
            "embeddings",
            "image_generation",
            "audio_speech",
            "audio_transcription",
            "rerank",
            "video",
        ]
    )
    modality_default_rpm_limit: int = Field(default=60)
    modality_default_tpm_limit: int = Field(default=100_000)

    # Privacy: never log prompt content or API keys by default
    log_prompts: bool = Field(default=False)
    # Provider routing (OpenRouter-style multi-provider fallback)
    default_provider_sort: str = Field(default="balanced")
    routing_epsilon: float = Field(default=0.1, ge=0.0, le=1.0)
    provider_metrics_ttl_seconds: int = Field(default=3600, ge=0)
    provider_endpoints: Dict[str, str] = Field(default_factory=dict)

    # Auto-run SQL migrations on startup (useful for dev/CI; disable in multi-replica prod if managed externally)
    run_migrations_on_startup: bool = Field(default=True)

    # Stripe Checkout, Webhooks & Tax (Phase 2)
    stripe_secret_key: str = Field(default="sk_test_change_me")
    stripe_webhook_secret: str = Field(default="whsec_change_me")
    stripe_tax_enabled: bool = Field(default=True)
    checkout_success_url: str = Field(default="https://localhost/dashboard/billing?status=success")
    checkout_cancel_url: str = Field(default="https://localhost/dashboard/billing?status=cancelled")

    # Anti-fraud & card-testing controls
    min_topup_cents: int = Field(default=500)
    max_topup_cents_new_user: int = Field(default=25_000)
    max_topup_cents_trusted: int = Field(default=500_000)
    checkout_attempts_per_hour_user: int = Field(default=5)
    checkout_attempts_per_hour_ip: int = Field(default=10)
    auth_login_attempts_per_hour_ip: int = Field(default=20)
    auth_login_attempts_per_hour_email: int = Field(default=10)
    password_reset_attempts_per_hour_ip: int = Field(default=10)
    password_reset_attempts_per_hour_email: int = Field(default=3)

    # Hold crash recovery & daily reconciliation
    hold_reaper_interval_seconds: float = Field(default=15.0)
    reconciliation_tolerance_nano: int = Field(default=10_000_000)  # $0.01

    # Web Auth, Sessions & Email (Phase 3)
    public_web_url: str = Field(default="https://localhost")
    session_ttl_hours: int = Field(default=168)  # 7 days
    cookie_secure: bool = Field(default=False)
    request_log_retention_interval_seconds: float = Field(default=3600.0)
    smtp_host: str = Field(default="")
    smtp_port: int = Field(default=587)
    smtp_starttls: bool = Field(default=True)
    smtp_user: str = Field(default="")
    smtp_password: str = Field(default="")
    smtp_from_email: str = Field(default="noreply@localhost")
    google_client_id: str = Field(default="")
    google_client_secret: str = Field(default="")
    google_redirect_uri: str = Field(default="")

    # Workspace features. Secrets are supplied only through deployment environment.
    byok_encryption_key: str = Field(default="")
    files_s3_endpoint_url: str = Field(default="")
    files_s3_bucket: str = Field(default="")
    files_s3_region: str = Field(default="us-east-1")
    files_s3_access_key_id: str = Field(default="")
    files_s3_secret_access_key: str = Field(default="")

    @model_validator(mode="after")
    def validate_production_web_settings(self) -> "Settings":
        if self.app_env.lower() == "production":
            if not self.cookie_secure:
                raise ValueError("COOKIE_SECURE must be true in production")
            if not self.smtp_host.strip():
                raise ValueError("SMTP_HOST must be configured in production")
            if not self.public_web_url.startswith("https://"):
                raise ValueError("PUBLIC_WEB_URL must use HTTPS in production")
            if self.google_redirect_uri.strip() and not self.google_redirect_uri.startswith("https://"):
                raise ValueError("GOOGLE_REDIRECT_URI must use HTTPS in production")
            token = self.admin_bootstrap_token.strip()
            token_lower = token.lower()
            placeholder_markers = (
                "change-me",
                "changeme",
                "dev-admin",
                "dev-token",
                "placeholder",
                "test-admin",
            )
            if len(token) < 32 or any(marker in token_lower for marker in placeholder_markers):
                raise ValueError("ADMIN_BOOTSTRAP_TOKEN must be explicitly configured with at least 32 non-placeholder characters in production")
        if bool(self.google_client_id.strip()) != bool(self.google_client_secret.strip()):
            raise ValueError("GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET must both be configured")
        return self


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    os.environ["TZ"] = "UTC"
    return settings
