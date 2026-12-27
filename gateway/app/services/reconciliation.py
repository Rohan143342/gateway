"""Daily UTC provider invoice reconciliation service."""

from __future__ import annotations

from datetime import date
from typing import Any, Dict, List


async def run_daily_reconciliation(
    store: Any,
    report_date: date,
    provider_invoices_nano: Dict[str, int],
    tolerance_nano: int,
) -> List[Dict[str, Any]]:
    """Compare UTC daily gateway provider base costs against provider invoice totals."""
    rows = await store.get_daily_provider_costs(report_date)
    by_provider = {r["provider_name"]: r for r in rows}
    all_providers = sorted(set(by_provider.keys()) | set(provider_invoices_nano.keys()))

    results: List[Dict[str, Any]] = []
    for provider in all_providers:
        agg = by_provider.get(
            provider,
            {"request_count": 0, "gateway_base_cost_nano": 0, "gateway_billed_nano": 0},
        )
        base_nano = int(agg["gateway_base_cost_nano"])
        billed_nano = int(agg["gateway_billed_nano"])
        invoice_nano = int(provider_invoices_nano.get(provider, 0))
        delta_nano = invoice_nano - base_nano
        status = "matched" if abs(delta_nano) <= tolerance_nano else "discrepancy"
        report = await store.upsert_reconciliation_report(
            provider_name=provider,
            report_date=report_date,
            gateway_base_cost_nano=base_nano,
            gateway_billed_nano=billed_nano,
            provider_invoice_nano=invoice_nano,
            delta_nano=delta_nano,
            status=status,
            details={"request_count": int(agg["request_count"]), "tolerance_nano": tolerance_nano},
        )
        results.append(report)
    return results
