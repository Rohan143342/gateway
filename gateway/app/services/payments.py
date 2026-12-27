"""Stripe Checkout, signed/idempotent webhooks, tax, and card-fraud velocity controls."""

from __future__ import annotations

import hashlib
import json
import time
from typing import Any, Dict, Optional, Protocol
from uuid import UUID

import stripe
from redis.asyncio import Redis

from app.config import Settings
from app.schemas.openai import GatewayError
from app.services.limits import RateLimiter

CENTS_TO_NANO = 10_000_000  # $0.01 = 10,000,000 nano_usd


class StripeCheckoutGateway(Protocol):
    async def create_checkout_session(self, params: Dict[str, Any]) -> Dict[str, Any]: ...


class LiveStripeCheckoutGateway:
    """Calls official Stripe SDK to create Checkout Sessions with Stripe Tax."""

    def __init__(self, api_key: str) -> None:
        self.client = stripe.StripeClient(api_key)

    async def create_checkout_session(self, params: Dict[str, Any]) -> Dict[str, Any]:
        session = await self.client.checkout.sessions.create_async(params=params)
        return {"id": session.id, "url": session.url}


class BillingService:
    """Coordinates top-up checkout sessions, anti-fraud limits, and signed webhook processing."""

    def __init__(
        self,
        store: Any,
        redis: Redis,
        settings: Settings,
        stripe_gateway: Optional[StripeCheckoutGateway] = None,
    ) -> None:
        self.store = store
        self.redis = redis
        self.settings = settings
        self.limiter = RateLimiter(redis)
        self.stripe_gateway = stripe_gateway or LiveStripeCheckoutGateway(settings.stripe_secret_key)

    async def create_topup_checkout(
        self,
        user_id: UUID,
        amount_cents: int,
        client_ip: str,
        request_id: str,
    ) -> Dict[str, Any]:
        profile = await self.store.get_user_billing_profile(user_id)
        if profile["status"] != "active":
            raise GatewayError(403, "Account is suspended", error_type="permission_error", code="account_suspended")
        if profile["email_verified_at"] is None:
            raise GatewayError(
                403,
                "Verify your email address before purchasing prepaid credits",
                error_type="permission_error",
                code="email_not_verified",
            )

        max_cents = (
            self.settings.max_topup_cents_new_user
            if profile["trust_tier"] == "new"
            else self.settings.max_topup_cents_trusted
        )
        if amount_cents < self.settings.min_topup_cents or amount_cents > max_cents:
            raise GatewayError(
                400,
                f"Top-up amount must be between {self.settings.min_topup_cents} and {max_cents} USD cents",
                param="amount_cents",
                code="invalid_topup_amount",
            )

        # Fraud / card-testing velocity controls (per-user and per-IP per hour)
        now_ms = int(time.time() * 1000)
        hour_ms = 3_600_000
        u_ok = await self.limiter._sliding_window(
            f"fraud:chk:u:{user_id}", now_ms, hour_ms, self.settings.checkout_attempts_per_hour_user, 1, request_id
        )
        ip_ok = await self.limiter._sliding_window(
            f"fraud:chk:ip:{client_ip}", now_ms, hour_ms, self.settings.checkout_attempts_per_hour_ip, 1, request_id
        )
        if u_ok == 0 or ip_ok == 0:
            raise GatewayError(
                429,
                "Too many checkout attempts; please try again later",
                error_type="rate_limit_error",
                code="checkout_rate_limited",
            )

        credit_nano = amount_cents * CENTS_TO_NANO
        fee_bps = int(profile["topup_fee_bps"])
        flat_nano = int(profile["topup_flat_nano"])
        unrounded_fee_nano = ((credit_nano * fee_bps) + 9_999) // 10_000 + flat_nano
        fee_cents = (unrounded_fee_nano + CENTS_TO_NANO - 1) // CENTS_TO_NANO
        fee_nano = fee_cents * CENTS_TO_NANO
        gross_cents = amount_cents + fee_cents

        session_params: Dict[str, Any] = {
            "mode": "payment",
            "payment_method_types": ["card"],
            "customer_email": profile["email"],
            "billing_address_collection": "required",
            "tax_id_collection": {"enabled": True},
            "automatic_tax": {"enabled": self.settings.stripe_tax_enabled},
            "line_items": [
                {
                    "price_data": {
                        "currency": "usd",
                        "unit_amount": amount_cents,
                        "product_data": {
                            "name": "Prepaid LLM API Credits (USD)",
                            "tax_code": "txcd_10103001",  # SaaS / API cloud services
                        },
                    },
                    "quantity": 1,
                }
            ],
            "metadata": {
                "user_id": str(user_id),
                "credit_nano": str(credit_nano),
                "fee_nano": str(fee_nano),
                "fee_cents": str(fee_cents),
                "gross_cents": str(gross_cents),
            },
            "success_url": self.settings.checkout_success_url,
            "cancel_url": self.settings.checkout_cancel_url,
        }
        if fee_cents:
            session_params["line_items"].append(
                {
                    "price_data": {
                        "currency": "usd",
                        "unit_amount": fee_cents,
                        "product_data": {
                            "name": "Gateway platform fee",
                            "tax_code": "txcd_10103001",
                        },
                    },
                    "quantity": 1,
                }
            )

        session = await self.stripe_gateway.create_checkout_session(session_params)
        await self.store.create_pending_payment(
            user_id=user_id,
            checkout_session_id=session["id"],
            gross_cents=gross_cents,
            fee_cents=fee_cents,
            credit_nano=credit_nano,
            country_code=profile.get("country_code"),
        )
        return {
            "checkout_session_id": session["id"],
            "checkout_url": session["url"],
            "credit_cents": amount_cents,
            "gross_cents": gross_cents,
            "fee_cents": fee_cents,
            "credit_nano": credit_nano,
        }

    async def process_signed_webhook(self, raw_body: bytes, stripe_signature: Optional[str]) -> Dict[str, Any]:
        if not stripe_signature:
            raise GatewayError(
                400,
                "Missing Stripe-Signature header",
                error_type="invalid_request_error",
                code="missing_webhook_signature",
            )
        try:
            event = stripe.Webhook.construct_event(
                payload=raw_body,
                sig_header=stripe_signature,
                secret=self.settings.stripe_webhook_secret,
            )
        except stripe.SignatureVerificationError as exc:
            raise GatewayError(
                400,
                "Invalid Stripe webhook signature",
                error_type="invalid_request_error",
                code="invalid_webhook_signature",
            ) from exc
        except ValueError as exc:
            raise GatewayError(
                400,
                "Invalid Stripe webhook payload",
                error_type="invalid_request_error",
                code="invalid_webhook_payload",
            ) from exc

        payload_hash = hashlib.sha256(raw_body).hexdigest()
        event_dict = json.loads(raw_body.decode("utf-8"))
        result = await self.store.apply_stripe_event(
            event_id=event.id,
            event_type=event.type,
            payload_hash=payload_hash,
            data_obj=event_dict["data"]["object"],
        )
        if result.get("status") == "retry":
            raise GatewayError(
                503,
                "Stripe event could not be matched to a payment yet; retry later",
                error_type="server_error",
                code="webhook_processing_retry",
            )
        return result
