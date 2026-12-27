"""Convert the pinned LiteLLM registry into unapproved discovery candidates."""

from __future__ import annotations

import re
import math
from typing import Any, Dict, Iterable, List

API_SURFACES = {
    "chat": "chat_completions",
    "completion": "text_completions",
    "text_completion": "text_completions",
    "responses": "responses",
    "embedding": "embeddings",
    "image_generation": "image_generation",
    "image_edit": "image_edit",
    "audio_transcription": "audio_transcription",
    "transcription": "audio_transcription",
    "audio_speech": "audio_speech",
    "speech": "audio_speech",
    "video_generation": "video",
    "realtime": "realtime",
    "moderation": "moderation",
    "rerank": "rerank",
    "decisions": "decisions",
    "evaluation": "evaluation",
    "guardrail": "guardrail",
}

DISCOVERY_CAPABILITY_KEYS = (
    "mode",
    "max_input_tokens",
    "max_output_tokens",
    "max_tokens",
    "max_images_per_prompt",
    "max_audio_length_seconds",
    "supported_endpoints",
    "supported_modalities",
    "supported_output_modalities",
    "supports_function_calling",
    "supports_parallel_function_calling",
    "supports_vision",
    "supports_audio_input",
    "supports_audio_output",
    "supports_prompt_caching",
    "supports_reasoning",
    "supports_response_schema",
    "supports_json_mode",
    "supports_assistant_prefill",
    "supports_system_message",
    "supports_tool_choice",
    "supports_native_streaming",
    "supports_streaming",
    "deprecation_date",
    "successor_model",
    "alias_of",
)

REGISTRY_PRICE_KEYS = (
    "input_cost_per_token",
    "output_cost_per_token",
    "cache_read_input_token_cost",
    "cache_creation_input_token_cost",
    "cache_creation_input_token_cost_above_1hr",
    "input_cost_per_token_above_200k_tokens",
    "output_cost_per_token_above_200k_tokens",
    "input_cost_per_token_above_272k_tokens",
    "output_cost_per_token_above_272k_tokens",
)

PROVIDER_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


def litellm_registry_source(version: str) -> str:
    return (
        "https://github.com/BerriAI/litellm/blob/"
        f"v{version}/model_prices_and_context_window.json"
    )


def build_discovery_candidates(registry: Dict[str, Any], version: str) -> List[Dict[str, Any]]:
    """Return every identifiable registry model without importing its rates."""
    if not isinstance(registry, dict):
        raise ValueError("LiteLLM registry must be a JSON object")

    source_url = litellm_registry_source(version)
    candidates: List[Dict[str, Any]] = []
    for model_id, metadata in registry.items():
        if not isinstance(model_id, str) or not isinstance(metadata, dict):
            continue

        provider = metadata.get("litellm_provider")
        capability_metadata = metadata
        if not isinstance(provider, str) or not PROVIDER_NAME.fullmatch(provider):
            alias_of = metadata.get("alias_of")
            if not isinstance(alias_of, str):
                continue
            alias_target = registry.get(alias_of)
            target_provider = (
                alias_target.get("litellm_provider")
                if isinstance(alias_target, dict)
                else None
            )
            prefix = model_id.split("/", 1)[0] if "/" in model_id else ""
            provider = prefix if PROVIDER_NAME.fullmatch(prefix) else target_provider
            if not isinstance(provider, str) or not PROVIDER_NAME.fullmatch(provider):
                provider = "unclassified"
            if isinstance(alias_target, dict):
                capability_metadata = {**alias_target, "alias_of": alias_of}

        mode = capability_metadata.get("mode")
        if not isinstance(mode, str):
            mode = ""
        api_surface = API_SURFACES.get(mode, "other")
        prefix = f"{provider}/"
        upstream_model_id = model_id[len(prefix) :] if model_id.startswith(prefix) else model_id
        capabilities = {
            key: capability_metadata[key]
            for key in DISCOVERY_CAPABILITY_KEYS
            if key in capability_metadata
        }
        registry_pricing = {
            key: capability_metadata[key]
            for key in REGISTRY_PRICE_KEYS
            if isinstance(capability_metadata.get(key), (int, float))
            and not isinstance(capability_metadata.get(key), bool)
            and math.isfinite(float(capability_metadata[key]))
            and capability_metadata[key] >= 0
        }
        # Registry pricing is reference-only discovery metadata. Keep it
        # separate from a provider's approved public pricing source.
        pricing_source_url = None
        candidates.append(
            {
                "provider_name": provider,
                "upstream_model_id": upstream_model_id,
                "litellm_model_id": model_id,
                "api_surface": api_surface,
                "display_name": model_id,
                "catalog_source_url": source_url,
                "pricing_source_url": pricing_source_url,
                "terms_source_url": None,
                "capabilities": capabilities,
                "registry_pricing": registry_pricing,
                "registry_version": version,
            }
        )

    candidates.sort(
        key=lambda item: (
            item["provider_name"],
            item["api_surface"],
            item["litellm_model_id"],
        )
    )
    return candidates


def chunked(items: List[Dict[str, Any]], size: int) -> Iterable[List[Dict[str, Any]]]:
    if size < 1:
        raise ValueError("Chunk size must be positive")
    for offset in range(0, len(items), size):
        yield items[offset : offset + size]
