"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { formatTimestamp } from "../format";
import { workspaceFetch } from "../workspace-api";

type Provider = { provider_name: string; created_at?: string; updated_at?: string };
type CatalogResponse = { data?: Array<{ provider?: string }> };
type ProviderState = "all" | "configured" | "not-configured";

export default function ByokPage() {
  const [providers, setProviders] = useState<Provider[]>([]);
  const [catalogProviders, setCatalogProviders] = useState<string[]>([]);
  const [encryptionConfigured, setEncryptionConfigured] = useState(false);
  const [routingEnabled, setRoutingEnabled] = useState(false);
  const [togglingRouting, setTogglingRouting] = useState(false);
  const [search, setSearch] = useState("");
  const [providerState, setProviderState] = useState<ProviderState>("all");
  const [providerName, setProviderName] = useState("");
  const [secret, setSecret] = useState("");
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [catalogError, setCatalogError] = useState("");
  const [dialogError, setDialogError] = useState("");
  const [message, setMessage] = useState("");
  const dialogRef = useRef<HTMLDialogElement>(null);
  const triggerRef = useRef<HTMLElement | null>(null);
  const secretRef = useRef<HTMLInputElement>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    setCatalogError("");
    try {
      const response = await workspaceFetch("/v1/workspace/byok");
      if (response.status === 401) { window.location.href = "/auth"; return; }
      if (!response.ok) throw new Error("Could not load provider connections.");
      const data = await response.json();
      setProviders(Array.isArray(data.data) ? data.data : []);
      setEncryptionConfigured(Boolean(data.encryption_configured));
      setRoutingEnabled(Boolean(data.routing_enabled));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load provider connections.");
    }

    try {
      const response = await workspaceFetch("/v1/catalog?limit=2000&offset=0");
      if (!response.ok) throw new Error("Provider catalog is unavailable.");
      const data: CatalogResponse = await response.json();
      const names = new Set((data.data || [])
        .map((item) => item.provider?.trim().toLowerCase())
        .filter((name): name is string => Boolean(name)));
      setCatalogProviders(Array.from(names).sort());
    } catch (err) {
      setCatalogError(err instanceof Error ? err.message : "Provider catalog is unavailable.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void load(); }, [load]);

  const configured = useMemo(() => new Map(
    providers.map((provider) => [provider.provider_name.toLowerCase(), provider]),
  ), [providers]);
  const visibleProviders = useMemo(() => {
    const allNames = new Set([...catalogProviders, ...configured.keys()]);
    const needle = search.trim().toLowerCase();
    return Array.from(allNames)
      .filter((name) => !needle || name.includes(needle))
      .filter((name) => providerState === "all"
        || (providerState === "configured" ? configured.has(name) : !configured.has(name)))
      .sort();
  }, [catalogProviders, configured, providerState, search]);

  function openConfigure(name: string, trigger: HTMLElement) {
    triggerRef.current = trigger;
    setProviderName(name);
    setSecret("");
    setDialogError("");
    dialogRef.current?.showModal();
    window.setTimeout(() => secretRef.current?.focus(), 0);
  }

  function closeConfigure() {
    dialogRef.current?.close();
    triggerRef.current?.focus();
  }

  async function save(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setSaving(true);
    setDialogError("");
    setError("");
    setMessage("");
    try {
      const response = await workspaceFetch(`/v1/workspace/byok/${encodeURIComponent(providerName)}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ api_key: secret }),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data?.error?.message || "Could not save provider key.");
      setSecret("");
      closeConfigure();
      setMessage(`${providerName} key saved. The secret will not be shown again.`);
      await load();
    } catch (err) {
      setDialogError(err instanceof Error ? err.message : "Could not save provider key.");
    } finally {
      setSaving(false);
    }
  }

  async function remove(provider: Provider) {
    if (!window.confirm(`Remove the ${provider.provider_name} provider key?`)) return;
    setError("");
    setMessage("");
    try {
      const response = await workspaceFetch(`/v1/workspace/byok/${encodeURIComponent(provider.provider_name)}`, { method: "DELETE" });
      const data = await response.json();
      if (!response.ok) throw new Error(data?.error?.message || "Could not remove provider key.");
      setMessage(`${provider.provider_name} key removed.`);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not remove provider key.");
    }
  }

  async function toggleRouting() {
    setTogglingRouting(true);
    setError("");
    setMessage("");
    try {
      const response = await workspaceFetch("/v1/workspace/byok/routing", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled: !routingEnabled }),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data?.error?.message || "Could not update BYOK routing.");
      setRoutingEnabled(Boolean(data.routing_enabled));
      setMessage(data.routing_enabled ? "BYOK-only routing enabled." : "BYOK-only routing disabled.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not update BYOK routing.");
    } finally {
      setTogglingRouting(false);
    }
  }

  return (
    <div className="app-page">
      <div className="page-heading">
        <div>
          <h1>BYOK</h1>
          <p className="page-lede">Store provider credentials for this workspace. Secrets are encrypted and never returned.</p>
        </div>
        <button
          className="btn"
          type="button"
          disabled={!encryptionConfigured}
          onClick={(event) => openConfigure("", event.currentTarget)}
        >
          Configure provider
        </button>
      </div>

      {!encryptionConfigured && (
        <p className="notice-error" role="status">
          Provider key storage is unavailable until BYOK_ENCRYPTION_KEY is configured by the deployment.
        </p>
      )}
      {error && <p className="notice-error" role="alert">{error}</p>}
      {message && <p className="notice-success" role="status">{message}</p>}

      <section className="card byok-routing">
        <div>
          <h2>BYOK-only routing</h2>
          <p className="muted">When enabled, chat requests use stored workspace keys and providers without a key are skipped.</p>
        </div>
        <label className="checkbox-row">
          <input
            type="checkbox"
            checked={routingEnabled}
            disabled={!encryptionConfigured || togglingRouting}
            onChange={() => void toggleRouting()}
            aria-label="Enable BYOK-only routing"
          />
          <span>{routingEnabled ? "Enabled" : "Disabled"}</span>
        </label>
      </section>

      <section className="card">
        <div className="section-heading">
          <div><h2>Providers</h2><p className="muted">Provider keys are scoped to this workspace.</p></div>
          <button className="btn btn-secondary" type="button" onClick={() => void load()}>Refresh</button>
        </div>
        <div className="byok-filters">
          <label>Search providers
            <input className="input" type="search" value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Search by provider" />
          </label>
          <label>Configuration
            <select className="select" value={providerState} onChange={(event) => setProviderState(event.target.value as ProviderState)}>
              <option value="all">All providers</option>
              <option value="configured">Configured</option>
              <option value="not-configured">Not configured</option>
            </select>
          </label>
        </div>
        {catalogError && <p className="muted" role="status">{catalogError} Showing saved providers only.</p>}
        {loading ? <div className="page-state" role="status">Loading providers</div> : visibleProviders.length === 0 ? (
          <div className="empty-inline">
            <h3>{search ? "No matching providers" : "No providers found"}</h3>
            <p>{search ? "Try another provider name." : "Providers appear here when the model catalog has entries."}</p>
          </div>
        ) : (
          <div className="table-wrap">
            <table>
              <thead><tr><th>Provider</th><th>Status</th><th>Key last updated</th><th>Secret</th><th></th></tr></thead>
              <tbody>
                {visibleProviders.map((name) => {
                  const provider = configured.get(name);
                  return (
                    <tr key={name}>
                      <td><code>{name}</code></td>
                      <td>{provider ? <span className="status-success">Configured</span> : <span className="muted">Not configured</span>}</td>
                      <td>{provider?.updated_at ? formatTimestamp(provider.updated_at) : "-"}</td>
                      <td>{provider ? "Hidden" : "-"}</td>
                      <td className="byok-actions">
                        <button
                          className="button-link"
                          type="button"
                          disabled={!encryptionConfigured}
                          onClick={(event) => openConfigure(name, event.currentTarget)}
                        >
                          {provider ? "Replace key" : "Configure"}
                        </button>
                        {provider && <button className="button-link danger-link" type="button" onClick={() => void remove(provider)}>Remove</button>}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <dialog ref={dialogRef} className="dialog" aria-labelledby="byok-dialog-title" aria-describedby="byok-dialog-description">
        <form onSubmit={save}>
          <div className="dialog-heading">
            <h2 id="byok-dialog-title">{configured.has(providerName.toLowerCase()) ? "Replace provider key" : "Configure provider"}</h2>
            <button className="icon-button" type="button" aria-label="Close dialog" onClick={closeConfigure}>×</button>
          </div>
          <label>Provider identifier
            <input
              className="input"
              value={providerName}
              onChange={(event) => setProviderName(event.target.value)}
              required
              maxLength={80}
              pattern="[A-Za-z0-9][A-Za-z0-9._\\x2d]{0,79}"
              placeholder="provider-name"
              autoComplete="off"
            />
          </label>
          <label>Provider API key
            <input
              ref={secretRef}
              className="input"
              type="password"
              autoComplete="new-password"
              value={secret}
              onChange={(event) => setSecret(event.target.value)}
              required
              minLength={8}
              maxLength={4096}
            />
          </label>
          <p id="byok-dialog-description" className="muted">The server encrypts this secret before storage. It cannot be viewed or copied after saving.</p>
          {dialogError && <p className="notice-error" role="alert">{dialogError}</p>}
          <div className="dialog-actions">
            <button className="btn btn-secondary" type="button" onClick={closeConfigure}>Cancel</button>
            <button className="btn" type="submit" disabled={saving || !secret.trim()}>{saving ? "Saving" : "Save key"}</button>
          </div>
        </form>
      </dialog>
    </div>
  );
}
