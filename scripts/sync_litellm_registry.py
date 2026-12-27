#!/usr/bin/env python
"""Sync the pinned LiteLLM pricing/capability snapshot as unapproved discoveries."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "gateway"))

from app.services.catalog_registry import (  # noqa: E402
    build_discovery_candidates,
    chunked,
)

LITELLM_LOCK = PROJECT_ROOT / "litellm" / "requirements.lock"
BATCH_SIZE = 100


def read_locked_litellm_version() -> str:
    lock_text = LITELLM_LOCK.read_text(encoding="utf-8")
    match = re.search(r"^litellm==([0-9]+\.[0-9]+\.[0-9]+)\s", lock_text, re.MULTILINE)
    if not match:
        raise RuntimeError("Could not find a pinned LiteLLM version in litellm/requirements.lock")
    return match.group(1)


def fetch_registry(version: str) -> dict:
    url = f"https://raw.githubusercontent.com/BerriAI/litellm/v{version}/model_prices_and_context_window.json"
    request = Request(url, headers={"User-Agent": "gateway-catalog-discovery/1.0"})
    for attempt in range(3):
        try:
            with urlopen(request, timeout=60) as response:
                if response.status != 200:
                    raise RuntimeError(f"LiteLLM registry fetch failed with HTTP {response.status}")
                payload = json.load(response)
            break
        except HTTPError as exc:
            if exc.code < 500 or attempt == 2:
                raise RuntimeError(f"LiteLLM registry fetch failed with HTTP {exc.code}") from exc
            time.sleep(2**attempt)
        except URLError as exc:
            if attempt == 2:
                raise RuntimeError("LiteLLM registry could not be reached after three attempts") from exc
            time.sleep(2**attempt)
    if not isinstance(payload, dict):
        raise RuntimeError("LiteLLM registry response was not a JSON object")
    return payload


def post_batch(gateway_url: str, admin_token: str, models: list[dict]) -> tuple[int, int]:
    url = f"{gateway_url.rstrip('/')}/v1/admin/model-catalog/discoveries"
    body = json.dumps({"models": models}, separators=(",", ":")).encode("utf-8")
    request = Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "X-Admin-Token": admin_token,
        },
        method="POST",
    )
    try:
        with urlopen(request, timeout=30) as response:
            result = json.load(response)
    except HTTPError as exc:
        raise RuntimeError(f"Catalog discovery API returned HTTP {exc.code}") from exc
    except URLError as exc:
        raise RuntimeError("Catalog discovery API could not be reached") from exc

    recorded = result.get("recorded")
    calibrated = result.get("calibrated", 0)
    activated = result.get("activated")
    if recorded != len(models) or activated != 0:
        raise RuntimeError("Catalog discovery API returned unexpected counts")
    return recorded, int(calibrated)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Fetch and count discovery candidates without sending them to the gateway",
    )
    args = parser.parse_args()

    version = read_locked_litellm_version()
    registry = fetch_registry(version)
    candidates = build_discovery_candidates(registry, version)
    if not candidates:
        raise RuntimeError("No candidates matched the configured provider families")

    if args.dry_run:
        counts: dict[str, int] = {}
        for candidate in candidates:
            provider = candidate["provider_name"]
            counts[provider] = counts.get(provider, 0) + 1
        valid_metadata_entries = sum(isinstance(metadata, dict) for metadata in registry.values())
        priced_candidates = sum(
            "input_cost_per_token" in candidate.get("registry_pricing", {})
            and "output_cost_per_token" in candidate.get("registry_pricing", {})
            for candidate in candidates
        )
        print(
            f"LiteLLM {version}: {valid_metadata_entries} registry records with metadata; "
            f"{len(candidates)} discovery candidates; {priced_candidates} with published token rates; "
            "no models activated."
        )
        for provider in sorted(counts):
            print(f"{provider}: {counts[provider]}")
        return

    admin_token = os.environ.get("ADMIN_BOOTSTRAP_TOKEN", "").strip()
    if not admin_token:
        raise RuntimeError("Set ADMIN_BOOTSTRAP_TOKEN in the environment; do not pass it on the command line")

    gateway_url = os.environ.get("CATALOG_SYNC_URL", "http://127.0.0.1:8000")
    recorded = 0
    calibrated = 0
    for batch in chunked(candidates, BATCH_SIZE):
        batch_recorded, batch_calibrated = post_batch(gateway_url, admin_token, batch)
        recorded += batch_recorded
        calibrated += batch_calibrated
    print(
        f"LiteLLM {version}: recorded {recorded} registry snapshots, calibrated "
        f"{calibrated} existing healthy deployments; no models activated."
    )


if __name__ == "__main__":
    main()
