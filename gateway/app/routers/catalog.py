"""Admin-only ingestion and review of discovered provider model metadata."""

from __future__ import annotations

import json
import math
from datetime import datetime
from typing import Annotated, Any, Dict, List, Literal, Optional
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.deps import get_store, require_admin_token
from app.schemas.openai import ModelPricingSummary
from app.services.pricing import per_tok_nano_to_per_1m_usd_str

ProviderName = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[a-z0-9][a-z0-9_-]*$")]
ApiSurface = Literal[
    "chat_completions",
    "text_completions",
    "responses",
    "embeddings",
    "image_generation",
    "image_edit",
    "audio_transcription",
    "audio_speech",
    "video",
    "realtime",
    "moderation",
    "rerank",
    "decisions",
    "evaluation",
    "guardrail",
    "other",
]
ReviewStatus = Literal["discovered", "in_review", "rejected"]
CatalogAvailability = Literal["available", "verification_pending"]

router = APIRouter(prefix="/v1/admin/model-catalog", tags=["model-catalog"])
public_router = APIRouter(prefix="/v1", tags=["model-catalog"])


class ModelDiscovery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider_name: ProviderName
    upstream_model_id: str = Field(min_length=1, max_length=256)
    litellm_model_id: str = Field(min_length=1, max_length=256)
    api_surface: ApiSurface
    display_name: str = Field(min_length=1, max_length=256)
    catalog_source_url: str = Field(min_length=9, max_length=2048)
    pricing_source_url: Optional[str] = Field(default=None, max_length=2048)
    terms_source_url: Optional[str] = Field(default=None, max_length=2048)
    capabilities: Dict[str, Any] = Field(default_factory=dict)
    registry_pricing: Dict[str, Any] = Field(default_factory=dict)
    registry_version: Optional[str] = Field(default=None, max_length=32)

    @field_validator("catalog_source_url", "pricing_source_url", "terms_source_url")
    @classmethod
    def require_https_sources(cls, value: Optional[str]) -> Optional[str]:
        if value is not None:
            parsed = urlparse(value)
            if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
                raise ValueError("Catalog source URLs must be valid HTTPS URLs")
        return value

    @field_validator("capabilities")
    @classmethod
    def bound_capabilities(cls, value: Dict[str, Any]) -> Dict[str, Any]:
        try:
            encoded = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        except (TypeError, ValueError) as exc:
            raise ValueError("Capabilities must be finite JSON data") from exc
        if len(encoded.encode("utf-8")) > 4096:
            raise ValueError("Capabilities exceed the 4096-byte limit")
        return value

    @field_validator("registry_pricing")
    @classmethod
    def validate_registry_pricing(cls, value: Dict[str, Any]) -> Dict[str, Any]:
        if any(
            not isinstance(rate, (int, float))
            or isinstance(rate, bool)
            or not math.isfinite(float(rate))
            or rate < 0
            for rate in value.values()
        ):
            raise ValueError("Registry prices must be finite non-negative USD rates")
        return value


class ModelDiscoveryBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    models: List[ModelDiscovery] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def reject_duplicate_models(self) -> "ModelDiscoveryBatch":
        keys = [
            (model.provider_name, model.litellm_model_id, model.api_surface)
            for model in self.models
        ]
        if len(set(keys)) != len(keys):
            raise ValueError("A discovery batch cannot contain duplicate LiteLLM model/surface entries")
        return self


class ModelDiscoveryReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider_name: ProviderName
    litellm_model_id: str = Field(min_length=1, max_length=256)
    api_surface: ApiSurface
    review_status: Literal["in_review", "rejected"]
    review_notes: str = Field(min_length=1, max_length=2000)


class ModelDiscoveryListItem(ModelDiscovery):
    review_status: ReviewStatus
    review_notes: Optional[str] = None
    first_seen_at: datetime
    last_seen_at: datetime
    reviewed_at: Optional[datetime] = None


class PublicCatalogEntry(BaseModel):
    id: str
    display_name: str
    provider: str
    api_surface: ApiSurface
    availability: CatalogAvailability
    pricing: Optional[ModelPricingSummary] = None
    catalog_source_url: Optional[str] = None
    capabilities: Optional[Dict[str, Any]] = None
    registry_pricing: Dict[str, Any] = Field(default_factory=dict)
    pricing_source_url: Optional[str] = None


class PublicCatalogResponse(BaseModel):
    data: List[PublicCatalogEntry]
    available_count: int
    verification_pending_count: int
    total_discovered_count: int
    limit: int
    offset: int


