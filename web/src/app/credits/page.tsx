"use client";

import { useCallback, useEffect, useState } from "react";
import { formatTimestamp } from "../format";

type Payment = { id: string; gross_cents: number; tax_cents: number; fee_cents: number; credit_nano: number; status: string; invoice_id: string | null; created_at: string };

export default function CreditsPage() {
  const [balance, setBalance] = useState({ available_usd: "0.000000", held_usd: "0.000000" });
  const [payments, setPayments] = useState<Payment[]>([]);
  const [amount, setAmount] = useState(5);
  const [preview, setPreview] = useState<{ credit_cents: number; fee_cents: number; gross_cents: number; checkout_url: string } | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const response = await fetch("/v1/dashboard/overview", { credentials: "include" });
      if (response.status === 401) { window.location.href = "/auth"; return; }
      if (!response.ok) throw new Error("Failed to load credits");
      const data = await response.json();
      setBalance(data.balance);
      setPayments(data.payments || []);
    } catch (err) { setError(err instanceof Error ? err.message : "Failed to load credits"); }
    finally { setLoading(false); }
  }, []);

  useEffect(() => { void load(); }, [load]);

  async function reviewPayment() {
    setError("");
    setPreview(null);
    try {
      const response = await fetch("/v1/dashboard/checkout", {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ amount_cents: Math.round(amount * 100) }),
      });
      const data = await response.json();
      if (!response.ok) { setError(data?.error?.message || "Failed to create checkout"); return; }
      setPreview(data);
    } catch (error) {
      setError(error instanceof Error ? error.message : "Could not prepare checkout.");
    }
  }

  if (loading) return <div className="app-page"><div className="skeleton skeleton-heading" /><div className="skeleton skeleton-total" /><div className="skeleton skeleton-table" role="status" aria-label="Loading credit statement" /></div>;

  return (
    <div className="app-page">
      <div className="page-heading">
        <div><p className="eyebrow-label">ACCOUNT / STATEMENT</p><h1>Credits</h1><p className="page-lede">Prepaid balance and payment records.</p></div>
        <button className="btn btn-secondary no-print" type="button" onClick={() => window.print()}>Print statement</button>
      </div>
      {error && <div className="page-inline-error" role="alert"><p>{error}</p><button className="button-link" type="button" onClick={() => void load()}>Reload account</button></div>}
      {pending && <div className="notice-warning" role="status">Payment pending</div>}
      <section className="credits-balance" aria-label="Current balance">
        <div className="credits-available"><span className="eyebrow-label">AVAILABLE BALANCE</span><strong className="tape-total-amount">${balance.available_usd}</strong></div>
        <dl><div><dt>Held</dt><dd className="money-number">${balance.held_usd}</dd></div></dl>
      </section>
      <section className="manual-section credits-topup" aria-labelledby="topup-title">
        <p className="eyebrow-label">TOP UP</p>
        <h2 id="topup-title">Add credits</h2>
        <div className="amount-options" aria-label="Credit amount">
          {[5, 20, 50].map((value) => <button key={value} type="button" className={`amount-button ${amount === value ? "selected" : ""}`} onClick={() => { setAmount(value); setPreview(null); }}>${value}</button>)}
          <label>Custom amount<input className="input" type="number" min="5" max="5000" step="0.01" value={amount} onChange={(event) => { setAmount(Number(event.target.value)); setPreview(null); }} /></label>
        </div>
        <button className="btn no-print" disabled={amount < 5 || amount > 5000} onClick={() => void reviewPayment()}>Review payment</button>
        {preview && (
          <div className="payment-preview">
            <dl><dt>Credits</dt><dd>${(preview.credit_cents / 100).toFixed(2)}</dd><dt>Platform fee</dt><dd>${(preview.fee_cents / 100).toFixed(2)}</dd><dt>Total before tax</dt><dd>${(preview.gross_cents / 100).toFixed(2)}</dd></dl>
            <button className="btn no-print" onClick={() => { setPending(true); window.location.href = preview.checkout_url; }}>Continue to payment</button>
          </div>
        )}
      </section>
      <section className="manual-section statement-history" aria-labelledby="payment-history-title">
        <div className="section-heading"><div><p className="eyebrow-label">RECORD / PAYMENTS</p><h2 id="payment-history-title">Payment history</h2></div><span>{payments.length} entries</span></div>
        {payments.length === 0 ? <p className="muted">No payments have been recorded. Review a top-up above to see the exact credit, fee, and tax amounts before checkout.</p> : (
          <div className="table-wrap"><table id="payment-history"><thead><tr><th>Date</th><th className="numeric">Credits</th><th className="numeric">Fee</th><th className="numeric">Tax</th><th>Status</th><th>Invoice</th></tr></thead><tbody>{payments.map((payment) => (
            <tr key={payment.id}><td>{formatTimestamp(payment.created_at)}</td><td className="numeric cost-cell">${(payment.credit_nano / 1_000_000_000).toFixed(9)}</td><td className="numeric">${(payment.fee_cents / 100).toFixed(2)}</td><td className="numeric">${(payment.tax_cents / 100).toFixed(2)}</td><td><span className={payment.status === "paid" ? "status-success" : "status-error"}>{payment.status}</span></td><td>{payment.invoice_id || "-"}</td></tr>
          ))}</tbody></table></div>
        )}
      </section>
    </div>
  );
}
