"use client";

import { useEffect, useRef, useState } from "react";
import { formatTimestamp } from "../format";
import { workspaceFetch } from "../workspace-api";

type WorkspaceFile = { id: string; filename: string; content_type: string; size_bytes: number; status: string; created_at: string };
type FileInfo = { data: WorkspaceFile[]; storage_available: boolean; max_file_size_bytes: number; workspace_quota_bytes: number };

export default function FilesPage() {
  const [files, setFiles] = useState<WorkspaceFile[]>([]);
  const [storageAvailable, setStorageAvailable] = useState(false);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const inputRef = useRef<HTMLInputElement>(null);

  async function load() {
    setLoading(true);
    setError("");
    try {
      const response = await workspaceFetch("/v1/workspace/files");
      if (response.status === 401) { window.location.href = "/auth"; return; }
      if (!response.ok) throw new Error("Could not load workspace files.");
      const data: FileInfo = await response.json();
      setFiles(data.data || []);
      setStorageAvailable(data.storage_available);
    } catch (err) { setError(err instanceof Error ? err.message : "Could not load workspace files."); }
    finally { setLoading(false); }
  }
  useEffect(() => { void load(); }, []);

  async function upload() {
    const file = inputRef.current?.files?.[0];
    if (!file) return;
    setError("");
    setMessage("");
    if (file.size > 20 * 1024 * 1024) { setError("File exceeds the 20 MB limit."); return; }
    setBusy(true);
    try {
      const response = await workspaceFetch("/v1/workspace/files", {
        method: "POST",
        headers: { "Content-Type": file.type, "X-File-Name": encodeURIComponent(file.name) },
        body: file,
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data?.error?.message || "Upload failed.");
      setMessage("File uploaded.");
      if (inputRef.current) inputRef.current.value = "";
      await load();
    } catch (err) { setError(err instanceof Error ? err.message : "Upload failed."); }
    finally { setBusy(false); }
  }

  async function remove(file: WorkspaceFile) {
    if (!window.confirm(`Delete ${file.filename}?`)) return;
    setError("");
    try {
      const response = await workspaceFetch(`/v1/workspace/files/${encodeURIComponent(file.id)}`, { method: "DELETE" });
      if (!response.ok) throw new Error("Could not delete file.");
      setMessage("File deleted.");
      await load();
    } catch (err) { setError(err instanceof Error ? err.message : "Could not delete file."); }
  }

  return <div className="app-page">
    <div className="page-heading"><div><p className="workspace-eyebrow">BETA</p><h1>Files</h1><p className="page-lede">Workspace storage for future bounded retrieval workflows.</p></div></div>
    {!storageAvailable && <p className="notice-error">File storage is not configured. Set the S3-compatible FILES_S3_* environment values to enable uploads.</p>}
    {error && <p className="notice-error" role="alert">{error}</p>}
    {message && <p className="notice-success" role="status">{message}</p>}
    <section className="card">
      <div className="section-heading"><h2>Workspace files</h2><button className="btn btn-secondary" type="button" onClick={() => void load()}>Refresh</button></div>
      <div className="inline-form">
        <label>Choose file<input ref={inputRef} className="input" type="file" accept=".pdf,.txt,.csv,.png,.jpg,.jpeg,application/pdf,text/plain,text/csv,image/png,image/jpeg" disabled={!storageAvailable || busy} /></label>
        <button className="btn" type="button" disabled={!storageAvailable || busy} onClick={() => void upload()}>{busy ? "Uploading" : "Upload"}</button>
      </div>
      <p className="muted">Maximum 20 MB per file and 100 MB per workspace. Accepted types: PDF, plain text, CSV, PNG, JPEG.</p>
      {loading ? <p className="muted" role="status">Loading files</p> : files.length === 0 ? <div className="empty-inline"><h3>No files</h3><p>Uploaded files are private to this workspace.</p></div> : (
        <div className="table-wrap"><table><thead><tr><th>Name</th><th>Type</th><th className="numeric">Size</th><th>Created</th><th>Status</th><th></th></tr></thead><tbody>
          {files.map((file) => <tr key={file.id}><td>{file.filename}</td><td>{file.content_type}</td><td className="numeric">{formatBytes(file.size_bytes)}</td><td>{formatTimestamp(file.created_at)}</td><td>{file.status}</td><td><button className="button-link danger-link" type="button" onClick={() => void remove(file)}>Delete</button></td></tr>)}
        </tbody></table></div>
      )}
    </section>
  </div>;
}

function formatBytes(bytes: number) {
  return bytes >= 1024 * 1024 ? `${(bytes / (1024 * 1024)).toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1024))} KB`;
}
