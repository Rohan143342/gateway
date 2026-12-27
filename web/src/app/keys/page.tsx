"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { formatTimestamp } from "../format";
import { workspaceFetch } from "../workspace-api";

type KeyRow = {
  key_id: string;
  name: string;
  key_prefix: string;
  spent_nano: number;
  spend_limit_nano: number | null;
  expires_at: string | null;
  revoked_at: string | null;
  last_used_at: string | null;
  rpm_limit: number;
  allowed_models?: string[];
};

export default function KeysPage() {
  const [keys, setKeys] = useState<KeyRow[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [created, setCreated] = useState<{ api_key: string; name: string; request_command: string } | null>(null);
  const [copied, setCopied] = useState<"key" | "command" | "">("");
  const [search, setSearch] = useState("");
  const [statusFilter, setStatusFilter] = useState("all");
  const [tab, setTab] = useState("API keys");
  const [baseUrl, setBaseUrl] = useState("https://YOUR_DOMAIN");
  const createRef = useRef<HTMLDialogElement>(null);
  const revokeRef = useRef<HTMLDialogElement>(null);
  const revokeId = useRef("");

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const response = await workspaceFetch("/v1/dashboard/overview");
      if (response.status === 401) { window.location.href = "/auth"; return; }
      if (!response.ok) throw new Error("Failed to load keys");
      setKeys((await response.json()).keys || []);
    } catch (err) { setError(err instanceof Error ? err.message : "Failed to load keys"); }
    finally { setLoading(false); }
  }, []);

  useEffect(() => {
    void load();
    setBaseUrl(window.location.origin);
  }, [load]);

  async function createKey(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const spend = String(form.get("spend") || "");
    const expiry = String(form.get("expiry") || "");
    const rpm = String(form.get("rpm") || "");
    const allowed = String(form.get("models") || "").split(",").map((v) => v.trim()).filter(Boolean);
    setError("");
    try {
      const response = await workspaceFetch("/v1/dashboard/keys", {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: form.get("name"),
          spend_limit_nano: spend ? Math.round(Number(spend) * 1_000_000_000) : null,
          expires_at: expiry || null,
          rpm_limit: rpm ? Number(rpm) : null,
          allowed_models: allowed,
        }),
      });
      const data = await response.json();
      if (!response.ok) { setError(data?.error?.message || "Failed to create key"); return; }
      const requestCommand = `curl ${window.location.origin}/v1/chat/completions \\
  -H "Authorization: Bearer ${data.api_key}" \\
  -H "Content-Type: application/json" \\
  -d '{"model":"gateway/auto","messages":[{"role":"user","content":"Hello"}],"max_tokens":128}'`;
      setCreated({ api_key: data.api_key, name: data.name, request_command: requestCommand });
      setCopied("");
      createRef.current?.close();
    } catch (error) {
      setError(error instanceof Error ? error.message : "Could not create the key. Try again.");
    }
  }

  async function revokeKey() {
    try {
      const response = await workspaceFetch(`/v1/dashboard/keys/${revokeId.current}`, { method: "DELETE" });
      if (!response.ok) { const data = await response.json(); setError(data?.error?.message || "Failed to revoke key"); return; }
      revokeRef.current?.close();
      await load();
    } catch (error) {
      setError(error instanceof Error ? error.message : "Could not revoke the key. Try again.");
    }
  }

  if (loading) return <div className="app-page"><div className="skeleton skeleton-heading" /><div className="skeleton skeleton-table" role="status" aria-label="Loading API keys" /></div>;
  const filteredKeys = keys.filter((key) => {
    const matchesText = `${key.name} ${key.key_prefix}`.toLowerCase().includes(search.toLowerCase());
    const matchesStatus = statusFilter === "all" || (statusFilter === "active" ? !key.revoked_at : Boolean(key.revoked_at));
    return matchesText && matchesStatus;
  });
  const exampleCommand = `curl ${baseUrl}/v1/chat/completions \\
  -H "Authorization: Bearer sk-gw-YOUR_API_KEY" \\
  -H "Content-Type: application/json" \\
  -d '{"model":"gateway/auto","messages":[{"role":"user","content":"Hello"}],"max_tokens":128}'`;

  return (
    <div className="app-page keys-page">
      <div className="page-heading">
        <div><h1>Keys</h1><p className="page-lede">Create and manage workspace API keys.</p></div>
        <button className="btn" onClick={() => createRef.current?.showModal()}>Create key</button>
      </div>
      <nav className="feature-tabs" aria-label="Key sections"><button type="button" aria-current={tab === "API keys" ? "page" : undefined} onClick={() => setTab("API keys")}>API keys</button><button type="button" aria-current={tab === "Settings" ? "page" : undefined} onClick={() => setTab("Settings")}>Settings</button></nav>
      {error && <div className="notice-error" role="alert">{error}</div>}
      {created && (
        <div className="notice-success key-result" role="status">
          <div><strong>{created.name}</strong><p>Copy this key now. It will not be shown again.</p></div>
          <code>{created.api_key}</code>
          <button className="btn" onClick={async () => {
            try { await navigator.clipboard.writeText(created.api_key); setCopied("key"); }
            catch { setError("Could not copy the key. Select it and copy it manually."); }
          }}>{copied === "key" ? "Copied" : "Copy key"}</button>
          <pre className="key-command"><code>{created.request_command}</code></pre>
          <button className="btn btn-secondary" onClick={async () => {
            try { await navigator.clipboard.writeText(created.request_command); setCopied("command"); }
            catch { setError("Could not copy the request command. Select it and copy it manually."); }
          }}>{copied === "command" ? "Copied" : "Copy request command"}</button>
        </div>
      )}
      {tab === "API keys" ? <div className="filter-bar">
        <label>Search keys<input className="input" value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Name or prefix" /></label>
        <label>Status<select className="select" value={statusFilter} onChange={(event) => setStatusFilter(event.target.value)}><option value="all">All</option><option value="active">Active</option><option value="revoked">Revoked</option></select></label>
      </div> : null}
      {tab === "API keys" ? <section className="card">
        {filteredKeys.length === 0 ? (
          <div className="empty-inline key-empty-state">
            <p className="eyebrow-label">KEY REGISTER / EMPTY</p>
            <h2>{keys.length ? "No keys match these filters." : "No API keys yet."}</h2>
            <p>{keys.length ? "Change the search or status filter." : "Create a key, add credits, then send this request to the gateway."}</p>
            {!keys.length && <><pre className="key-command"><code>{exampleCommand}</code></pre><Link className="button-link" href="/credits">Add credits</Link></>}
          </div>
        ) : (
          <div className="table-wrap">
            <table>
              <thead><tr><th>Name</th><th>Key</th><th>Tags</th><th>Guardrails</th><th>Expires</th><th>Last used</th><th>Credits</th><th>BYOK</th><th className="numeric">Total</th><th>Limit</th><th>Status</th><th></th></tr></thead>
              <tbody>
                {filteredKeys.map((key) => (
                  <tr key={key.key_id}>
                    <td>{key.name}</td>
                    <td><code>{key.key_prefix}...</code></td>
                    <td>-</td>
                    <td>{key.allowed_models?.length ? key.allowed_models.join(", ") : "Any priced model"}<br /><span className="muted">{key.rpm_limit} requests/minute</span></td>
                    <td>{key.expires_at ? formatTimestamp(key.expires_at) : "Never"}</td>
                    <td>{key.last_used_at ? formatTimestamp(key.last_used_at) : "Never"}</td>
                    <td>-</td>
                    <td>No</td>
                    <td className="numeric cost-cell">${(key.spent_nano / 1_000_000_000).toFixed(9)}</td>
                    <td>{key.spend_limit_nano === null ? "No limit" : <><span>${(key.spend_limit_nano / 1_000_000_000).toFixed(6)}</span><progress max={Math.max(key.spend_limit_nano, 1)} value={Math.min(key.spent_nano, key.spend_limit_nano)} aria-label={`${key.name} spend limit usage`} /></>}</td>
                    <td><span className={key.revoked_at ? "status-error" : "status-success"}>{key.revoked_at ? "Revoked" : "Active"}</span></td>
                    <td>{!key.revoked_at && <button className="button-link danger-link" onClick={() => { revokeId.current = key.key_id; revokeRef.current?.showModal(); }}>Revoke</button>}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        <footer className="pagination">{filteredKeys.length} keys</footer>
      </section> : <section className="card"><h2>Key defaults</h2><p className="muted">Key limits, expiry, and model restrictions are set when each key is created. Key tags and BYOK routing are not available.</p></section>}

      <dialog ref={createRef} className="dialog" aria-labelledby="create-key-title">
        <form method="dialog" onSubmit={createKey}>
          <div className="dialog-heading"><h2 id="create-key-title">Create key</h2><button type="button" className="icon-button" aria-label="Close" onClick={() => createRef.current?.close()}>×</button></div>
          <label>Name<input className="input" name="name" required maxLength={80} defaultValue="Production key" /></label>
          <label>Spend limit USD (optional)<input className="input" name="spend" type="number" min="0" step="0.000001" /></label>
          <label>Expiry (optional)<input className="input" name="expiry" type="datetime-local" /></label>
          <label>Rate limit (requests/minute)<input className="input" name="rpm" type="number" min="1" step="1" placeholder="Use account default" /></label>
          <label>Allowed models (optional)<input className="input" name="models" placeholder="openai/gpt-5.4-mini" /></label>
          <div className="dialog-actions"><button type="button" className="btn btn-secondary" onClick={() => createRef.current?.close()}>Cancel</button><button className="btn" type="submit">Create key</button></div>
        </form>
      </dialog>

      <dialog ref={revokeRef} className="dialog" aria-labelledby="revoke-key-title">
        <form method="dialog" onSubmit={(event) => { event.preventDefault(); void revokeKey(); }}>
          <h2 id="revoke-key-title">Revoke key?</h2>
          <p>Requests using this key will fail immediately.</p>
          <div className="dialog-actions"><button type="button" className="btn btn-secondary" onClick={() => revokeRef.current?.close()}>Cancel</button><button className="btn btn-danger" type="submit">Revoke key</button></div>
        </form>
      </dialog>
    </div>
  );
}
