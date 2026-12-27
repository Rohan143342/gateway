"""OpenRouter-style provider selection, fallback, and rolling per-provider metrics."""

from __future__ import annotations

import random
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple, Union

from app.config import get_settings
from app.schemas.openai import GatewayError
from app.services.pricing import ModelPrice


@dataclass
class ProviderMetrics:
    request_count: int = 0
    success_count: int = 0
    error_429_count: int = 0
    error_5xx_count: int = 0
    total_latency_ms: int = 0
    total_ttft_ms: int = 0
    ttft_sample_count: int = 0
    total_output_tokens: int = 0
    last_updated: float = field(default_factory=time.monotonic)

    @property
    def avg_latency_ms(self) -> float:
        return self.total_latency_ms / max(self.request_count, 1)

    @property
    def avg_ttft_ms(self) -> float:
        return self.total_ttft_ms / max(self.ttft_sample_count, 1)

    @property
    def throughput_tok_per_sec(self) -> float:
        if self.request_count == 0 or self.avg_latency_ms <= 0:
            return 0.0
        return self.total_output_tokens / (self.avg_latency_ms / 1000.0)

    @property
    def reliability(self) -> float:
        if self.request_count == 0:
            return 1.0
        return self.success_count / self.request_count


@dataclass
class ProviderSelection:
    sort: Optional[Union[str, Dict[str, str]]] = None
    only: Optional[List[str]] = None
    ignore: Optional[List[str]] = None
    order: Optional[List[str]] = None
    max_price: Optional[Dict[str, float]] = None
    preferred_min_throughput: Optional[float] = None
    preferred_max_latency: Optional[float] = None


