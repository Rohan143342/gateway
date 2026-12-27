"""Strictly allowlisted OpenAI-compatible schemas and error formats."""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional, Union
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class GatewayError(Exception):
    """Domain error serialized in standard OpenAI error format."""

    def __init__(
        self,
        status_code: int,
        message: str,
        error_type: str = "invalid_request_error",
        param: Optional[str] = None,
        code: Optional[str] = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.error_type = error_type
        self.param = param
        self.code = code


class OpenAIErrorDetail(BaseModel):
    message: str
    type: str
    param: Optional[str] = None
    code: Optional[str] = None


class OpenAIErrorResponse(BaseModel):
    error: OpenAIErrorDetail


class TextContentPart(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["text"]
    text: str


class ImageUrlObj(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str
    detail: Literal["auto", "low", "high"] = "auto"

    @field_validator("url")
    @classmethod
    def validate_url(cls, v: str) -> str:
        if not (v.startswith("https://") or v.startswith("data:image/")):
            raise ValueError("image_url.url must use https:// or data:image/ scheme")
        return v


class ImageContentPart(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["image_url"]
    image_url: ImageUrlObj


ContentPart = Union[TextContentPart, ImageContentPart]


class FunctionCallPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    arguments: str


class ToolCallMessagePart(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    type: Literal["function"] = "function"
    function: FunctionCallPayload


class ChatMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["system", "developer", "user", "assistant", "tool"]
    content: Optional[Union[str, List[ContentPart]]] = None
    name: Optional[str] = Field(default=None, max_length=128)
    tool_calls: Optional[List[ToolCallMessagePart]] = None
    tool_call_id: Optional[str] = Field(default=None, max_length=128)


class StreamOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    include_usage: bool = True


class FunctionDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=128)
    description: Optional[str] = None
    parameters: Optional[Dict[str, Any]] = None
    strict: Optional[bool] = None


class ToolDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["function"]
    function: FunctionDefinition


class ToolChoiceFunction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str


class ToolChoiceObject(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["function"]
    function: ToolChoiceFunction


class JsonSchemaSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=128)
    description: Optional[str] = None
    schema_: Optional[Dict[str, Any]] = Field(default=None, alias="schema")
    strict: Optional[bool] = None


class ResponseFormat(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["text", "json_object", "json_schema"]
    json_schema: Optional[JsonSchemaSpec] = None


class ChatCompletionRequest(BaseModel):
    """Strictly allowlisted OpenAI /v1/chat/completions payload.

    Unknown keys (including api_base, api_key, base_url, callbacks, metadata) are rejected.
    """

    model_config = ConfigDict(extra="forbid")

    model: Optional[str] = Field(default=None, min_length=1, max_length=128)
    messages: List[ChatMessage] = Field(min_length=1, max_length=2048)
    temperature: Optional[float] = Field(default=None, ge=0.0, le=2.0)
    top_p: Optional[float] = Field(default=None, gt=0.0, le=1.0)
    n: int = Field(default=1, ge=1, le=4)
    stream: bool = False
    stream_options: Optional[StreamOptions] = None
    stop: Optional[Union[str, List[str]]] = None
    max_tokens: Optional[int] = Field(default=None, ge=1, le=1_000_000)
    max_completion_tokens: Optional[int] = Field(default=None, ge=1, le=1_000_000)
    presence_penalty: Optional[float] = Field(default=None, ge=-2.0, le=2.0)
    frequency_penalty: Optional[float] = Field(default=None, ge=-2.0, le=2.0)
    seed: Optional[int] = None
    tools: Optional[List[ToolDefinition]] = Field(default=None, max_length=128)
    tool_choice: Optional[Union[Literal["none", "auto", "required"], ToolChoiceObject]] = None
    parallel_tool_calls: Optional[bool] = None
    response_format: Optional[ResponseFormat] = None
    reasoning_effort: Optional[Literal["none", "low", "medium", "high", "xhigh"]] = None
    user: Optional[str] = Field(default=None, max_length=256)
    sort: Optional[Union[str, Dict[str, str]]] = None
    only: Optional[List[str]] = None
    ignore: Optional[List[str]] = None
    order: Optional[List[str]] = None
    max_price: Optional[Dict[str, float]] = None
    preferred_min_throughput: Optional[float] = Field(default=None, ge=0)
    preferred_max_latency: Optional[float] = Field(default=None, ge=0)

    @field_validator("stop")
    @classmethod
    def validate_stop(cls, v: Optional[Union[str, List[str]]]) -> Optional[Union[str, List[str]]]:
        if isinstance(v, list) and len(v) > 4:
            raise ValueError("stop supports at most 4 sequences")
        return v

    @model_validator(mode="after")
    def validate_token_limit_fields(self) -> "ChatCompletionRequest":
        if self.max_tokens is not None and self.max_completion_tokens is not None:
            raise ValueError("Specify only one of max_tokens or max_completion_tokens")
        return self


class ProviderSelectionResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: str
    model: str
    base_url: str
    selected_by: Literal["explicit", "default", "fallback"] = "default"


class ModelPricingSummary(BaseModel):
    price_version: str
    provider: str
    context_window: int
    max_output_tokens: int
    long_context_threshold: Optional[int] = None
    input_usd_per_1m: str
    output_usd_per_1m: str
    cached_read_usd_per_1m: str
    cache_write_5m_usd_per_1m: Optional[str] = None
    cache_write_1h_usd_per_1m: Optional[str] = None
    long_input_usd_per_1m: Optional[str] = None
    long_output_usd_per_1m: Optional[str] = None
    long_cached_read_usd_per_1m: Optional[str] = None
    markup_bps: int
    supports_tools: bool
    supports_json_mode: bool
    supports_caching: bool
    supports_vision: bool = False
    supports_reasoning: bool = False


class OpenAIModelObject(BaseModel):
    id: str
    object: Literal["model"] = "model"
    created: int
    owned_by: str
    pricing: Optional[ModelPricingSummary] = None


class ModelListResponse(BaseModel):
    object: Literal["list"] = "list"
    data: List[OpenAIModelObject]

class EmbeddingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: str = Field(min_length=1, max_length=128)
    input: Union[str, List[str]]
    encoding_format: Optional[Literal["float", "base64"]] = None
    user: Optional[str] = Field(default=None, max_length=256)

    @model_validator(mode="after")
    def _validate_input(self) -> "EmbeddingRequest":
        if isinstance(self.input, list) and len(self.input) == 0:
            raise ValueError("input must contain at least one string")
        if isinstance(self.input, str) and not self.input:
            raise ValueError("input must not be empty")
        return self

class EmbeddingObject(BaseModel):
    model_config = ConfigDict(extra="forbid")
    object: Literal["embedding"] = "embedding"
    embedding: List[float]
    index: int

class EmbeddingUsage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    prompt_tokens: int
    total_tokens: int
    completion_tokens: int = 0

class EmbeddingResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    object: Literal["list"] = "list"
    data: List[EmbeddingObject]
    model: str
    usage: EmbeddingUsage

class ImageGenerationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: str = Field(min_length=1, max_length=128)
    prompt: str = Field(min_length=1, max_length=4096)
    n: int = Field(default=1, ge=1, le=10)
    size: Optional[str] = Field(default=None, max_length=64)
    quality: Optional[Literal["standard", "hd"]] = None
    style: Optional[Literal["vivid", "natural"]] = None
    response_format: Optional[Literal["url", "b64_json"]] = "url"
    user: Optional[str] = Field(default=None, max_length=256)

class ImageData(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: Optional[str] = None
    b64_json: Optional[str] = None
    revised_prompt: Optional[str] = None

class ImageGenerationResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    created: int
    data: List[ImageData]
    model: str

class TTSRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: str = Field(min_length=1, max_length=128)
    input: str = Field(min_length=1, max_length=4096)
    voice: str = Field(default="alloy", min_length=1, max_length=64)
    response_format: Optional[Literal["mp3", "opus", "aac", "flac", "wav", "pcm"]] = "mp3"
    speed: Optional[float] = Field(default=1.0, ge=0.25, le=4.0)
    user: Optional[str] = Field(default=None, max_length=256)

class TranscriptionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: str = Field(min_length=1, max_length=128)
    language: Optional[str] = Field(default=None, max_length=16)
    prompt: Optional[str] = Field(default=None, max_length=1024)
    response_format: Optional[Literal["text", "verbose_json", "json"]] = "text"
    temperature: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    timestamp_granularities: Optional[List[Literal["word", "segment"]]] = None
    user: Optional[str] = Field(default=None, max_length=256)

class TranscriptionResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str
    task: Optional[str] = None
    language: Optional[str] = None
    duration: Optional[float] = None
    segments: Optional[List[Dict[str, Any]]] = None

class RerankRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: str = Field(min_length=1, max_length=128)
    query: str = Field(min_length=1, max_length=4096)
    documents: List[str] = Field(min_length=1, max_length=128)
    top_n: Optional[int] = Field(default=None, ge=1)
    return_documents: bool = False
    user: Optional[str] = Field(default=None, max_length=256)

class RerankResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    index: int
    relevance_score: float = Field(ge=0.0, le=1.0)
    document: Optional[Dict[str, Any]] = None

class RerankResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str
    results: List[RerankResult]

class VideoRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: str = Field(min_length=1, max_length=128)
    prompt: str = Field(min_length=1, max_length=4096)
    n: int = Field(default=1, ge=1, le=5)
    size: Optional[str] = Field(default=None, max_length=64)
    duration_seconds: Optional[int] = Field(default=None, ge=1, le=600)
    user: Optional[str] = Field(default=None, max_length=256)

class VideoResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    status: Literal["queued", "processing", "completed", "failed"] = "queued"
    created: int


class ResponsesReasoning(BaseModel):
    model_config = ConfigDict(extra="forbid")
    effort: Optional[Literal["low", "medium", "high"]] = None


class ResponsesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: str = Field(min_length=1, max_length=128)
    input: Union[str, List[ChatMessage]] = Field(min_length=1)
    stream: bool = False
    tools: Optional[List[ToolDefinition]] = Field(default=None, max_length=128)
    tool_choice: Optional[Union[Literal["none", "required"], ToolChoiceObject]] = None
    reasoning: Optional[ResponsesReasoning] = None
    max_output_tokens: Optional[int] = Field(default=None, ge=1, le=1_000_000)
    temperature: Optional[float] = Field(default=None, ge=0.0, le=2.0)
    top_p: Optional[float] = Field(default=None, gt=0.0, le=1.0)
    user: Optional[str] = Field(default=None, max_length=256)


class ResponseOutputText(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["output_text"] = "output_text"
    text: str


class ResponseMessageOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["message"] = "message"
    role: Literal["assistant"] = "assistant"
    content: List[ResponseOutputText]
    status: Literal["completed"] = "completed"


class ResponsesUsage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    input_tokens: int
    output_tokens: int
    total_tokens: int


class ResponsesResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    object: Literal["response"] = "response"
    created: int
    model: str
    output: List[ResponseMessageOutput]
    usage: ResponsesUsage


class ModerationCategory(BaseModel):
    model_config = ConfigDict(extra="forbid")
    hate: bool = False
    harassment: bool = False
    violence: bool = False
    sexual: bool = False
    self_harm: bool = False


class ModerationCategoryScores(BaseModel):
    model_config = ConfigDict(extra="forbid")
    hate: float = 0.0
    harassment: float = 0.0
    violence: float = 0.0
    sexual: float = 0.0
    self_harm: float = 0.0


class ModerationResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    flagged: bool
    categories: ModerationCategory
    category_scores: ModerationCategoryScores


class ModerationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    input: Union[str, List[str]]
    model: Optional[str] = "text-moderation-latest"


class ModerationResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    model: str
    results: List[ModerationResult]
