"""Redis-backed sliding-window RPM/TPM rate limiter and concurrency semaphore."""

from __future__ import annotations

import asyncio
import time
from contextlib import asynccontextmanager
from typing import AsyncIterator

from redis.asyncio import Redis
from redis.exceptions import ResponseError

from app.schemas.openai import GatewayError

# Atomic sliding-window rate check & increment (returns [allowed(1/0), remaining, reset_ms])
_SLIDING_WINDOW_LUA = """
local key = KEYS[1]
local now_ms = tonumber(ARGV[1])
local window_ms = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local cost = tonumber(ARGV[4])
local member = ARGV[5]

redis.call('ZREMRANGEBYSCORE', key, '-inf', now_ms - window_ms)
local entries = redis.call('ZRANGE', key, 0, -1)
local current = 0
for _, entry in ipairs(entries) do
    local sep = string.find(entry, ':')
    if sep then
        current = current + tonumber(string.sub(entry, sep + 1))
    end
end

if current + cost > limit then
    return {0, math.max(0, limit - current)}
end

redis.call('ZADD', key, now_ms, member .. ':' .. tostring(cost))
redis.call('PEXPIRE', key, window_ms + 1000)
return {1, limit - (current + cost)}
"""

# Atomic concurrency acquire (returns [allowed(1/0), current_count])
_CONCURRENCY_ACQUIRE_LUA = """
local key = KEYS[1]
local limit = tonumber(ARGV[1])
local ttl_sec = tonumber(ARGV[2])

local current = tonumber(redis.call('GET', key) or '0')
if current >= limit then
    return {0, current}
end

local next_val = redis.call('INCR', key)
redis.call('EXPIRE', key, ttl_sec)
return {1, next_val}
"""

_CONCURRENCY_RELEASE_LUA = """
local key = KEYS[1]
local current = tonumber(redis.call('GET', key) or '0')
if current <= 1 then
    redis.call('DEL', key)
    return 0
end
return redis.call('DECR', key)
"""


class RateLimiter:
    """Enforces per-API-key RPM, TPM, and concurrency limits using Redis (with Lua + non-Lua fallback)."""

    def __init__(self, redis: Redis) -> None:
        self.redis = redis
        self._fallback_lock = asyncio.Lock()

    async def _sliding_window(
        self, key: str, now_ms: int, window_ms: int, limit: int, cost: int, member: str
    ) -> int:
        try:
            res = await self.redis.eval(_SLIDING_WINDOW_LUA, 1, key, now_ms, window_ms, limit, cost, member)
            return int(res[0])
        except ResponseError as exc:
            if "unknown command 'eval'" not in str(exc).lower():
                raise
        async with self._fallback_lock:
            await self.redis.zremrangebyscore(key, "-inf", now_ms - window_ms)
            entries = await self.redis.zrange(key, 0, -1)
            current = 0
            for raw in entries:
                s = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
                if ":" in s:
                    current += int(s.split(":", 1)[1])
            if current + cost > limit:
                return 0
            await self.redis.zadd(key, {f"{member}:{cost}": now_ms})
            await self.redis.pexpire(key, window_ms + 1000)
            return 1

    async def check_rpm_and_tpm(
        self,
        key_id: str,
        request_id: str,
        rpm_limit: int,
        tpm_limit: int,
        estimated_tokens: int,
    ) -> None:
        now_ms = int(time.time() * 1000)
        window_ms = 60_000

        rpm_ok = await self._sliding_window(f"rl:rpm:{key_id}", now_ms, window_ms, rpm_limit, 1, request_id)
        if rpm_ok == 0:
            raise GatewayError(
                status_code=429,
                message=f"Rate limit exceeded: max {rpm_limit} requests per minute for this API key",
                error_type="rate_limit_error",
                code="rate_limit_exceeded",
            )

        tpm_ok = await self._sliding_window(
            f"rl:tpm:{key_id}", now_ms, window_ms, tpm_limit, max(1, estimated_tokens), request_id
        )
        if tpm_ok == 0:
            raise GatewayError(
                status_code=429,
                message=f"Token rate limit exceeded: max {tpm_limit} tokens per minute for this API key",
                error_type="rate_limit_error",
                code="tokens_per_minute_exceeded",
            )

    @asynccontextmanager
    async def acquire_concurrency(
        self,
        key_id: str,
        max_concurrent: int,
        ttl_seconds: int = 180,
    ) -> AsyncIterator[None]:
        sem_key = f"rl:conc:{key_id}"
        used_lua = True
        try:
            res = await self.redis.eval(_CONCURRENCY_ACQUIRE_LUA, 1, sem_key, max_concurrent, ttl_seconds)
            allowed = int(res[0])
        except ResponseError as exc:
            if "unknown command 'eval'" not in str(exc).lower():
                raise
            used_lua = False
            async with self._fallback_lock:
                cur_raw = await self.redis.get(sem_key)
                cur_val = int(cur_raw) if cur_raw else 0
                if cur_val >= max_concurrent:
                    allowed = 0
                else:
                    await self.redis.incr(sem_key)
                    await self.redis.expire(sem_key, ttl_seconds)
                    allowed = 1

        if allowed == 0:
            raise GatewayError(
                status_code=429,
                message=f"Concurrency limit exceeded: max {max_concurrent} in-flight requests for this API key",
                error_type="rate_limit_error",
                code="concurrency_limit_exceeded",
            )
        try:
            yield
        finally:
            if used_lua:
                await self.redis.eval(_CONCURRENCY_RELEASE_LUA, 1, sem_key)
            else:
                async with self._fallback_lock:
                    cur_raw = await self.redis.get(sem_key)
                    cur_val = int(cur_raw) if cur_raw else 0
                    if cur_val <= 1:
                        await self.redis.delete(sem_key)
                    else:
                        await self.redis.decr(sem_key)