class ProviderRouter:
    """In-memory rolling metrics store with OpenRouter-style provider selection."""

    def __init__(
        self,
        settings=None,
        *,
        epsilon: Optional[float] = None,
        ttl_seconds: Optional[int] = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.epsilon = self.settings.routing_epsilon if epsilon is None else epsilon
        self.ttl_seconds = (
            self.settings.provider_metrics_ttl_seconds if ttl_seconds is None else ttl_seconds
        )
        self._store: Dict[Tuple[str, str], ProviderMetrics] = {}
        self._historical_loaded_at = 0.0

    def should_fallback(self, status_code: int) -> bool:
        return status_code >= 500 or status_code == 429

    def record_metrics(
        self,
        provider: str,
        model: str,
        latency_ms: int,
        ttft_ms: Optional[int],
        status_code: int,
        output_tokens: int,
    ) -> None:
        key = (provider, model)
        now = time.monotonic()
        metrics = self._store.get(key)
        if metrics is None or now - metrics.last_updated > self.ttl_seconds:
            metrics = ProviderMetrics()
            self._store[key] = metrics
        metrics.request_count += 1
        if status_code == 200:
            metrics.success_count += 1
        elif status_code == 429:
            metrics.error_429_count += 1
        elif status_code >= 500:
            metrics.error_5xx_count += 1
        metrics.total_latency_ms += max(0, latency_ms)
        if ttft_ms is not None:
            metrics.total_ttft_ms += max(0, ttft_ms)
            metrics.ttft_sample_count += 1
        metrics.total_output_tokens += max(0, output_tokens)
        metrics.last_updated = now

    def historical_metrics_stale(self, max_age_seconds: float = 60.0) -> bool:
        return time.monotonic() - self._historical_loaded_at >= max_age_seconds

    def load_historical_metrics(self, rows: List[Dict[str, object]]) -> None:
        """Seed routing scores from persisted request outcomes, without synthetic paid probes."""
        now = time.monotonic()
        loaded: Dict[Tuple[str, str], ProviderMetrics] = {}
        for row in rows:
            provider = str(row.get("provider_name") or "")
            model = str(row.get("public_model_id") or "")
            if not provider or not model:
                continue
            loaded[(provider, model)] = ProviderMetrics(
                request_count=int(row.get("request_count") or 0),
                success_count=int(row.get("success_count") or 0),
                error_429_count=int(row.get("error_429_count") or 0),
                error_5xx_count=int(row.get("error_5xx_count") or 0),
                total_latency_ms=int(row.get("total_latency_ms") or 0),
                total_ttft_ms=int(row.get("total_ttft_ms") or 0),
                ttft_sample_count=int(row.get("ttft_sample_count") or 0),
                total_output_tokens=int(row.get("total_output_tokens") or 0),
                last_updated=now,
            )
        self._store = loaded
        self._historical_loaded_at = now

    def get_provider_metrics(self, provider: str, model: str) -> ProviderMetrics:
        return self._store.get((provider, model), ProviderMetrics())

    def _price_usd_per_1m(self, price: ModelPrice) -> float:
        return (price.input_nano_per_tok + price.output_nano_per_tok) / 1000.0

    def _weights(self, sort: str) -> Tuple[float, float, float]:
        if sort == "price":
            return (0.75, 0.125, 0.125)
        if sort == "throughput":
            return (0.125, 0.75, 0.125)
        if sort == "latency":
            return (0.125, 0.75, 0.125)
        if sort == "reliable":
            return (0.125, 0.125, 0.75)
        return (0.4, 0.3, 0.3)

    def score(self, price: ModelPrice, metrics: ProviderMetrics, sort: str) -> float:
        price_score = 1.0 / (1.0 + self._price_usd_per_1m(price))
        if sort == "latency":
            speed_score = 1.0 / (1.0 + metrics.avg_ttft_ms / 1000.0) if metrics.request_count else 0.5
        else:
            throughput = metrics.throughput_tok_per_sec
            speed_score = throughput / (1.0 + throughput) if metrics.request_count else 0.5
        reliability = metrics.reliability
        wp, ws, wr = self._weights(sort)
        return wp * price_score + ws * speed_score + wr * reliability

    def _sort_by_dict(self, pool: List[ModelPrice], sort: Dict[str, str]) -> List[ModelPrice]:
        result = list(pool)
        for key, direction in reversed(list(sort.items())):
            desc = str(direction).lower() == "desc"
            if key == "price":
                result.sort(key=lambda c: self._price_usd_per_1m(c), reverse=desc)
            elif key == "reliability":
                result.sort(
                    key=lambda c: self.get_provider_metrics(c.provider_name, c.public_model_id).reliability,
                    reverse=desc,
                )
            elif key == "throughput":
                result.sort(
                    key=lambda c: self.get_provider_metrics(c.provider_name, c.public_model_id).throughput_tok_per_sec,
                    reverse=desc,
                )
            elif key == "latency":
                result.sort(
                    key=lambda c: self.get_provider_metrics(c.provider_name, c.public_model_id).avg_ttft_ms,
                    reverse=desc,
                )
        return result

    def rank_providers(self, candidates: List[ModelPrice], selection: ProviderSelection) -> List[ModelPrice]:
        pool = list(candidates)
        if selection.only:
            allowed = set(selection.only)
            pool = [c for c in pool if c.provider_name in allowed]
        if selection.ignore:
            blocked = set(selection.ignore)
            pool = [c for c in pool if c.provider_name not in blocked]
        if not pool:
            return []

        if selection.max_price:
            prompt_cap = selection.max_price.get("prompt")
            completion_cap = selection.max_price.get("completion")
            filtered = []
            for c in pool:
                if prompt_cap is not None and c.input_nano_per_tok / 1000.0 > prompt_cap:
                    continue
                if completion_cap is not None and c.output_nano_per_tok / 1000.0 > completion_cap:
                    continue
                filtered.append(c)
            if filtered:
                pool = filtered

        if selection.preferred_min_throughput is not None or selection.preferred_max_latency is not None:
            filtered = []
            for c in pool:
                m = self.get_provider_metrics(c.provider_name, c.public_model_id)
                if (
                    selection.preferred_min_throughput is not None
                    and m.throughput_tok_per_sec < selection.preferred_min_throughput
                ):
                    continue
                if (
                    selection.preferred_max_latency is not None
                    and m.avg_latency_ms > selection.preferred_max_latency
                ):
                    continue
                filtered.append(c)
            if filtered:
                pool = filtered

        if selection.order:
            index = {name: i for i, name in enumerate(selection.order)}
            pool.sort(key=lambda c: index.get(c.provider_name, len(index)))
            return pool

        sort = selection.sort or self.settings.default_provider_sort
        if isinstance(sort, dict):
            return self._sort_by_dict(pool, sort)

        scored = [
            (self.score(c, self.get_provider_metrics(c.provider_name, c.public_model_id), sort), c)
            for c in pool
        ]
        scored.sort(key=lambda item: item[0], reverse=True)
        ranked = [c for _, c in scored]
        if self.epsilon > 0 and random.random() < self.epsilon:
            random.shuffle(ranked)
        return ranked

    def select_provider(self, candidates: List[ModelPrice], selection: ProviderSelection) -> Optional[ModelPrice]:
        ranked = self.rank_providers(candidates, selection)
        return ranked[0] if ranked else None

