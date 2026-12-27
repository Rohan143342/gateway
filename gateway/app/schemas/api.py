"""Schemas for balance, usage, and API key management endpoints."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field


class KeySpendSummary(BaseModel):
    key_id: UUID
    key_prefix: str
    name: str
    spend_limit_nano: Optional[int]
    spent_nano: int
    remaining_nano: Optional[int]


class BalanceResponse(BaseModel):
    currency: str = "USD"
    available_nano: int
    held_nano: int
    deficit_nano: int
    available_usd: str
    held_usd: str
    key: Optional[KeySpendSummary] = None


class UsageModelBreakdown(BaseModel):
    public_model_id: str
    request_count: int
    prompt_tokens: int
    cached_tokens: int
    completion_tokens: int
    cost_nano: int
    cost_usd: str


class UsageLogItem(BaseModel):
    request_id: UUID
    public_model_id: str
    provider_name: str
    status_code: int
    is_streaming: bool
    client_disconnected: bool
    prompt_tokens: int
    cached_tokens: int
    completion_tokens: int
    reasoning_tokens: int
    cost_nano: int
    cost_usd: str
    latency_ms: int
    created_at: datetime


class UsageResponse(BaseModel):
    from_utc: datetime
    to_utc: datetime
    total_requests: int
    total_prompt_tokens: int
    total_cached_tokens: int
    total_completion_tokens: int
    total_cost_nano: int
    total_cost_usd: str
    by_model: List[UsageModelBreakdown]
    recent_requests: List[UsageLogItem]


class CreateUserRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str
    password: str = Field(min_length=10, max_length=128)
    initial_credit_nano: int = Field(default=0, ge=0)
    country_code: Optional[str] = Field(default=None, min_length=2, max_length=2)


class CreateUserResponse(BaseModel):
    user_id: UUID
    email: str
    available_nano: int


class CreateApiKeyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user_id: UUID
    name: str = Field(min_length=1, max_length=80)
    spend_limit_nano: Optional[int] = Field(default=None, ge=0)
    credit_limit_nano: Optional[int] = Field(default=None, ge=0)
    rpm_limit: Optional[int] = Field(default=None, ge=1, le=100_000)
    tpm_limit: Optional[int] = Field(default=None, ge=1, le=100_000_000)
    max_concurrent: Optional[int] = Field(default=None, ge=1, le=1000)
    expires_at: Optional[datetime] = None


class CreateApiKeyResponse(BaseModel):
    key_id: UUID
    user_id: UUID
    name: str
    key_prefix: str
    api_key: str  # Returned exactly once on creation; never stored in plaintext
    spend_limit_nano: Optional[int]
    credit_limit_nano: Optional[int]
    rpm_limit: int
    tpm_limit: int
    max_concurrent: int


class ApiKeyListItem(BaseModel):
    key_id: UUID
    name: str
    key_prefix: str
    spend_limit_nano: Optional[int]
    credit_limit_nano: Optional[int]
    spent_nano: int
    rpm_limit: int
    tpm_limit: int
    max_concurrent: int
    expires_at: Optional[datetime]
    revoked_at: Optional[datetime]
    last_used_at: Optional[datetime]
    created_at: datetime
    allowed_models: List[str] = Field(default_factory=list)


class CreditCapRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    credit_limit_nano: int = Field(ge=0)


class CreditCapResponse(BaseModel):
    key_id: UUID
    credit_limit_nano: int
    spent_nano: int
    remaining_nano: Optional[int]


class CreateManagementKeyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user_id: UUID
    name: str = Field(min_length=1, max_length=80)
    rate_limit_daily: Optional[int] = Field(default=None, ge=1)
    expires_at: Optional[datetime] = None


class CreateManagementKeyResponse(BaseModel):
    key_id: UUID
    user_id: UUID
    name: str
    key_prefix: str
    management_key: str  # Returned exactly once on creation; never stored in plaintext
    rate_limit_daily: int
    expires_at: Optional[datetime] = None


class ManagementKeyListItem(BaseModel):
    key_id: UUID
    user_id: UUID
    name: str
    key_prefix: str
    rate_limit_daily: int
    expires_at: Optional[datetime]
    revoked_at: Optional[datetime]
    last_used_at: Optional[datetime]
    created_at: datetime


class BatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    input_file_id: UUID
    endpoint: str = Field(default="/v1/chat/completions")
    completion_window: str = Field(default="24h")
    metadata: Optional[Dict[str, Any]] = None


class BatchObject(BaseModel):
    id: UUID
    object: str = "batch"
    endpoint: str
    input_file_id: UUID
    completion_window: str
    status: str
    created_at: datetime
    completed_at: Optional[datetime] = None
    request_counts: Dict[str, int]
    output_file_id: Optional[UUID] = None
    errors: Optional[Dict[str, Any]] = None
    metadata: Optional[Dict[str, Any]] = None


class BatchListResponse(BaseModel):
    object: str = "list"
    data: List[BatchObject]
    first_id: Optional[UUID] = None
    last_id: Optional[UUID] = None
    has_more: bool = False


class FileCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    filename: str
    purpose: str = Field(default="batch")
    content: str


class FileObject(BaseModel):
    id: UUID
    object: str = "file"
    bytes: int
    filename: str
    purpose: str
    created_at: datetime


class FileListResponse(BaseModel):
    object: str = "list"
    data: List[FileObject]
class PresetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=128)
    model: str = Field(min_length=1, max_length=128)
    system_prompt: Optional[str] = Field(default=None, max_length=4096)
    parameters: Dict[str, Any] = Field(default_factory=dict)


class PresetUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: Optional[str] = Field(default=None, min_length=1, max_length=128)
    system_prompt: Optional[str] = Field(default=None, max_length=4096)
    parameters: Optional[Dict[str, Any]] = None


class PresetResponse(BaseModel):
    id: str
    name: str
    model: str
    system_prompt: Optional[str] = None
    parameters: Dict[str, Any] = Field(default_factory=dict)
    workspace_id: Optional[UUID] = None
    created_at: datetime
    updated_at: datetime


class PresetList(BaseModel):
    object: str = "list"
    data: List[PresetResponse]


class ProviderUsageBreakdown(BaseModel):
    provider_name: str
    request_count: int
    prompt_tokens: int
    cached_tokens: int
    completion_tokens: int
    cost_nano: int
    cost_usd: str


class UsageByProviderResponse(BaseModel):
    from_utc: datetime
    to_utc: datetime
    total_requests: int
    total_prompt_tokens: int
    total_cached_tokens: int
    total_completion_tokens: int
    total_cost_nano: int
    total_cost_usd: str
    by_provider: List[ProviderUsageBreakdown]


class SpendResponse(BaseModel):
    from_utc: datetime
    to_utc: datetime
    total_requests: int
    total_spend_nano: int
    total_spend_usd: str


class UsageWebhookRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str
    secret: Optional[str] = Field(default=None, max_length=256)
    threshold_nano: int = Field(ge=0)


class UsageWebhookResponse(BaseModel):
    id: UUID
    url: str
    secret: Optional[str] = None
    threshold_nano: int
    fired: bool = False
    fired_at: Optional[datetime] = None
    fires: int = 0
    created_at: datetime


class UsageWebhookList(BaseModel):
    object: str = "list"
    data: List[UsageWebhookResponse]


class UsageWebhookEvent(BaseModel):
    event_id: str
    webhook_id: UUID
    key_id: UUID
    event: str = "usage.threshold_crossed"
    spent_nano: int
    threshold_nano: int
    timestamp: datetime


class PlatformStats(BaseModel):
    total_users: int
    total_keys: int
    requests_today: int
    spend_today_nano: int
    spend_today_usd: str
    top_models: List[UsageModelBreakdown]
    top_providers: List[ProviderUsageBreakdown]
    active_holds: int
