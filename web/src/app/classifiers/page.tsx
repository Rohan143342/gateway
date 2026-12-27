"use client";

import { useEffect, useState } from "react";
import { workspaceFetch } from "../workspace-api";

type Rule = { id: string; name: string; rule: Record<string, unknown>; tags: string[]; enabled: boolean; created_at: string };

export default function ClassifiersPage() {
  const [rules, setRules] = useState<Rule[]>([]);
  const [name, setName] = useState("");
  const [ruleText, setRuleText] = useState('{\n  "type": "tag"\n}');
  const [tagsText, setTagsText] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [saving, setSaving] = useState(false);

  async function load() {
    setLoading(true);
    setError("");
    try {
      const response = await workspaceFetch("/v1/workspace/classifiers");
      if (response.status === 401) { window.location.href = "/auth"; return; }
      if (!response.ok) throw new Error("Could not load classifier rules.");
      setRules((await response.json()).data || []);
    } catch (err) { setError(err instanceof Error ? err.message : "Could not load classifier rules."); }
    finally { setLoading(false); }
  }
  useEffect(() => { void load(); }, []);

  async function save(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setMessage("");
    let rule: Record<string, unknown>;
    try {
      rule = JSON.parse(ruleText);
      if (!rule || Array.isArray(rule) || typeof rule !== "object") throw new Error();
    } catch {
      setError("Rule must be a JSON object.");
      return;
    }
    setSaving(true);
    try {
      const response = await workspaceFetch("/v1/workspace/classifiers", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, rule, tags: tagsText.split(",").map((tag) => tag.trim()).filter(Boolean) }),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data?.error?.message || "Could not save classifier rule.");
      setName("");
      setTagsText("");
      setMessage("Classifier rule saved.");
      await load();
    } catch (err) { setError(err instanceof Error ? err.message : "Could not save classifier rule."); }
    finally { setSaving(false); }
  }

  async function remove(rule: Rule) {
    const response = await workspaceFetch(`/v1/workspace/classifiers/${encodeURIComponent(rule.id)}`, { method: "DELETE" });
    if (!response.ok) { setError("Could not delete classifier rule."); return; }
    setMessage("Classifier rule deleted.");
    await load();
  }

  return <div className="app-page">
    <div className="page-heading"><div><p className="workspace-eyebrow">BETA</p><h1>Classifiers</h1><p className="page-lede">Rules can be saved as metadata tags. They are never evaluated on request content.</p></div></div>
    <p className="notice-error">Execution is disabled. Saved rules do not inspect prompts, change routing, or affect billing.</p>
    {error && <p className="notice-error" role="alert">{error}</p>}
    {message && <p className="notice-success" role="status">{message}</p>}
    {loading ? <div className="page-state" role="status">Loading classifier rules</div> : (
      <>
        <section className="card">
          <div className="section-heading"><h2>Rules</h2><span>{rules.length} rules</span></div>
          {rules.length === 0 ? <div className="empty-inline"><h3>No rules</h3><p>Create a rule to store a disabled classification configuration.</p></div> : <div className="table-wrap">
            <table><thead><tr><th>Name</th><th>Rule</th><th>Tags</th><th>Status</th><th></th></tr></thead><tbody>
              {rules.map((item) => <tr key={item.id}><td>{item.name}</td><td><code>{JSON.stringify(item.rule)}</code></td><td>{item.tags.join(", ") || "-"}</td><td>{item.enabled ? "Enabled (not executed)" : "Disabled"}</td><td><button className="button-link danger-link" type="button" onClick={() => void remove(item)}>Delete</button></td></tr>)}
            </tbody></table>
          </div>}
        </section>
        <form className="card settings-form" onSubmit={save}>
          <h2>New rule</h2>
          <label>Name<input className="input" value={name} onChange={(event) => setName(event.target.value)} required maxLength={80} /></label>
          <label>Rule (JSON)<textarea className="input" rows={6} value={ruleText} onChange={(event) => setRuleText(event.target.value)} /></label>
          <label>Tags <span className="muted">(comma separated)</span><input className="input" value={tagsText} onChange={(event) => setTagsText(event.target.value)} placeholder="support, review" /></label>
          <button className="btn" type="submit" disabled={saving}>{saving ? "Saving" : "Save disabled rule"}</button>
        </form>
      </>
    )}
  </div>;
}
