"use client";

import { useEffect, useState } from "react";
import { workspaceFetch } from "../workspace-api";

type Preset = {
  name: string;
  model: string;
  system_prompt: string | null;
  parameters: Record<string, unknown>;
  version?: number;
};

const EMPTY: Preset = { name: "", model: "", system_prompt: "", parameters: {} };

export default function PresetsPage() {
  const [presets, setPresets] = useState<Preset[]>([]);
  const [form, setForm] = useState<Preset>(EMPTY);
  const [parametersText, setParametersText] = useState('{\n  "temperature": 0.2,\n  "max_tokens": 512\n}');
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");

  async function load() {
    setLoading(true);
    setError("");
    try {
      const response = await workspaceFetch("/v1/workspace/presets");
      if (response.status === 401) { window.location.href = "/auth"; return; }
      if (!response.ok) throw new Error("Could not load presets.");
      const data = await response.json();
      setPresets(data.data || []);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load presets.");
    } finally { setLoading(false); }
  }
  useEffect(() => { void load(); }, []);

  async function save(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setSaving(true);
    setError("");
    setMessage("");
    let parameters: Record<string, unknown>;
    try {
      parameters = JSON.parse(parametersText);
      if (!parameters || Array.isArray(parameters) || typeof parameters !== "object") throw new Error();
    } catch {
      setError("Parameters must be a JSON object.");
      setSaving(false);
      return;
    }
    try {
      const response = await workspaceFetch(`/v1/workspace/presets/${encodeURIComponent(form.name)}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...form, parameters }),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data?.error?.message || "Could not save preset.");
      setMessage("Preset saved.");
      setForm(EMPTY);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save preset.");
    } finally { setSaving(false); }
  }

  async function remove(name: string) {
    setError("");
    try {
      const response = await workspaceFetch(`/v1/workspace/presets/${encodeURIComponent(name)}`, { method: "DELETE" });
      if (!response.ok) throw new Error("Could not delete preset.");
      setMessage("Preset deleted.");
      await load();
    } catch (err) { setError(err instanceof Error ? err.message : "Could not delete preset."); }
  }

  function edit(preset: Preset) {
    setForm({ ...preset });
    setParametersText(JSON.stringify(preset.parameters || {}, null, 2));
    setMessage("");
  }

  return <div className="app-page">
    <div className="page-heading"><div><h1>Presets</h1><p className="page-lede">Reusable request settings. Call a preset with model "@preset/name".</p></div></div>
    {error && <p className="notice-error" role="alert">{error}</p>}
    {message && <p className="notice-success" role="status">{message}</p>}
    {loading ? <div className="page-state" role="status">Loading presets</div> : (
      <>
        <section className="card">
          <div className="section-heading"><h2>Saved presets</h2><span>{presets.length} presets</span></div>
          {presets.length === 0 ? <div className="empty-inline"><h3>No presets</h3><p>Create a preset to reuse a model and request parameters.</p></div> : (
            <div className="table-wrap"><table><thead><tr><th>Name</th><th>Model</th><th>Parameters</th><th>Version</th><th></th></tr></thead>
              <tbody>{presets.map((preset) => <tr key={preset.name}>
                <td><code>@preset/{preset.name}</code></td><td><code>{preset.model}</code></td>
                <td>{Object.keys(preset.parameters || {}).join(", ") || "None"}</td><td>{preset.version ?? 1}</td>
                <td><button className="button-link" type="button" onClick={() => edit(preset)}>Edit</button><button className="button-link danger-link" type="button" onClick={() => void remove(preset.name)}>Delete</button></td>
              </tr>)}</tbody>
            </table></div>
          )}
        </section>
        <form className="card settings-form" onSubmit={save}>
          <h2>{form.name ? `Edit ${form.name}` : "New preset"}</h2>
          <label>Name<input className="input" value={form.name} onChange={(event) => setForm({ ...form, name: event.target.value })} required maxLength={80} /></label>
          <label>Model<input className="input" value={form.model} onChange={(event) => setForm({ ...form, model: event.target.value })} required maxLength={128} placeholder="openai/gpt-5.4-mini" /></label>
          <label>System prompt<textarea className="input" rows={4} value={form.system_prompt || ""} onChange={(event) => setForm({ ...form, system_prompt: event.target.value })} maxLength={10000} /></label>
          <label>Parameters (JSON)<textarea className="input" rows={8} value={parametersText} onChange={(event) => setParametersText(event.target.value)} spellCheck={false} /></label>
          <p className="muted">Only supported request parameters are accepted. Model and messages cannot be overridden.</p>
          <div className="action-row"><button className="btn" type="submit" disabled={saving}>{saving ? "Saving" : "Save preset"}</button>
            {form.name && <button className="btn btn-secondary" type="button" onClick={() => { setForm(EMPTY); setParametersText('{\n  "temperature": 0.2,\n  "max_tokens": 512\n}'); }}>Cancel edit</button>}
          </div>
        </form>
      </>
    )}
  </div>;
}
