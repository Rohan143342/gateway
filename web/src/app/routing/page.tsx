"use client";

import { useEffect, useState } from "react";
import { workspaceFetch } from "../workspace-api";

type Routing = {
  default_model?: string | null;
  fallback_models?: string[];
  allowed_models?: string[];
  monthly_budget_nano?: number | null;
  store_content?: boolean;
  webhook_url?: string | null;
  routing_sort?: string | null;
  default_service_tier?: string | null;
  allowed_service_tiers?: string[];
};

export default function RoutingPage() {
  const [routing, setRouting] = useState<Routing>({});
  const [fallbacks, setFallbacks] = useState("");
  const [tiers, setTiers] = useState("");
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");

  useEffect(() => {
    workspaceFetch("/v1/workspace/routing").then(async (response) => {
      if (response.status === 401) { window.location.href = "/auth"; return; }
      if (!response.ok) throw new Error("Could not load routing settings.");
      const data: Routing = await response.json();
      setRouting(data);
      setFallbacks((data.fallback_models || []).join("\n"));
      setTiers((data.allowed_service_tiers || []).join("\n"));
    }).catch((err) => setError(err instanceof Error ? err.message : "Could not load routing settings."))
      .finally(() => setLoading(false));
  }, []);

  async function save(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setSaving(true);
    setError("");
    setMessage("");
    const form = new FormData(event.currentTarget);
    const fallbackList = fallbacks.split(/\r?\n/).map((value) => value.trim()).filter(Boolean);
    const tierList = tiers.split(/\r?\n/).map((value) => value.trim()).filter(Boolean);
    try {
      const response = await workspaceFetch("/v1/workspace/routing", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          default_model: String(form.get("default_model") || "").trim() || null,
          fallback_models: fallbackList,
          allowed_models: routing.allowed_models || [],
          monthly_budget_nano: routing.monthly_budget_nano ?? null,
          store_content: routing.store_content ?? false,
          webhook_url: routing.webhook_url || null,
          routing_sort: form.get("routing_sort"),
          default_service_tier: String(form.get("default_service_tier") || "").trim() || null,
          allowed_service_tiers: tierList,
        }),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data?.error?.message || "Could not save routing settings.");
      setRouting(data);
      setMessage("Routing settings saved.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save routing settings.");
    } finally { setSaving(false); }
  }

  if (loading) return <div className="page-state" role="status">Loading routing</div>;
  return <div className="app-page">
    <div className="page-heading"><div><h1>Routing</h1><p className="page-lede">Gateway Auto chooses a live, priced model per chat request. Workspace, account, and key allowlists still apply; each request is priced before a hold.</p></div></div>
    {error && <p className="notice-error" role="alert">{error}</p>}
    {message && <p className="notice-success" role="status">{message}</p>}
    <form className="card settings-form" onSubmit={save}>
      <label>Default model
        <input className="input" name="default_model" defaultValue={routing.default_model || "gateway/auto"} placeholder="gateway/auto" />
        <span className="muted">Use <code>gateway/auto</code> to choose an eligible live model for each chat request. It respects model limits, provider preferences, price caps, and workspace, account, and key policies.</span>
      </label>
      <label>Fallback models <span className="muted">(one model ID per line; used when a configured default model cannot be resolved)</span>
        <textarea className="input" rows={5} value={fallbacks} onChange={(event) => setFallbacks(event.target.value)} />
      </label>
      <label>Default provider sort
        <select className="select" name="routing_sort" defaultValue={routing.routing_sort || "balanced"}>
          <option value="balanced">Balanced</option><option value="price">Price</option><option value="throughput">Throughput</option><option value="latency">Latency</option>
        </select>
      </label>
      <label>Default service tier
        <input className="input" name="default_service_tier" defaultValue={routing.default_service_tier || ""} />
      </label>
      <label>Allowed service tiers <span className="muted">(one per line)</span>
        <textarea className="input" rows={3} value={tiers} onChange={(event) => setTiers(event.target.value)} />
      </label>
      <button className="btn" type="submit" disabled={saving}>{saving ? "Saving" : "Save routing"}</button>
    </form>
  </div>;
}
