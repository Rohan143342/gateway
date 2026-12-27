"use client";

import { useEffect, useState } from "react";
import { workspaceFetch } from "../workspace-api";

type Settings = {
  id: string;
  name: string;
  role: "owner" | "admin" | "viewer";
  data_retention_days: number;
  store_content: boolean;
};
type Member = { user_id: string; email: string; role: string };

export default function SettingsPage() {
  const [settings, setSettings] = useState<Settings | null>(null);
  const [members, setMembers] = useState<Member[]>([]);
  const [name, setName] = useState("");
  const [retention, setRetention] = useState(90);
  const [storeContent, setStoreContent] = useState(false);
  const [inviteEmail, setInviteEmail] = useState("");
  const [inviteRole, setInviteRole] = useState("viewer");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");

  async function load() {
    setLoading(true);
    setError("");
    try {
      const [settingsResponse, membersResponse] = await Promise.all([
        workspaceFetch("/v1/workspace/settings"),
        workspaceFetch("/v1/workspace/members"),
      ]);
      if (settingsResponse.status === 401) { window.location.href = "/auth"; return; }
      if (!settingsResponse.ok || !membersResponse.ok) throw new Error("Could not load workspace settings.");
      const data: Settings = await settingsResponse.json();
      setSettings(data);
      setName(data.name);
      setRetention(data.data_retention_days);
      setStoreContent(data.store_content);
      setMembers((await membersResponse.json()).data || []);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load workspace settings.");
    } finally { setLoading(false); }
  }
  useEffect(() => { void load(); }, []);

  async function saveSettings(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError("");
    setMessage("");
    try {
      const response = await workspaceFetch("/v1/workspace/settings", {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, data_retention_days: retention, store_content: storeContent }),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data?.error?.message || "Could not save settings.");
      setSettings((current) => current ? { ...current, ...data } : current);
      setMessage("Workspace settings saved.");
    } catch (err) { setError(err instanceof Error ? err.message : "Could not save settings."); }
    finally { setBusy(false); }
  }

  async function addMember(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      const response = await workspaceFetch("/v1/workspace/members", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email: inviteEmail, role: inviteRole }),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data?.error?.message || "Could not add member.");
      setInviteEmail("");
      setMessage("Member added.");
      await load();
    } catch (err) { setError(err instanceof Error ? err.message : "Could not add member."); }
    finally { setBusy(false); }
  }

  async function changeRole(member: Member, role: string) {
    setError("");
    try {
      const response = await workspaceFetch(`/v1/workspace/members/${encodeURIComponent(member.user_id)}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ role }),
      });
      if (!response.ok) throw new Error("Could not update member role.");
      setMessage("Member role updated.");
      await load();
    } catch (err) { setError(err instanceof Error ? err.message : "Could not update member role."); }
  }

  async function removeMember(member: Member) {
    if (!window.confirm(`Remove ${member.email} from this workspace?`)) return;
    const response = await workspaceFetch(`/v1/workspace/members/${encodeURIComponent(member.user_id)}`, { method: "DELETE" });
    if (!response.ok) { setError("Could not remove member."); return; }
    setMessage("Member removed.");
    await load();
  }

  if (loading) return <div className="page-state" role="status">Loading workspace settings</div>;
  return <div className="app-page">
    <div className="page-heading"><div><h1>Settings</h1><p className="page-lede">Workspace name, access, and data handling.</p></div></div>
    {error && <p className="notice-error" role="alert">{error}</p>}
    {message && <p className="notice-success" role="status">{message}</p>}
    <form className="card settings-form" onSubmit={saveSettings}>
      <h2>Workspace</h2>
      <label>Workspace name<input className="input" value={name} onChange={(event) => setName(event.target.value)} maxLength={80} required /></label>
      <label>Data retention (days)<input className="input" type="number" min={0} max={3650} value={retention} onChange={(event) => setRetention(Number(event.target.value))} /></label>
      <label className="checkbox-row"><input type="checkbox" checked={storeContent} onChange={(event) => setStoreContent(event.target.checked)} /> Store request content</label>
      <p className="muted">Off by default. When enabled, eligible content is retained only for the configured period.</p>
      <button className="btn" type="submit" disabled={busy || settings?.role === "viewer"}>{busy ? "Saving" : "Save settings"}</button>
    </form>

    <section className="card">
      <div className="section-heading"><h2>Members</h2><span>Your role: {settings?.role}</span></div>
      {members.length ? <div className="table-wrap"><table><thead><tr><th>Email</th><th>Role</th><th></th></tr></thead><tbody>
        {members.map((member) => <tr key={member.user_id}><td>{member.email}</td><td>
          {member.role === "owner" || settings?.role === "viewer" ? member.role : <select className="select" aria-label={`Role for ${member.email}`} value={member.role} onChange={(event) => void changeRole(member, event.target.value)}><option value="admin">Admin</option><option value="viewer">Viewer</option></select>}
        </td><td>{member.role !== "owner" && settings?.role !== "viewer" && <button className="button-link danger-link" type="button" onClick={() => void removeMember(member)}>Remove</button>}</td></tr>)}
      </tbody></table></div> : <p className="muted">No workspace members are listed.</p>}
      {settings?.role !== "viewer" && <form className="inline-form" onSubmit={addMember}>
        <label>Email<input className="input" type="email" required value={inviteEmail} onChange={(event) => setInviteEmail(event.target.value)} /></label>
        <label>Role<select className="select" value={inviteRole} onChange={(event) => setInviteRole(event.target.value)}><option value="viewer">Viewer</option><option value="admin">Admin</option></select></label>
        <button className="btn" type="submit" disabled={busy}>Add member</button>
      </form>}
    </section>
    <section className="card"><h2>Danger zone</h2><p className="muted">Workspace deletion is not available in this release.</p><button className="btn btn-secondary" type="button" disabled>Delete workspace</button></section>
  </div>;
}
