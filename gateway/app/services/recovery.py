"""Background crash-recovery reaper for expired in-flight usage holds."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

logger = logging.getLogger("gateway.recovery")


async def run_hold_reaper_loop(store, interval_seconds: float, stop_event: asyncio.Event) -> None:
    """Periodically recover orphaned HELD rows whose expires_at timestamp has elapsed."""
    while not stop_event.is_set():
        try:
            recovered = await store.recover_expired_holds(limit=100)
            if recovered > 0:
                logger.warning("Recovered %d expired in-flight usage holds", recovered)
        except Exception as exc:
            logger.error("Hold recovery sweep failed: %s", repr(exc))

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval_seconds)
        except asyncio.TimeoutError:
            continue


async def run_request_log_retention_loop(store, interval_seconds: float, stop_event: asyncio.Event) -> None:
    """Periodically delete request logs older than each user's configured retention period."""
    while not stop_event.is_set():
        try:
            deleted = await store.purge_expired_request_logs()
            if deleted > 0:
                logger.info("Purged %d request logs past user retention periods", deleted)
        except Exception as exc:
            logger.error("Request-log retention sweep failed: %s", repr(exc))

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval_seconds)
        except asyncio.TimeoutError:
            continue


async def run_alert_delivery_loop(
    store,
    email_sender,
    interval_seconds: float,
    stop_event: asyncio.Event,
) -> None:
    """Evaluate workspace alert rules and deliver each 15-minute firing once."""
    while not stop_event.is_set():
        try:
            now = datetime.now(timezone.utc)
            events = await store.evaluate_workspace_alert_rules(now)
            for event in events:
                to_email = event.get("to_email")
                if not to_email:
                    continue
                await email_sender.send(
                    to_email=str(to_email),
                    subject=f"Workspace alert: {event['metric']} threshold triggered",
                    text_body=(
                        f"Metric: {event['metric']}\n"
                        f"Observed: {event['observed_value']}\n"
                        f"Threshold: {event['comparator']} {event['threshold']}\n"
                        f"Triggered at: {event['fired_at'].isoformat() if hasattr(event['fired_at'], 'isoformat') else event['fired_at']}\n"
                    ),
                )
                await store.mark_workspace_alert_delivered(event["id"], datetime.now(timezone.utc))
        except Exception as exc:
            logger.error("Alert delivery sweep failed: %s", repr(exc))

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval_seconds)
        except asyncio.TimeoutError:
            continue
