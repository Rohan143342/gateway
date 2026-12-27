"""Workspace-scoped feature APIs for storage and bounded configuration."""

from __future__ import annotations

import json
import re
import ast
import math
import operator
import time
from typing import Any, Dict, List, Optional
from urllib.parse import unquote
from uuid import UUID, uuid4

import httpx
from cryptography.fernet import Fernet
from fastapi import APIRouter, Depends, Header, Request
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from app.config import get_settings
from app.deps import get_store, require_workspace_admin, require_workspace_context
from app.schemas.openai import GatewayError
from app.services.ledger import WorkspaceContext
from app.services.object_store import S3CompatibleObjectStore

router = APIRouter(prefix="/v1/workspace", tags=["workspace-console"])

MAX_FILE_BYTES = 20 * 1024 * 1024
WORKSPACE_FILE_QUOTA_BYTES = 100 * 1024 * 1024
ALLOWED_FILE_TYPES = {
    "application/pdf",
    "text/plain",
    "text/csv",
    "image/png",
    "image/jpeg",
}
AVAILABLE_TOOLS = {
    "web_search": "Web access",
    "url_fetch": "Web access",
    "multi_model": "Multi-model",
    "code_execution": "Code execution",
    "file_search": "Files and editing",
    "file_edit": "Files and editing",
    "calculator": "Utilities",
}


class GuardrailsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    allowed_models: List[str] = Field(default_factory=list, max_length=500)
    monthly_budget_nano: Optional[int] = Field(default=None, ge=0)


class ByokRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    api_key: SecretStr = Field(min_length=8, max_length=4096)


class ByokRoutingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


class ClassifierRuleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=80)
    rule: Dict[str, Any] = Field(default_factory=dict)
    tags: List[str] = Field(default_factory=list, max_length=20)


class ToolFlagRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


class ToolExecutionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expression: str = Field(min_length=1, max_length=128)


class PluginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


class PluginExecutionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    input: Dict[str, Any] = Field(default_factory=dict, max_length=20)


def _fernet() -> Fernet:
    key = get_settings().byok_encryption_key.strip()
    if not key:
        raise GatewayError(503, "BYOK encryption is not configured", code="byok_not_configured")
    try:
        return Fernet(key.encode("ascii"))
    except (ValueError, UnicodeEncodeError) as exc:
        raise GatewayError(503, "BYOK encryption key is invalid", code="byok_key_invalid") from exc


def _object_store() -> S3CompatibleObjectStore:
    settings = get_settings()
    values = (
        settings.files_s3_endpoint_url.strip(),
        settings.files_s3_bucket.strip(),
        settings.files_s3_region.strip(),
        settings.files_s3_access_key_id.strip(),
        settings.files_s3_secret_access_key.strip(),
    )
    if not all(values):
        raise GatewayError(503, "S3-compatible file storage is not configured", code="file_storage_not_configured")
    try:
        return S3CompatibleObjectStore(*values)
    except ValueError as exc:
        raise GatewayError(503, "S3-compatible file storage settings are invalid", code="file_storage_invalid") from exc


@router.get("/guardrails")
async def get_guardrails(
    workspace: WorkspaceContext = Depends(require_workspace_context),
    store=Depends(get_store),
):
    settings = await store.get_workspace_settings(workspace.workspace_id)
    return {
        "allowed_models": settings["allowed_models"],
        "monthly_budget_nano": settings["monthly_budget_nano"],
        "enforced_at": "hold",
    }


@router.put("/guardrails")
async def update_guardrails(
    body: GuardrailsRequest,
    workspace: WorkspaceContext = Depends(require_workspace_admin),
    store=Depends(get_store),
):
    unique_models = list(dict.fromkeys(body.allowed_models))
    for model in unique_models:
        await store.resolve_model_price(model)
    return await store.update_workspace_guardrails(
        workspace.workspace_id, unique_models, body.monthly_budget_nano
    )


@router.get("/routing")
async def get_routing(
    workspace: WorkspaceContext = Depends(require_workspace_context),
    store=Depends(get_store),
):
    return await store.get_workspace_settings(workspace.workspace_id)


@router.get("/byok")
async def list_byok(
    workspace: WorkspaceContext = Depends(require_workspace_context),
    store=Depends(get_store),
):
    configured = await store.list_workspace_byok(workspace.workspace_id)
    settings = await store.get_workspace_settings(workspace.workspace_id)
    return {
        "data": configured,
        "encryption_configured": bool(get_settings().byok_encryption_key),
        "routing_enabled": bool(settings.get("byok_only", False)),
    }


