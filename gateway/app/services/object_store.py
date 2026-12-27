"""Minimal S3-compatible object operations using AWS Signature Version 4."""

from __future__ import annotations

import hashlib
import hmac
from datetime import datetime, timezone
from urllib.parse import quote, urlsplit

import httpx


class S3CompatibleObjectStore:
    def __init__(
        self,
        endpoint_url: str,
        bucket: str,
        region: str,
        access_key_id: str,
        secret_access_key: str,
    ) -> None:
        parsed = urlsplit(endpoint_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.query or parsed.fragment:
            raise ValueError("S3 endpoint must be an absolute HTTP(S) URL without query or fragment")
        if not all((bucket, region, access_key_id, secret_access_key)):
            raise ValueError("S3 bucket, region, and credentials must all be configured")
        self.endpoint = endpoint_url.rstrip("/")
        self.endpoint_path = parsed.path.rstrip("/")
        self.host = parsed.netloc
        self.bucket = bucket
        self.region = region
        self.access_key_id = access_key_id
        self.secret_access_key = secret_access_key

    async def put(self, key: str, body: bytes, content_type: str, client: httpx.AsyncClient) -> None:
        await self._request("PUT", key, body, content_type, client)

    async def delete(self, key: str, client: httpx.AsyncClient) -> None:
        await self._request("DELETE", key, b"", "application/octet-stream", client)

    async def get(self, key: str, client: httpx.AsyncClient) -> bytes:
        response = await self._request("GET", key, b"", "application/octet-stream", client)
        return response.content

    async def _request(
        self,
        method: str,
        key: str,
        body: bytes,
        content_type: str,
        client: httpx.AsyncClient,
    ) -> httpx.Response:
        uri = (
            f"{self.endpoint_path}/{quote(self.bucket, safe='')}/"
            f"{quote(key, safe='/')}"
        )
        uri = uri or f"/{quote(self.bucket, safe='')}/{quote(key, safe='/')}"
        url = f"{self.endpoint}{uri[len(self.endpoint_path):] if self.endpoint_path else uri}"
        body_hash = hashlib.sha256(body).hexdigest()
        now = datetime.now(timezone.utc)
        amz_date = now.strftime("%Y%m%dT%H%M%SZ")
        date_stamp = now.strftime("%Y%m%d")
        signed_headers = "host;x-amz-content-sha256;x-amz-date"
        canonical_headers = (
            f"host:{self.host}\n"
            f"x-amz-content-sha256:{body_hash}\n"
            f"x-amz-date:{amz_date}\n"
        )
        canonical_request = "\n".join(
            (method, uri, "", canonical_headers, signed_headers, body_hash)
        )
        scope = f"{date_stamp}/{self.region}/s3/aws4_request"
        string_to_sign = "\n".join(
            (
                "AWS4-HMAC-SHA256",
                amz_date,
                scope,
                hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
            )
        )

        def sign(key_bytes: bytes, value: str) -> bytes:
            return hmac.new(key_bytes, value.encode("utf-8"), hashlib.sha256).digest()

        date_key = sign(("AWS4" + self.secret_access_key).encode("utf-8"), date_stamp)
        region_key = sign(date_key, self.region)
        service_key = sign(region_key, "s3")
        signing_key = sign(service_key, "aws4_request")
        signature = hmac.new(signing_key, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
        authorization = (
            "AWS4-HMAC-SHA256 "
            f"Credential={self.access_key_id}/{scope}, "
            f"SignedHeaders={signed_headers}, Signature={signature}"
        )
        response = await client.request(
            method,
            url,
            content=body,
            headers={
                "Authorization": authorization,
                "Content-Type": content_type,
                "Host": self.host,
                "X-Amz-Content-Sha256": body_hash,
                "X-Amz-Date": amz_date,
            },
        )
        response.raise_for_status()
        return response
