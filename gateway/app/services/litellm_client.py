"""Async HTTP client to private LiteLLM proxy with safe stream disconnect accounting."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Dict, List, Optional

import httpx

from app.schemas.openai import ChatCompletionRequest, GatewayError
from app.services.pricing import ModelPrice, UsageBreakdown, count_tokens_exact


@dataclass
class StreamMetrics:
    started_at: float = field(default_factory=time.monotonic)
    ttft_ms: Optional[int] = None
    emitted_chunks: List[str] = field(default_factory=list)
    has_output: bool = False
    usage: Optional[UsageBreakdown] = None
    status_code: int = 200
    error_code: Optional[str] = None
    client_disconnected: bool = False

    def extract_usage_or_fallback(
        self,
        prompt_tokens_bound: int,
        completion_tokens_bound: Optional[int] = None,
    ) -> UsageBreakdown:
        if self.usage is not None:
            return self.usage
        fallback_completion = (
            min(
                count_tokens_exact("".join(self.emitted_chunks)),
                completion_tokens_bound,
            )
            if self.has_output and completion_tokens_bound is not None
            else count_tokens_exact("".join(self.emitted_chunks)) if self.has_output else 0
        )
        return UsageBreakdown(
            prompt_tokens=prompt_tokens_bound,
            completion_tokens=fallback_completion,
        )


def parse_usage_dict(raw_usage: Optional[Dict[str, Any]]) -> Optional[UsageBreakdown]:
    """Parse OpenAI/LiteLLM usage dict including prompt_tokens_details and completion_tokens_details."""
    if not raw_usage or not isinstance(raw_usage, dict):
        return None

    def usage_count(value: Any, default: Optional[int] = None) -> Optional[int]:
        if value is None:
            return default
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            return None
        return value

    prompt_tokens = usage_count(raw_usage.get("prompt_tokens"))
    completion_tokens = usage_count(raw_usage.get("completion_tokens"))
    prompt_details = raw_usage.get("prompt_tokens_details") or {}
    completion_details = raw_usage.get("completion_tokens_details") or {}
    cache_creation = raw_usage.get("cache_creation") or {}
    if (
        not isinstance(prompt_details, dict)
        or not isinstance(completion_details, dict)
        or not isinstance(cache_creation, dict)
    ):
        return None
    cached_tokens = usage_count(prompt_details.get("cached_tokens"), 0)
    cache_write_5m_raw = raw_usage.get(
        "cache_creation_input_tokens_5m",
        prompt_details.get("cache_write_5m_tokens", cache_creation.get("ephemeral_5m_input_tokens")),
    )
    cache_write_1h_raw = raw_usage.get(
        "cache_creation_input_tokens_1h",
        prompt_details.get("cache_write_1h_tokens", cache_creation.get("ephemeral_1h_input_tokens")),
    )
    cache_write_5m = usage_count(cache_write_5m_raw, 0)
    cache_write_1h = usage_count(cache_write_1h_raw, 0)
    raw_cache_write_total = raw_usage.get(
        "cache_creation_input_tokens",
        prompt_details.get("cache_creation_tokens"),
    )
    cache_write_total = (
        usage_count(raw_cache_write_total)
        if raw_cache_write_total is not None
        else cache_write_5m + cache_write_1h
    )
    reasoning_tokens = usage_count(completion_details.get("reasoning_tokens"), 0)
    if any(
        value is None
        for value in (
            prompt_tokens, completion_tokens, cached_tokens, cache_write_5m,
            cache_write_1h, cache_write_total, reasoning_tokens,
        )
    ):
        return None
    explicit_write_tokens = cache_write_5m + cache_write_1h
    if cache_write_total < explicit_write_tokens:
        return None
    cache_write_tokens = max(cache_write_total, explicit_write_tokens)
    return UsageBreakdown(
        prompt_tokens=prompt_tokens,
        cached_tokens=cached_tokens,
        cache_write_tokens=cache_write_tokens,
        completion_tokens=completion_tokens,
        reasoning_tokens=reasoning_tokens,
        cache_write_5m_tokens=cache_write_5m,
        cache_write_1h_tokens=cache_write_1h,
    )


_PROVIDER_ROUTING_FIELDS = {
    "sort",
    "only",
    "ignore",
    "order",
    "max_price",
    "preferred_min_throughput",
    "preferred_max_latency",
}

def build_upstream_payload(
    req: ChatCompletionRequest,
    price: ModelPrice,
    effective_max_output_tokens: int,
) -> Dict[str, Any]:
    """Serialize strictly allowlisted OpenAI fields for LiteLLM proxy."""
    payload = req.model_dump(by_alias=True, exclude_none=True, exclude=_PROVIDER_ROUTING_FIELDS)
    # Always override model with resolved upstream deployment and enforce output token bound
    payload["model"] = price.litellm_model_id
    if "max_completion_tokens" in payload:
        payload["max_completion_tokens"] = effective_max_output_tokens
    else:
        payload["max_tokens"] = effective_max_output_tokens

    if req.stream:
        payload["stream_options"] = {"include_usage": True}
    return payload


def _collect_delta_text(chunk_obj: Dict[str, Any], metrics: StreamMetrics) -> None:
    choices = chunk_obj.get("choices") or []
    for choice in choices:
        delta = choice.get("delta") or {}
        for field_name in ("content", "reasoning_content"):
            val = delta.get(field_name)
            if isinstance(val, str) and val:
                metrics.emitted_chunks.append(val)
                metrics.has_output = True
        tool_calls = delta.get("tool_calls") or []
        for tc in tool_calls:
            fn = tc.get("function") or {}
            for k in ("name", "arguments"):
                v = fn.get(k)
                if isinstance(v, str) and v:
                    metrics.emitted_chunks.append(v)
                    metrics.has_output = True


class LiteLLMClient:
    """Thin async client for the private LiteLLM proxy."""

    def __init__(self, http_client: httpx.AsyncClient, base_url: str, master_key: str) -> None:
        self.http = http_client
        self.base_url = base_url.rstrip("/")
        self.master_key = master_key

    def _headers(self, request_id: str, provider_api_key: Optional[str] = None) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {provider_api_key or self.master_key}",
            "Content-Type": "application/json",
            "X-Request-ID": request_id,
        }

    async def complete(
        self,
        request_id: str,
        payload: Dict[str, Any],
        public_model_id: str,
        timeout_seconds: float,
        provider_base_url: Optional[str] = None,
        provider_api_key: Optional[str] = None,
    ) -> tuple[Dict[str, Any], UsageBreakdown, int]:
        started = time.monotonic()
        base = (provider_base_url or self.base_url).rstrip("/")
        try:
            resp = await self.http.post(
                f"{base}/v1/chat/completions",
                headers=self._headers(request_id, provider_api_key),
                json=payload,
                timeout=timeout_seconds,
            )
        except httpx.TimeoutException as exc:
            raise GatewayError(
                status_code=504,
                message="Upstream model provider timed out",
                error_type="api_error",
                code="upstream_timeout",
            ) from exc
        except httpx.HTTPError as exc:
            raise GatewayError(
                status_code=502,
                message="Upstream model provider connection error",
                error_type="api_error",
                code="upstream_connection_error",
            ) from exc

        latency_ms = int((time.monotonic() - started) * 1000)
        if resp.status_code >= 400:
            code = f"upstream_{resp.status_code}"
            msg = "Upstream model provider error"
            try:
                err_body = resp.json()
                if isinstance(err_body, dict) and isinstance(err_body.get("error"), dict):
                    msg = str(err_body["error"].get("message") or msg)
            except ValueError:
                pass
            mapped_status = 502 if resp.status_code >= 500 else resp.status_code
            raise GatewayError(
                status_code=mapped_status,
                message=msg,
                error_type="api_error" if mapped_status >= 500 else "invalid_request_error",
                code=code,
            )

        data = resp.json()
        data["model"] = public_model_id
        usage = parse_usage_dict(data.get("usage"))
        if usage is None:
            raise GatewayError(
                status_code=502,
                message="Upstream model response did not include valid token usage",
                error_type="api_error",
                code="upstream_usage_missing",
            )
        return data, usage, latency_ms

    async def stream_events(
        self,
        request_id: str,
        payload: Dict[str, Any],
        public_model_id: str,
        timeout_seconds: float,
        metrics: StreamMetrics,
        provider_base_url: Optional[str] = None,
        provider_api_key: Optional[str] = None,
    ) -> AsyncIterator[bytes]:
        """Stream SSE events from LiteLLM, normalizing model ID and tracking emitted tokens."""
        try:
            base = (provider_base_url or self.base_url).rstrip("/")
            async with self.http.stream(
                "POST",
                f"{base}/v1/chat/completions",
                headers=self._headers(request_id, provider_api_key),
                json=payload,
                timeout=timeout_seconds,
            ) as resp:
                if resp.status_code >= 400:
                    body = await resp.aread()
                    metrics.status_code = 502 if resp.status_code >= 500 else resp.status_code
                    metrics.error_code = f"upstream_{resp.status_code}"
                    msg = "Upstream model provider error"
                    try:
                        parsed = json.loads(body)
                        if isinstance(parsed, dict) and isinstance(parsed.get("error"), dict):
                            msg = str(parsed["error"].get("message") or msg)
                    except ValueError:
                        pass
                    raise GatewayError(
                        status_code=metrics.status_code,
                        message=msg,
                        error_type="api_error" if metrics.status_code >= 500 else "invalid_request_error",
                        code=metrics.error_code,
                    )

                async for raw_line in resp.aiter_lines():
                    line = raw_line.strip()
                    if not line:
                        continue
                    if line.startswith("data: "):
                        data_str = line[6:]
                        if data_str == "[DONE]":
                            yield b"data: [DONE]\n\n"
                            break
                        try:
                            chunk_obj = json.loads(data_str)
                        except ValueError:
                            yield (line + "\n\n").encode("utf-8")
                            continue

                        chunk_obj["model"] = public_model_id
                        if metrics.ttft_ms is None and chunk_obj.get("choices"):
                            metrics.ttft_ms = int((time.monotonic() - metrics.started_at) * 1000)

                        _collect_delta_text(chunk_obj, metrics)
                        parsed_usage = parse_usage_dict(chunk_obj.get("usage"))
                        if parsed_usage is not None:
                            metrics.usage = parsed_usage

                        yield f"data: {json.dumps(chunk_obj, separators=(',', ':'))}\n\n".encode("utf-8")
        except httpx.TimeoutException as exc:
            metrics.status_code = 504
            metrics.error_code = "upstream_timeout"
            raise GatewayError(
                status_code=504,
                message="Upstream model provider timed out",
                error_type="api_error",
                code="upstream_timeout",
            ) from exc
        except httpx.HTTPError as exc:
            metrics.status_code = 502
            metrics.error_code = "upstream_connection_error"
            raise GatewayError(
                status_code=502,
                message="Upstream model provider connection error",
                error_type="api_error",
                code="upstream_connection_error",
            ) from exc