@router.put("/byok/routing")
async def update_byok_routing(
    body: ByokRoutingRequest,
    workspace: WorkspaceContext = Depends(require_workspace_admin),
    store=Depends(get_store),
):
    if body.enabled:
        if not get_settings().byok_encryption_key:
            raise GatewayError(503, "BYOK encryption is not configured", code="byok_not_configured")
        configured = await store.list_workspace_byok(workspace.workspace_id)
        if not configured:
            raise GatewayError(400, "At least one provider key must be configured", code="byok_key_required")
    settings = await store.update_workspace_byok_only(workspace.workspace_id, body.enabled)
    return {"routing_enabled": bool(settings.get("byok_only", False))}


@router.put("/byok/{provider_name}")
async def save_byok(
    provider_name: str,
    body: ByokRequest,
    workspace: WorkspaceContext = Depends(require_workspace_admin),
    store=Depends(get_store),
):
    provider = provider_name.strip().lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,79}", provider):
        raise GatewayError(400, "Invalid provider identifier", code="invalid_provider")
    secret = body.api_key.get_secret_value().strip()
    if not secret or len(secret) < 8 or any(ord(char) < 33 or ord(char) > 126 for char in secret):
        raise GatewayError(400, "Provider API key must contain 8-4096 printable ASCII characters", code="invalid_byok_secret")
    encrypted = _fernet().encrypt(secret.encode("ascii"))
    row = await store.save_workspace_byok(workspace.workspace_id, provider, encrypted)
    return {"provider_name": row["provider_name"], "configured": True, "updated_at": row["updated_at"]}


@router.delete("/byok/{provider_name}")
async def delete_byok(
    provider_name: str,
    workspace: WorkspaceContext = Depends(require_workspace_admin),
    store=Depends(get_store),
):
    provider = provider_name.strip().lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,79}", provider):
        raise GatewayError(400, "Invalid provider identifier", code="invalid_provider")
    return {"deleted": await store.delete_workspace_byok(workspace.workspace_id, provider)}


@router.get("/files")
async def list_files(
    workspace: WorkspaceContext = Depends(require_workspace_context),
    store=Depends(get_store),
):
    settings = get_settings()
    available = all(
        (
            settings.files_s3_endpoint_url,
            settings.files_s3_bucket,
            settings.files_s3_region,
            settings.files_s3_access_key_id,
            settings.files_s3_secret_access_key,
        )
    )
    return {
        "data": await store.list_workspace_files(workspace.workspace_id),
        "storage_available": available,
        "max_file_size_bytes": MAX_FILE_BYTES,
        "workspace_quota_bytes": WORKSPACE_FILE_QUOTA_BYTES,
    }


@router.post("/files")
async def upload_file(
    request: Request,
    x_file_name: Optional[str] = Header(default=None, alias="X-File-Name"),
    workspace: WorkspaceContext = Depends(require_workspace_admin),
    store=Depends(get_store),
):
    if not x_file_name:
        raise GatewayError(400, "X-File-Name is required", code="file_name_required")
    filename = unquote(x_file_name).replace("\\", "/").rsplit("/", 1)[-1].strip()
    if not filename or len(filename) > 255 or any(ord(char) < 32 for char in filename):
        raise GatewayError(400, "File name is invalid", code="invalid_file_name")
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type not in ALLOWED_FILE_TYPES:
        raise GatewayError(415, "File type is not allowed", code="file_type_not_allowed")

    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > MAX_FILE_BYTES:
                raise GatewayError(413, "File exceeds the 20 MB limit", code="file_too_large")
        except ValueError as exc:
            raise GatewayError(400, "Invalid Content-Length header", code="invalid_header") from exc
    chunks: List[bytes] = []
    size_bytes = 0
    async for chunk in request.stream():
        size_bytes += len(chunk)
        if size_bytes > MAX_FILE_BYTES:
            raise GatewayError(413, "File exceeds the 20 MB limit", code="file_too_large")
        chunks.append(chunk)
    if size_bytes == 0:
        raise GatewayError(400, "Empty files are not allowed", code="empty_file")

    object_store = _object_store()
    object_key = f"{workspace.workspace_id}/{uuid4().hex}"
    reserved = await store.reserve_workspace_file(
        workspace.workspace_id,
        workspace.user_id,
        object_key,
        filename,
        content_type,
        size_bytes,
        WORKSPACE_FILE_QUOTA_BYTES,
    )
    try:
        await object_store.put(
            object_key, b"".join(chunks), content_type, request.app.state.http_client
        )
    except httpx.HTTPError as exc:
        await store.delete_workspace_file(workspace.workspace_id, reserved["id"])
        raise GatewayError(502, "File storage upload failed", code="file_storage_failed") from exc
    if not await store.mark_workspace_file_available(workspace.workspace_id, reserved["id"]):
        await object_store.delete(object_key, request.app.state.http_client)
        await store.delete_workspace_file(workspace.workspace_id, reserved["id"])
        raise GatewayError(500, "File metadata could not be finalized", code="file_finalize_failed")
    return await store.get_workspace_file(workspace.workspace_id, reserved["id"])


