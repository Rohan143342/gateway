"""Versioned pricing, deterministic cost-bounding, and integer nano-USD settlement math."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from decimal import Decimal
from typing import List, Optional
from uuid import UUID

import tiktoken

from app.schemas.openai import ChatCompletionRequest, GatewayError, ImageContentPart, TextContentPart

NANO_PER_USD = 1_000_000_000
_TOKENIZER = None
_TOKENIZER_LOAD_FAILED = False


def _get_tokenizer():
    global _TOKENIZER, _TOKENIZER_LOAD_FAILED
    if _TOKENIZER is not None:
        return _TOKENIZER
    if _TOKENIZER_LOAD_FAILED:
        return None
    try:
        _TOKENIZER = tiktoken.get_encoding("o200k_base")
    except Exception:
        _TOKENIZER_LOAD_FAILED = True
        return None
    return _TOKENIZER


def nano_to_usd_str(nano: int) -> str:
    """Format integer nano-USD as an exact decimal USD string without float drift."""
    d = (Decimal(nano) / Decimal(NANO_PER_USD)).normalize()
    s = format(d, "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".") or "0"
    return s


def per_tok_nano_to_per_1m_usd_str(nano_per_tok: int) -> str:
    """Convert nano-USD per token to USD per 1M tokens string (e.g. 2500 -> '2.50')."""
    usd_per_1m = Decimal(nano_per_tok) / Decimal(1000)
    return f"{usd_per_1m:.4f}".rstrip("0").rstrip(".") if "." in f"{usd_per_1m:.4f}" else str(usd_per_1m)


@dataclass(frozen=True)
class ModelPrice:
    price_version_id: UUID
    version_tag: str
    created: int
    public_model_id: str
    display_name: str
    provider_name: str
    upstream_model_id: str
    litellm_model_id: str
    context_window: int
    max_input_tokens: int
    max_output_tokens: int
    long_context_threshold: Optional[int]
    input_nano_per_tok: int
    output_nano_per_tok: int
    cached_read_nano_per_tok: int
    cache_write_5m_nano_per_tok: int
    cache_write_1h_nano_per_tok: int
    long_input_nano_per_tok: Optional[int]
    long_output_nano_per_tok: Optional[int]
    long_cached_read_nano_per_tok: Optional[int]
    markup_bps: int
    supports_tools: bool
    supports_json_mode: bool
    supports_caching: bool
    supports_vision: bool = False
    supports_reasoning: bool = False
    provider_fallbacks: List[str] = field(default_factory=list)
    provider_base_url: Optional[str] = None
    api_surfaces: List[str] = field(default_factory=lambda: ["chat_completions"])


@dataclass(frozen=True)
class CostBound:
    prompt_tokens_bound: int
    effective_max_output_tokens: int
    worst_case_nano: int


@dataclass(frozen=True)
class UsageBreakdown:
    prompt_tokens: int
    cached_tokens: int = 0
    cache_write_tokens: int = 0
    completion_tokens: int = 0
    reasoning_tokens: int = 0
    cache_write_5m_tokens: int = 0
    cache_write_1h_tokens: int = 0


def _count_text_upper_bound(text: str) -> int:
    if not text:
        return 0
    byte_bound = math.ceil(len(text.encode("utf-8")) / 2)
    tok = _get_tokenizer()
    if tok is None:
        return byte_bound
    tok_count = len(tok.encode(text, disallowed_special=()))
    return max(tok_count, byte_bound)


def count_tokens_exact(text: str) -> int:
    """Count tokens using o200k_base (or conservative UTF-8 fallback offline) for disconnect billing."""
    if not text:
        return 0
    tok = _get_tokenizer()
    if tok is None:
        return max(1, math.ceil(len(text.encode("utf-8")) / 4))
    return len(tok.encode(text, disallowed_special=()))


def estimate_prompt_tokens_upper_bound(req: ChatCompletionRequest) -> int:
    """Conservatively bound total input tokens including messages, images, and tool definitions."""
    total = 8  # Conversation priming overhead
    for msg in req.messages:
        total += 8  # Role/name framing
        if msg.name:
            total += _count_text_upper_bound(msg.name)
        if isinstance(msg.content, str):
            total += _count_text_upper_bound(msg.content)
        elif isinstance(msg.content, list):
            for part in msg.content:
                if isinstance(part, TextContentPart):
                    total += _count_text_upper_bound(part.text)
                elif isinstance(part, ImageContentPart):
                    total += 85 if part.image_url.detail == "low" else 2048
        if msg.tool_calls:
            for tc in msg.tool_calls:
                total += 16 + _count_text_upper_bound(tc.function.name) + _count_text_upper_bound(tc.function.arguments)

    if req.tools:
        tools_json = json.dumps([t.model_dump(exclude_none=True) for t in req.tools], separators=(",", ":"))
        total += _count_text_upper_bound(tools_json) + 16

    if req.response_format and req.response_format.json_schema:
        schema_json = json.dumps(req.response_format.json_schema.model_dump(by_alias=True, exclude_none=True))
        total += _count_text_upper_bound(schema_json) + 16

    return total


def _apply_markup_ceil(base_nano: int, markup_bps: int) -> int:
    if base_nano <= 0:
        return 0
    return ((base_nano * (10_000 + markup_bps)) + 9_999) // 10_000


def bound_request_cost(
    req: ChatCompletionRequest,
    price: ModelPrice,
    default_max_tokens: int,
) -> CostBound:
    """Validate capability/context constraints and compute worst-case hold in nano-USD."""
    if req.tools and not price.supports_tools:
        raise GatewayError(
            status_code=400,
            message=f"Model '{price.public_model_id}' does not support tool calling",
            param="tools",
            code="unsupported_parameter",
        )
    if req.response_format and req.response_format.type != "text" and not price.supports_json_mode:
        raise GatewayError(
            status_code=400,
            message=f"Model '{price.public_model_id}' does not support structured JSON output",
            param="response_format",
            code="unsupported_parameter",
        )

    requested_max = req.max_completion_tokens if req.max_completion_tokens is not None else req.max_tokens
    if requested_max is None:
        effective_max_output = min(default_max_tokens, price.max_output_tokens)
    else:
        if requested_max > price.max_output_tokens:
            raise GatewayError(
                status_code=400,
                message=(
                    f"Requested max_tokens ({requested_max}) exceeds model limit "
                    f"({price.max_output_tokens}) for '{price.public_model_id}'"
                ),
                param="max_tokens",
                code="context_length_exceeded",
            )
        effective_max_output = requested_max

    prompt_bound = estimate_prompt_tokens_upper_bound(req)
    if any(
        isinstance(part, ImageContentPart)
        for message in req.messages
        if isinstance(message.content, list)
        for part in message.content
    ):
        prompt_bound = max(
            prompt_bound,
            min(price.max_input_tokens, price.context_window - effective_max_output),
        )
    if (
        prompt_bound > price.max_input_tokens
        or prompt_bound + effective_max_output > price.context_window
    ):
        raise GatewayError(
            status_code=400,
            message=(
                f"Estimated prompt tokens ({prompt_bound}) + max output ({effective_max_output}) "
                f"exceeds context window ({price.context_window}) for '{price.public_model_id}'"
            ),
            param="messages",
            code="context_length_exceeded",
        )

    is_long = price.long_context_threshold is not None and prompt_bound > price.long_context_threshold
    in_rate = price.long_input_nano_per_tok if (is_long and price.long_input_nano_per_tok is not None) else price.input_nano_per_tok
    out_rate = price.long_output_nano_per_tok if (is_long and price.long_output_nano_per_tok is not None) else price.output_nano_per_tok

    max_input_rate = max(
        in_rate,
        (
            price.long_cached_read_nano_per_tok
            if is_long and price.long_cached_read_nano_per_tok is not None
            else price.cached_read_nano_per_tok
        ),
        price.cache_write_5m_nano_per_tok or in_rate,
        price.cache_write_1h_nano_per_tok or in_rate,
    )
    worst_base = (prompt_bound * max_input_rate) + (effective_max_output * req.n * out_rate)
    worst_nano = _apply_markup_ceil(worst_base, price.markup_bps)
    return CostBound(
        prompt_tokens_bound=prompt_bound,
        effective_max_output_tokens=effective_max_output,
        worst_case_nano=worst_nano,
    )


def calculate_settlement_cost(usage: UsageBreakdown, price: ModelPrice) -> int:
    """Compute final billable nano-USD from actual token usage, cached tokens, and long-context tier."""
    prompt_tokens = max(0, usage.prompt_tokens)
    cached_tokens = min(max(0, usage.cached_tokens), prompt_tokens)
    write_budget = prompt_tokens - cached_tokens
    write_1h_tokens = min(max(0, usage.cache_write_1h_tokens), write_budget)
    write_budget -= write_1h_tokens
    write_5m_tokens = min(max(0, usage.cache_write_5m_tokens), write_budget)
    write_budget -= write_5m_tokens
    known_write_tokens = max(0, usage.cache_write_1h_tokens) + max(0, usage.cache_write_5m_tokens)
    unclassified_write_tokens = min(
        max(0, usage.cache_write_tokens - known_write_tokens),
        write_budget,
    )
    cache_write_tokens = write_1h_tokens + write_5m_tokens + unclassified_write_tokens
    if unclassified_write_tokens > 0:
        non_cached_input = 0
    else:
        non_cached_input = prompt_tokens - cached_tokens - cache_write_tokens
    completion_tokens = max(0, usage.completion_tokens)

    is_long = price.long_context_threshold is not None and prompt_tokens > price.long_context_threshold
    in_rate = price.long_input_nano_per_tok if (is_long and price.long_input_nano_per_tok is not None) else price.input_nano_per_tok
    out_rate = price.long_output_nano_per_tok if (is_long and price.long_output_nano_per_tok is not None) else price.output_nano_per_tok
    cached_rate = (
        price.long_cached_read_nano_per_tok
        if (is_long and price.long_cached_read_nano_per_tok is not None)
        else price.cached_read_nano_per_tok
    )
    write_5m_rate = price.cache_write_5m_nano_per_tok or in_rate
    write_1h_rate = price.cache_write_1h_nano_per_tok or in_rate
    unclassified_write_rate = max(write_5m_rate, write_1h_rate)

    base_nano = (
        (non_cached_input * in_rate)
        + (cached_tokens * cached_rate)
        + (write_5m_tokens * write_5m_rate)
        + (write_1h_tokens * write_1h_rate)
        + (unclassified_write_tokens * unclassified_write_rate)
        + (completion_tokens * out_rate)
    )
    return _apply_markup_ceil(base_nano, price.markup_bps)