def _pricing_summary(model) -> ModelPricingSummary:
    return ModelPricingSummary(
        price_version=model.version_tag,
        provider=model.provider_name,
        context_window=model.context_window,
        max_output_tokens=model.max_output_tokens,
        long_context_threshold=model.long_context_threshold,
        input_usd_per_1m=per_tok_nano_to_per_1m_usd_str(model.input_nano_per_tok),
        output_usd_per_1m=per_tok_nano_to_per_1m_usd_str(model.output_nano_per_tok),
        cached_read_usd_per_1m=per_tok_nano_to_per_1m_usd_str(model.cached_read_nano_per_tok),
        cache_write_5m_usd_per_1m=(
            per_tok_nano_to_per_1m_usd_str(model.cache_write_5m_nano_per_tok)
            if model.cache_write_5m_nano_per_tok
            else None
        ),
        cache_write_1h_usd_per_1m=(
            per_tok_nano_to_per_1m_usd_str(model.cache_write_1h_nano_per_tok)
            if model.cache_write_1h_nano_per_tok
            else None
        ),
        long_input_usd_per_1m=(
            per_tok_nano_to_per_1m_usd_str(model.long_input_nano_per_tok)
            if model.long_input_nano_per_tok is not None
            else None
        ),
        long_output_usd_per_1m=(
            per_tok_nano_to_per_1m_usd_str(model.long_output_nano_per_tok)
            if model.long_output_nano_per_tok is not None
            else None
        ),
        long_cached_read_usd_per_1m=(
            per_tok_nano_to_per_1m_usd_str(model.long_cached_read_nano_per_tok)
            if model.long_cached_read_nano_per_tok is not None
            else None
        ),
        markup_bps=model.markup_bps,
        supports_tools=model.supports_tools,
        supports_json_mode=model.supports_json_mode,
        supports_caching=model.supports_caching,
        supports_vision=model.supports_vision,
        supports_reasoning=model.supports_reasoning,
    )


@public_router.get("/catalog", response_model=PublicCatalogResponse)
async def list_public_model_catalog(
    limit: int = Query(default=2000, ge=1, le=2000),
    offset: int = Query(default=0, ge=0),
    store=Depends(get_store),
) -> PublicCatalogResponse:
    active_models = await store.list_active_models()
    active_keys = {(model.provider_name, model.upstream_model_id) for model in active_models}
    entries = [
        PublicCatalogEntry(
            id=model.public_model_id,
            display_name=model.display_name,
            provider=model.provider_name,
            api_surface="chat_completions",
            availability="available",
            pricing=_pricing_summary(model),
        )
        for model in active_models
    ]

    discoveries = await store.list_public_model_discoveries(limit=limit, offset=offset)
    for model in discoveries:
        if (model["provider_name"], model["upstream_model_id"]) in active_keys:
            continue
        entries.append(
            PublicCatalogEntry(
                id=model["litellm_model_id"],
                display_name=model["display_name"],
                provider=model["provider_name"],
                api_surface=model["api_surface"],
                availability="verification_pending",
                catalog_source_url=model["catalog_source_url"],
                capabilities=model.get("capabilities") or {},
                registry_pricing=model.get("registry_pricing") or {},
                pricing_source_url=model.get("pricing_source_url"),
            )
        )

    pending_count = await store.count_public_model_discoveries()
    return PublicCatalogResponse(
        data=entries,
        available_count=len(active_models),
        verification_pending_count=pending_count,
        total_discovered_count=pending_count,
        limit=limit,
        offset=offset,
    )


@router.post("/discoveries", dependencies=[Depends(require_admin_token)])
async def ingest_model_discoveries(
    body: ModelDiscoveryBatch,
    store=Depends(get_store),
) -> Dict[str, int]:
    result = await store.record_model_discoveries(
        [model.model_dump() for model in body.models]
    )
    if isinstance(result, dict):
        return {
            "recorded": int(result.get("recorded", 0)),
            "activated": int(result.get("activated", 0)),
        }
    return {"recorded": result, "calibrated": 0, "activated": 0}


@router.get("/discoveries", dependencies=[Depends(require_admin_token)])
async def list_model_discoveries(
    provider_name: Optional[ProviderName] = None,
    api_surface: Optional[ApiSurface] = None,
    review_status: Optional[ReviewStatus] = None,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    store=Depends(get_store),
) -> List[ModelDiscoveryListItem]:
    rows = await store.list_model_discoveries(
        provider_name=provider_name,
        api_surface=api_surface,
        review_status=review_status,
        limit=limit,
        offset=offset,
    )
    return [ModelDiscoveryListItem(**row) for row in rows]


@router.post("/review", dependencies=[Depends(require_admin_token)])
async def review_model_discovery(
    body: ModelDiscoveryReviewRequest,
    store=Depends(get_store),
) -> Dict[str, str]:
    updated = await store.review_model_discovery(
        provider_name=body.provider_name,
        litellm_model_id=body.litellm_model_id,
        api_surface=body.api_surface,
        review_status=body.review_status,
        review_notes=body.review_notes,
    )
    return {
        "provider_name": updated["provider_name"],
        "upstream_model_id": updated["upstream_model_id"],
        "litellm_model_id": updated["litellm_model_id"],
        "api_surface": updated["api_surface"],
        "review_status": updated["review_status"],
    }