@router.delete("/files/{file_id}")
async def delete_file(
    file_id: UUID,
    request: Request,
    workspace: WorkspaceContext = Depends(require_workspace_admin),
    store=Depends(get_store),
):
    row = await store.get_workspace_file(workspace.workspace_id, file_id)
    if not row:
        raise GatewayError(404, "File not found", code="file_not_found")
    object_store = _object_store()
    try:
        await object_store.delete(row["object_key"], request.app.state.http_client)
    except httpx.HTTPError as exc:
        raise GatewayError(502, "File storage deletion failed", code="file_storage_failed") from exc
    return {"deleted": await store.delete_workspace_file(workspace.workspace_id, file_id)}


@router.get("/classifiers")
async def list_classifier_rules(
    workspace: WorkspaceContext = Depends(require_workspace_context),
    store=Depends(get_store),
):
    return {"data": await store.list_workspace_classifier_rules(workspace.workspace_id), "execution_enabled": False}


@router.post("/classifiers")
async def save_classifier_rule(
    body: ClassifierRuleRequest,
    workspace: WorkspaceContext = Depends(require_workspace_admin),
    store=Depends(get_store),
):
    if len(json.dumps(body.rule, separators=(",", ":"))) > 10_000:
        raise GatewayError(413, "Classifier rule is too large", code="classifier_rule_too_large")
    tags = []
    for tag in body.tags:
        normalized = tag.strip()
        if not normalized or len(normalized) > 32 or any(ord(char) < 32 for char in normalized):
            raise GatewayError(400, "Classifier tags must be 1-32 printable characters", code="invalid_classifier_tag")
        if normalized not in tags:
            tags.append(normalized)
    return await store.save_workspace_classifier_rule(
        workspace.workspace_id, body.name.strip(), body.rule, tags
    )


@router.delete("/classifiers/{rule_id}")
async def delete_classifier_rule(
    rule_id: UUID,
    workspace: WorkspaceContext = Depends(require_workspace_admin),
    store=Depends(get_store),
):
    return {"deleted": await store.delete_workspace_classifier_rule(workspace.workspace_id, rule_id)}


@router.get("/tools")
async def list_tools(
    workspace: WorkspaceContext = Depends(require_workspace_context),
    store=Depends(get_store),
):
    saved = {row["tool_id"]: row for row in await store.list_workspace_tool_flags(workspace.workspace_id)}
    return {
        "data": [
            {
                "tool_id": tool_id,
                "group": group,
                "enabled": tool_id == "calculator" and bool(saved.get(tool_id, {}).get("enabled", False)),
                "available": tool_id == "calculator",
            }
            for tool_id, group in AVAILABLE_TOOLS.items()
        ]
    }


@router.patch("/tools/{tool_id}")
async def set_tool_flag(
    tool_id: str,
    body: ToolFlagRequest,
    workspace: WorkspaceContext = Depends(require_workspace_admin),
    store=Depends(get_store),
):
    if tool_id not in AVAILABLE_TOOLS:
        raise GatewayError(404, "Tool was not found", code="tool_not_found")
    if tool_id != "calculator":
        raise GatewayError(409, "Hosted tool execution is not available yet", code="tool_unavailable")
    return await store.set_workspace_tool_flag(workspace.workspace_id, tool_id, body.enabled)


_CALCULATOR_BINARY_OPERATORS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Mod: operator.mod,
}
_CALCULATOR_UNARY_OPERATORS = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}


def _evaluate_calculator_expression(expression: str) -> float:
    if expression.count("(") != expression.count(")") or len(expression) > 128:
        raise GatewayError(400, "Invalid calculator expression", code="invalid_calculator_expression")
    try:
        tree = ast.parse(expression, mode="eval")
    except SyntaxError as exc:
        raise GatewayError(400, "Invalid calculator expression", code="invalid_calculator_expression") from exc

    operations = 0

    def evaluate(node: ast.AST) -> float:
        nonlocal operations
        operations += 1
        if operations > 32:
            raise GatewayError(400, "Calculator expression is too complex", code="calculator_expression_too_complex")
        if isinstance(node, ast.Expression):
            return evaluate(node.body)
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            value = float(node.value)
            if not math.isfinite(value) or abs(value) > 1e100:
                raise GatewayError(400, "Calculator value is out of range", code="calculator_value_out_of_range")
            return value
        if isinstance(node, ast.UnaryOp) and type(node.op) in _CALCULATOR_UNARY_OPERATORS:
            return _CALCULATOR_UNARY_OPERATORS[type(node.op)](evaluate(node.operand))
        if isinstance(node, ast.BinOp) and type(node.op) in _CALCULATOR_BINARY_OPERATORS:
            left = evaluate(node.left)
            right = evaluate(node.right)
            try:
                value = _CALCULATOR_BINARY_OPERATORS[type(node.op)](left, right)
            except ZeroDivisionError as exc:
                raise GatewayError(400, "Division by zero", code="calculator_division_by_zero") from exc
            if not math.isfinite(value) or abs(value) > 1e100:
                raise GatewayError(400, "Calculator value is out of range", code="calculator_value_out_of_range")
            return value
        raise GatewayError(400, "Calculator expression contains unsupported syntax", code="unsupported_calculator_syntax")

    return evaluate(tree)


