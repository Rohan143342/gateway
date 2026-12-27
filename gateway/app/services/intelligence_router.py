"""Request-aware model selection for the ``gateway/auto`` model alias."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Set, Union

from app.schemas.openai import ChatCompletionRequest, GatewayError, ImageContentPart
from app.services.ledger import AuthContext, PostgresLedgerStore
from app.services.pricing import ModelPrice, estimate_prompt_tokens_upper_bound
from app.services.provider_router import ProviderRouter, ProviderSelection

AUTO_MODEL_ID = "gateway/auto"


@dataclass(frozen=True)
class AutoRouteDecision:
    price: ModelPrice
    strategy: str
    reasons: List[str]
    eligible_models: int


def _request_max_price(req: ChatCompletionRequest) -> Dict[str, float]:
    result: Dict[str, float] = {}
    for key in ("prompt", "completion"):
        value = (req.max_price or {}).get(key)
        if value is None:
            continue
        try:
            result[key] = float(value)
        except (TypeError, ValueError):
            raise GatewayError(400, "max_price values must be numbers", param="max_price", code="invalid_parameter")
        if result[key] < 0:
            raise GatewayError(400, "max_price values must be non-negative", param="max_price", code="invalid_parameter")
    return result


def _model_fits_request(
    req: ChatCompletionRequest,
    price: ModelPrice,
    prompt_tokens: int,
    default_max_tokens: int,
    max_price: Dict[str, float],
) -> bool:
    if "chat_completions" not in (price.api_surfaces or ["chat_completions"]):
        return False
    if req.tools and not price.supports_tools:
        return False
    if req.response_format and req.response_format.type != "text" and not price.supports_json_mode:
        return False
    if req.reasoning_effort not in (None, "none") and not price.supports_reasoning:
        return False

    requested_output = req.max_completion_tokens if req.max_completion_tokens is not None else req.max_tokens
    if requested_output is not None and requested_output > price.max_output_tokens:
        return False
    output_tokens = min(requested_output or default_max_tokens, price.max_output_tokens)
    prompt_bound = prompt_tokens
    has_image = any(
        isinstance(part, ImageContentPart)
        for message in req.messages
        if isinstance(message.content, list)
        for part in message.content
    )
    if has_image and not price.supports_vision:
        return False
    if has_image:
        prompt_bound = max(prompt_bound, min(price.max_input_tokens, price.context_window - output_tokens))
    if prompt_bound > price.max_input_tokens or prompt_bound + output_tokens > price.context_window:
        return False

    prompt_cap = max_price.get("prompt")
    completion_cap = max_price.get("completion")
    if prompt_cap is not None and price.input_nano_per_tok / 1000.0 > prompt_cap:
        return False
    if completion_cap is not None and price.output_nano_per_tok / 1000.0 > completion_cap:
        return False
    return True


class IntelligenceRouter:
    """Select the best eligible live model using request constraints and observed performance."""

    async def route_chat(
        self,
        req: ChatCompletionRequest,
        *,
        auth: AuthContext,
        routing: Dict[str, Any],
        store: PostgresLedgerStore,
        provider_router: ProviderRouter,
        default_max_tokens: int,
    ) -> AutoRouteDecision:
        models = await store.list_active_models()
        if not models:
            raise GatewayError(503, "No active priced models are available for automatic routing", code="auto_route_unavailable")

        prompt_tokens = estimate_prompt_tokens_upper_bound(req)
        max_price = _request_max_price(req)
        allowlists: List[Set[str]] = []
        for values in (
            routing.get("allowed_models"),
            routing.get("account_allowed_models"),
            auth.allowed_models,
        ):
            allowed = {str(value) for value in (values or []) if value}
            if allowed:
                allowlists.append(allowed)

        candidates = [
            model for model in models
            if all(model.public_model_id in allowed for allowed in allowlists)
            and (not req.only or model.provider_name in req.only)
            and (not req.ignore or model.provider_name not in req.ignore)
            and _model_fits_request(req, model, prompt_tokens, default_max_tokens, max_price)
        ]
        if not candidates:
            raise GatewayError(
                400,
                "No active model matches this request, pricing limit, and workspace policy",
                param="model",
                code="no_eligible_model",
            )

        requested_sort = req.sort
        configured_sort = routing.get("routing_sort") or "balanced"
        strategy: Union[str, Dict[str, str]] = requested_sort or configured_sort
        if isinstance(strategy, str) and strategy not in {"balanced", "price", "throughput", "latency", "reliable"}:
            raise GatewayError(400, "sort must be balanced, price, throughput, or latency", param="sort", code="invalid_parameter")
        selection = ProviderSelection(
            sort=strategy,
            only=req.only,
            ignore=req.ignore,
            order=req.order,
            preferred_min_throughput=req.preferred_min_throughput,
            preferred_max_latency=req.preferred_max_latency,
        )
        ranked = provider_router.rank_providers(candidates, selection)
        if not ranked:
            raise GatewayError(400, "No eligible model matches the requested provider performance constraints", param="model", code="no_eligible_model")

        reasons = [f"strategy:{strategy if isinstance(strategy, str) else 'custom'}"]
        if req.tools:
            reasons.append("tool-capable")
        if req.response_format and req.response_format.type != "text":
            reasons.append("json-capable")
        if prompt_tokens >= 16_000:
            reasons.append("long-context-fit")
        if max_price:
            reasons.append("price-capped")
        if allowlists:
            reasons.append("policy-filtered")
        if any(
            provider_router.get_provider_metrics(model.provider_name, model.public_model_id).request_count
            for model in ranked
        ):
            reasons.append("traffic-calibrated")
        else:
            reasons.append("awaiting-live-observations")
        return AutoRouteDecision(
            price=ranked[0],
            strategy=strategy if isinstance(strategy, str) else "custom",
            reasons=reasons,
            eligible_models=len(ranked),
        )
