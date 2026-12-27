from __future__ import annotations

import time
from typing import Any, Dict, List, Optional, Tuple

import httpx

from app.schemas.openai import GatewayError
from app.services.pricing import UsageBreakdown


class ModalityLiteLLMClient:
    def __init__(self, http_client: httpx.AsyncClient, base_url: str, master_key: str) -> None:
        self.http = http_client
        self.base_url = base_url.rstrip('/')
        self.master_key = master_key

    def _headers(self, request_id: str) -> Dict[str, str]:
        return {
            'Authorization': 'Bearer ' + self.master_key,
            'Content-Type': 'application/json',
            'X-Request-ID': request_id,
        }

    async def _post(
        self,
        request_id: str,
        path: str,
        payload: Dict[str, Any],
        timeout_seconds: float,
        provider_base_url: Optional[str] = None,
    ) -> Tuple[httpx.Response, int]:
        base = (provider_base_url or self.base_url).rstrip('/')
        started = time.monotonic()
        try:
            resp = await self.http.post(
                base + path,
                headers=self._headers(request_id),
                json=payload,
                timeout=timeout_seconds,
            )
        except httpx.TimeoutException as exc:
            raise GatewayError(
                status_code=504,
                message='Upstream model provider timed out',
                error_type='api_error',
                code='upstream_timeout',
            ) from exc
        except httpx.HTTPError as exc:
            raise GatewayError(
                status_code=502,
                message='Upstream model provider connection error',
                error_type='api_error',
                code='upstream_connection_error',
            ) from exc

        latency_ms = int((time.monotonic() - started) * 1000)
        if resp.status_code >= 400:
            code = 'upstream_' + str(resp.status_code)
            msg = 'Upstream model provider error'
            try:
                err_body = resp.json()
                if isinstance(err_body, dict) and isinstance(err_body.get('error'), dict):
                    msg = str(err_body['error'].get('message') or msg)
            except ValueError:
                pass
            mapped_status = 502 if resp.status_code >= 500 else resp.status_code
            raise GatewayError(
                status_code=mapped_status,
                message=msg,
                error_type='api_error' if mapped_status >= 500 else 'invalid_request_error',
                code=code,
            )
        return resp, latency_ms

    async def embeddings(
        self,
        request_id: str,
        payload: Dict[str, Any],
        public_model_id: str,
        timeout_seconds: float,
        provider_base_url: Optional[str] = None,
    ) -> Tuple[Dict[str, Any], Optional[UsageBreakdown], int]:
        resp, latency_ms = await self._post(request_id, '/v1/embeddings', payload, timeout_seconds, provider_base_url)
        data = resp.json()
        data['model'] = public_model_id
        return data, self._parse_embedding_usage(data.get('usage')), latency_ms

    @staticmethod
    def _parse_embedding_usage(raw_usage: Optional[Dict[str, Any]]) -> Optional[UsageBreakdown]:
        if not raw_usage or not isinstance(raw_usage, dict):
            return None

        def count(value: Any) -> Optional[int]:
            if value is None or isinstance(value, bool) or not isinstance(value, int) or value < 0:
                return None
            return value

        prompt_tokens = count(raw_usage.get('prompt_tokens'))
        total_tokens = count(raw_usage.get('total_tokens'))
        if prompt_tokens is None or total_tokens is None:
            return None
        return UsageBreakdown(prompt_tokens=prompt_tokens, completion_tokens=max(0, total_tokens - prompt_tokens))

    async def images_generations(
        self,
        request_id: str,
        payload: Dict[str, Any],
        public_model_id: str,
        timeout_seconds: float,
        provider_base_url: Optional[str] = None,
    ) -> Tuple[Dict[str, Any], Optional[UsageBreakdown], int]:
        resp, latency_ms = await self._post(request_id, '/v1/images/generations', payload, timeout_seconds, provider_base_url)
        data = resp.json()
        data['model'] = public_model_id
        return data, None, latency_ms

    async def audio_speech(
        self,
        request_id: str,
        payload: Dict[str, Any],
        public_model_id: str,
        timeout_seconds: float,
        provider_base_url: Optional[str] = None,
    ) -> Tuple[bytes, Optional[UsageBreakdown], int]:
        resp, latency_ms = await self._post(request_id, '/v1/audio/speech', payload, timeout_seconds, provider_base_url)
        return resp.content, None, latency_ms

    async def audio_transcriptions(
        self,
        request_id: str,
        payload: Dict[str, Any],
        public_model_id: str,
        timeout_seconds: float,
        provider_base_url: Optional[str] = None,
    ) -> Tuple[Dict[str, Any], Optional[UsageBreakdown], int]:
        resp, latency_ms = await self._post(request_id, '/v1/audio/transcriptions', payload, timeout_seconds, provider_base_url)
        return resp.json(), None, latency_ms

    async def rerank(
        self,
        request_id: str,
        payload: Dict[str, Any],
        public_model_id: str,
        timeout_seconds: float,
        provider_base_url: Optional[str] = None,
    ) -> Tuple[Dict[str, Any], Optional[UsageBreakdown], int]:
        resp, latency_ms = await self._post(request_id, '/v1/rerank', payload, timeout_seconds, provider_base_url)
        data = resp.json()
        data['model'] = public_model_id
        return data, None, latency_ms

    async def videos(
        self,
        request_id: str,
        payload: Dict[str, Any],
        public_model_id: str,
        timeout_seconds: float,
        provider_base_url: Optional[str] = None,
    ) -> Tuple[Dict[str, Any], Optional[UsageBreakdown], int]:
        resp, latency_ms = await self._post(request_id, '/v1/videos', payload, timeout_seconds, provider_base_url)
        data = resp.json()
        data['model'] = public_model_id
        return data, None, latency_ms