@router.post("/tools/calculator/execute")
async def execute_calculator(
    body: ToolExecutionRequest,
    workspace: WorkspaceContext = Depends(require_workspace_context),
    store=Depends(get_store),
):
    flags = {row["tool_id"]: row for row in await store.list_workspace_tool_flags(workspace.workspace_id)}
    if not flags.get("calculator", {}).get("enabled", False):
        raise GatewayError(409, "Calculator tool is not enabled", code="tool_disabled")

    started = time.monotonic()
    result = _evaluate_calculator_expression(body.expression)
    duration_ms = int((time.monotonic() - started) * 1000)
    await store.record_workspace_tool_execution(
        workspace.workspace_id, "calculator", "success", duration_ms
    )
    return {"tool_id": "calculator", "expression": body.expression, "result": result}


AVAILABLE_PLUGINS = {
    "text_upper": {
        "name": "Text Uppercase",
        "description": "Convert a text value to uppercase.",
        "input_fields": [{"name": "text", "type": "string", "required": True}],
    },
    "json_format": {
        "name": "JSON Formatter",
        "description": "Parse and pretty-print JSON text.",
        "input_fields": [{"name": "text", "type": "string", "required": True}],
    },
}


@router.get("/plugins")
async def list_plugins(
    workspace: WorkspaceContext = Depends(require_workspace_context),
    store=Depends(get_store),
):
    tool_id_prefix = "plugin:"
    saved = {
        row["tool_id"][len(tool_id_prefix):]: row
        for row in await store.list_workspace_tool_flags(workspace.workspace_id)
        if str(row["tool_id"]).startswith(tool_id_prefix)
    }
    return {
        "data": [
            {
                "plugin_id": plugin_id,
                **manifest,
                "enabled": bool(saved.get(plugin_id, {}).get("enabled", False)),
            }
            for plugin_id, manifest in AVAILABLE_PLUGINS.items()
        ]
    }


@router.put("/plugins/{plugin_id}")
async def set_plugin(
    plugin_id: str,
    body: PluginRequest,
    workspace: WorkspaceContext = Depends(require_workspace_admin),
    store=Depends(get_store),
):
    if plugin_id not in AVAILABLE_PLUGINS:
        raise GatewayError(404, "Plugin was not found", code="plugin_not_found")
    row = await store.set_workspace_tool_flag(
        workspace.workspace_id, f"plugin:{plugin_id}", body.enabled
    )
    return {"plugin_id": plugin_id, "enabled": bool(row["enabled"])}


@router.post("/plugins/{plugin_id}/execute")
async def execute_plugin(
    plugin_id: str,
    body: PluginExecutionRequest,
    workspace: WorkspaceContext = Depends(require_workspace_context),
    store=Depends(get_store),
):
    if plugin_id not in AVAILABLE_PLUGINS:
        raise GatewayError(404, "Plugin was not found", code="plugin_not_found")
    flags = {row["tool_id"]: row for row in await store.list_workspace_tool_flags(workspace.workspace_id)}
    if not flags.get(f"plugin:{plugin_id}", {}).get("enabled", False):
        raise GatewayError(409, "Plugin is not enabled", code="plugin_disabled")

    text = body.input.get("text")
    if not isinstance(text, str) or len(text) > 4096:
        raise GatewayError(400, "Plugin input text must be a string of at most 4096 characters", code="invalid_plugin_input")

    started = time.monotonic()
    if plugin_id == "text_upper":
        output: Dict[str, Any] = {"text": text.upper()}
    else:
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            raise GatewayError(400, "Input is not valid JSON", code="invalid_plugin_json") from exc
        output = {"text": json.dumps(parsed, indent=2, ensure_ascii=False)}
    duration_ms = int((time.monotonic() - started) * 1000)
    await store.record_workspace_tool_execution(
        workspace.workspace_id, f"plugin:{plugin_id}", "success", duration_ms
    )
    return {"plugin_id": plugin_id, "output": output}
