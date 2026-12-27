"use client";

import { useEffect, useState } from "react";
import { workspaceFetch } from "../workspace-api";

type Guardrails = { allowed_models: string[]; monthly_budget_nano: number | null };

export default function GuardrailsPage() {
  const [value, setValue] = useState<Guardrails | null>(null);
  const [models, setModels] = useState("");
  const [budget, setBudget] = useState("");
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");

  async function load() {
    setLoading(true);
    setError("");
    try {
      const response = await workspaceFetch("/v1/workspace/guardrails");
      if (response.status === 401) { window.location.href = "/auth"; return; }
      if (!response.ok) throw new Error("Could not load guardrails.");
      const data: Guardrails = await response.json();
      setValue(data);
      setModels(data.allowed_models.join("\n"));
      setBudget(data.monthly_budget_nano === null ? "" : String(data.monthly_budget_nano / 1_000_000_000));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load guardrails.");
    } finally { setLoading(false); }
  }

  useEffect(() => { void load(); }, []);

  async function save(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setSaving(true);
    setError("");
    setMessage("");
    const modelList = models.split(/\r?\n/).map((model) => model.trim()).filter(Boolean);
    const budgetNumber = budget.trim() ? Number(budget) : null;
    if (budgetNumber !== null && (!Number.isFinite(budgetNumber) || budgetNumber < 0)) {
      setError("Enter a non-negative monthly budget.");
      setSaving(false);
      return;
    }
    try {
      const response = await workspaceFetch("/v1/workspace/guardrails", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          allowed_models: modelList,
          monthly_budget_nano: budgetNumber === null ? null : Math.round(budgetNumber * 1_000_000_000),
        }),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data?.error?.message || "Could not save guardrails.");
      setValue(data);
      setMessage("Guardrails saved.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save guardrails.");
    } finally { setSaving(false); }
  }

  return <div className="app-page">
    <div className="page-heading"><div><h1>Guardrails</h1><p className="page-lede">Workspace budgets and model access are enforced before a request hold.</p></div></div>
    <nav className="feature-tabs" aria-label="Guardrail sections"><button type="button" aria-current="page">Guardrails</button><button type="button" disabled title="Key assignments are managed in Keys">Assignments</button></nav>
    {loading ? <div className="page-state" role="status">Loading guardrails</div> : error && !value ? <div className="page-state"><p role="alert">{error}</p><button className="btn" type="button" onClick={() => void load()}>Try again</button></div> : (
      <form className="card settings-form" onSubmit={save}>
        {error && <p className="notice-error" role="alert">{error}</p>}
        {message && <p className="notice-success" role="status">{message}</p>}
        <label>Monthly budget (USD)
          <input className="input" type="number" min="0" step="0.000001" value={budget} onChange={(event) => setBudget(event.target.value)} placeholder="No limit" />
        </label>
        <p className="muted">An empty value means no workspace budget. Holds include pending requests.</p>
        <label>Allowed models <span className="muted">(one model ID per line; empty allows all priced models)</span>
          <textarea className="input" rows={8} value={models} onChange={(event) => setModels(event.target.value)} placeholder="openai/gpt-5.4-mini" />
        </label>
        <button className="btn" type="submit" disabled={saving}>{saving ? "Saving" : "Save guardrails"}</button>
      </form>
    )}
  </div>;
}
