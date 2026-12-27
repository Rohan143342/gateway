"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { formatNumber, formatRequestTime } from "../format";
import { workspaceFetch } from "../workspace-api";

type LogRow = {
  request_id: string;
  created_at: string;
  public_model_id: string;
  provider_name: string;
  status_code: number;
  latency_ms: number;
  ttft_ms: number | null;
  prompt_tokens: number;
  completion_tokens: number;
  cost_nano: number;
  key_prefix: string | null;
  served_model: string;
  error_code: string | null;
  is_streaming: boolean;
};

export default function LogsPage() {
  const [rows, setRows] = useState<LogRow[]>([]);
  const [page, setPage] = useState(1);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [filters, setFilters] = useState({ date: "", model: "", key: "", status: "" });
  const [visibleColumns, setVisibleColumns] = useState(["date", "model", "status", "cost", "input", "output"]);
  const [selected, setSelected] = useState<LogRow | null>(null);
  const [selectedIndex, setSelectedIndex] = useState(-1);
  const [copyMessage, setCopyMessage] = useState("");
  const [baseUrl, setBaseUrl] = useState("https://YOUR_DOMAIN");
  const priorFocus = useRef<HTMLElement | null>(null);
  const shortcutsRef = useRef<HTMLDialogElement>(null);
  const shortcutsTriggerRef = useRef<HTMLElement | null>(null);

  const load = useCallback(async (nextPage = page) => {
    setLoading(true);
    setError("");
    const params = new URLSearchParams({ page: String(nextPage), page_size: "50" });
    Object.entries(filters).forEach(([key, value]) => { if (value) params.set(key, value); });
    try {
      const response = await workspaceFetch(`/v1/workspace/logs?${params}`);
      if (response.status === 401) { window.location.href = "/auth"; return; }
      if (!response.ok) throw new Error("Failed to load logs");
      const data = await response.json();
      if (!Array.isArray(data.data) || !Number.isSafeInteger(data.total) || data.total < 0) {
        throw new Error("The logs response was invalid.");
      }
      setRows(data.data);
      setTotal(data.total);
      setPage(nextPage);
      setSelectedIndex(-1);
      setSelected(null);
    } catch (err) { setError(err instanceof Error ? err.message : "Failed to load logs"); }
    finally { setLoading(false); }
  }, [filters, page]);

  useEffect(() => {
    void load(1);
    setBaseUrl(window.location.origin);
  }, [filters]);

  useEffect(() => {
    function onTapeKey(event: KeyboardEvent) {
      const target = event.target;
      if (target instanceof HTMLElement && (target.isContentEditable || /INPUT|TEXTAREA|SELECT/.test(target.tagName))) return;
      if (shortcutsRef.current?.open) return;
      if (event.key === "Escape" && selected) {
        event.preventDefault();
        closePanel();
        return;
      }
      if (event.key === "?") {
        event.preventDefault();
        shortcutsTriggerRef.current = document.activeElement as HTMLElement;
        shortcutsRef.current?.showModal();
        return;
      }
      if (event.key === "j" || event.key === "k") {
        if (!rows.length) return;
        event.preventDefault();
        const focusedIndex = Number((document.activeElement as HTMLElement).dataset.tapeIndex);
        const currentIndex = Number.isInteger(focusedIndex) && focusedIndex >= 0 ? focusedIndex : selectedIndex;
        const nextIndex = currentIndex < 0
          ? 0
          : Math.max(0, Math.min(rows.length - 1, currentIndex + (event.key === "j" ? 1 : -1)));
        setSelectedIndex(nextIndex);
        if (selected) setSelected(rows[nextIndex]);
        document.querySelector<HTMLElement>(`[data-tape-index="${nextIndex}"]`)?.focus();
      } else if (event.key === "c") {
        const focusedIndex = Number((document.activeElement as HTMLElement).dataset.tapeIndex);
        const currentIndex = Number.isInteger(focusedIndex) && focusedIndex >= 0 ? focusedIndex : selectedIndex;
        const row = selected || rows[currentIndex];
        if (row) void copyRequestId(row);
      }
    }
    document.addEventListener("keydown", onTapeKey);
    return () => document.removeEventListener("keydown", onTapeKey);
  }, [rows, selected, selectedIndex]);

  function openPanel(row: LogRow, trigger: HTMLElement) {
    priorFocus.current = trigger;
    setCopyMessage("");
    setSelectedIndex(rows.findIndex((item) => item.request_id === row.request_id));
    setSelected(row);
  }
  function closePanel() {
    setSelected(null);
    priorFocus.current?.focus();
  }

  async function exportCsv() {
    const params = new URLSearchParams(Object.fromEntries(Object.entries(filters).filter(([, value]) => value)));
    const response = await workspaceFetch(`/v1/workspace/logs.csv?${params}`);
    if (!response.ok) {
      setError("Could not export logs.");
      return;
    }
    const url = URL.createObjectURL(await response.blob());
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = "requests.csv";
    anchor.click();
    URL.revokeObjectURL(url);
  }

  async function copyRequestId(row: LogRow) {
    try {
      await navigator.clipboard.writeText(row.request_id);
      setCopyMessage("Request ID copied.");
    } catch {
      setCopyMessage("Copy failed. Select the request ID and copy it.");
    }
  }

  const exampleCommand = `curl ${baseUrl}/v1/chat/completions \\
  -H "Authorization: Bearer sk-gw-YOUR_API_KEY" \\
  -H "Content-Type: application/json" \\
  -d '{"model":"gateway/auto","messages":[{"role":"user","content":"Hello"}],"max_tokens":128}'`;
  const hasFilters = Object.values(filters).some(Boolean);

  const columns = [
    { id: "date", label: "Date" },
    { id: "model", label: "Model" },
    { id: "provider", label: "Provider" },
    { id: "status", label: "Status" },
    { id: "cost", label: "Cost" },
    { id: "input", label: "Input" },
    { id: "output", label: "Output" },
    { id: "usage", label: "Usage type" },
  ];

  return (
    <div className="app-page logs-page">
      <div className="page-heading">
        <div><p className="eyebrow-label">WORKSPACE / TAPE</p><h1>Logs</h1><p className="page-lede">Metadata only. Prompts and outputs are not shown.</p></div>
        <div className="action-row">
          <button className="btn btn-secondary" type="button" onClick={() => void load(1)}>Refresh</button>
          <button className="btn btn-secondary" type="button" onClick={() => void exportCsv()}>Export CSV</button>
        </div>
      </div>
      <p className="keyboard-hint">j / k move · Enter details · c copy ID · ? shortcuts <span role="status">{copyMessage}</span></p>
      <nav className="feature-tabs" aria-label="Log types">
        <button type="button" aria-current="page">Generations</button>
        <button type="button" disabled title="No upstream request records are available">Upstream Requests</button>
        <button type="button" disabled title="Sessions are not available">Sessions</button>
        <button type="button" disabled title="Batches are not available">Batches</button>
      </nav>
      <form className="filter-bar" onSubmit={(event) => { event.preventDefault(); void load(1); }}>
        <label>Date<input className="input" type="date" value={filters.date} onChange={(event) => setFilters({ ...filters, date: event.target.value })} /></label>
        <label>Model<input className="input" value={filters.model} onChange={(event) => setFilters({ ...filters, model: event.target.value })} placeholder="openai/gpt-5.4-mini" /></label>
        <label>Key<input className="input" value={filters.key} onChange={(event) => setFilters({ ...filters, key: event.target.value })} placeholder="Key prefix" /></label>
        <label>Status<select className="select" value={filters.status} onChange={(event) => setFilters({ ...filters, status: event.target.value })}><option value="">All</option><option value="2xx">Success</option><option value="4xx">4xx</option><option value="5xx">5xx</option></select></label>
        <button className="btn" type="submit">Filter</button>
        <details className="column-chooser">
          <summary className="btn btn-secondary">Columns</summary>
          <div className="column-chooser-menu">
            {columns.map((column) => <label key={column.id}>
              <input
                type="checkbox"
                checked={visibleColumns.includes(column.id)}
                onChange={(event) => setVisibleColumns((current) => event.target.checked
                  ? [...current, column.id]
                  : current.filter((item) => item !== column.id))}
              />
              {column.label}
            </label>)}
          </div>
        </details>
      </form>

      {loading ? <div className="tape-skeleton" role="status" aria-label="Loading requests">{[0, 1, 2, 3, 4].map((item) => <div className="skeleton skeleton-tape-row" key={item} />)}</div> :
        error ? <div className="page-error" role="alert"><p>{error} Check your connection, then try again.</p><button className="btn" onClick={() => void load(page)}>Try again</button></div> :
        <div className={`logs-reading-area ${selected ? "has-inspector" : ""}`}>
          <section className="card">
            {rows.length === 0 ? <div className="empty-inline log-empty-state">
              <p className="eyebrow-label">{hasFilters ? "FILTERED TAPE / EMPTY" : "REQUEST TAPE / EMPTY"}</p>
              <h2>{hasFilters ? "No requests match these filters." : "No requests recorded."}</h2>
              {hasFilters ? <button className="button-link" type="button" onClick={() => setFilters({ date: "", model: "", key: "", status: "" })}>Clear filters</button> : <>
                <p>Create a key, add credits, and run a request. Each result will appear here with its exact charge.</p>
                <pre className="key-command"><code>{exampleCommand}</code></pre>
                <div className="action-row"><Link className="btn" href="/keys">Create key</Link><Link className="btn btn-secondary" href="/credits">Add credits</Link></div>
              </>}
            </div> : (
              <div className="table-wrap">
                <table className="tape-table">
                  <thead><tr>{columns.filter((column) => visibleColumns.includes(column.id)).map((column) => <th key={column.id} className={["cost", "input", "output"].includes(column.id) ? "numeric" : ""}>{column.label}</th>)}</tr></thead>
                  <tbody>
                    {rows.map((row, index) => (
                      <tr className={selected?.request_id === row.request_id ? "is-selected" : ""} key={row.request_id}>
                        {visibleColumns.includes("date") && <td data-label="Time">
                          <button
                            type="button"
                            className={`log-row-trigger ${selectedIndex === index ? "is-keyboard-selected" : ""}`}
                            data-tape-index={index}
                            aria-label={`Details for request ${row.request_id}`}
                            aria-expanded={selected?.request_id === row.request_id}
                            onFocus={() => setSelectedIndex(index)}
                            onClick={(event) => { event.stopPropagation(); openPanel(row, event.currentTarget); }}
                          >
                            {formatRequestTime(row.created_at)}
                          </button>
                        </td>}
                        {visibleColumns.includes("model") && <td data-label="Model"><code>{row.public_model_id}</code></td>}
                        {visibleColumns.includes("provider") && <td data-label="Provider">{row.provider_name || "-"}</td>}
                        {visibleColumns.includes("status") && <td data-label="Status"><span className={row.status_code >= 200 && row.status_code < 300 ? "status-success" : "status-error"}>{row.status_code}</span></td>}
                        {visibleColumns.includes("cost") && <td data-label="Cost" className="numeric cost-cell">${(row.cost_nano / 1_000_000_000).toFixed(9)}</td>}
                        {visibleColumns.includes("input") && <td data-label="Tokens in" className="numeric">{formatNumber(row.prompt_tokens)}</td>}
                        {visibleColumns.includes("output") && <td data-label="Tokens out" className="numeric">{formatNumber(row.completion_tokens)}</td>}
                        {visibleColumns.includes("usage") && <td data-label="Usage type">{row.is_streaming ? "Streaming" : "Standard"}</td>}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            <div className="pagination"><span>{total} requests</span><button className="btn btn-secondary" disabled={page <= 1} onClick={() => load(page - 1)}>Previous</button><button className="btn btn-secondary" disabled={page * 50 >= total} onClick={() => load(page + 1)}>Next</button></div>
          </section>
          {selected && (
          <aside className="detail-panel" role="complementary" aria-label="Request inspector">
            <div className="dialog-heading"><div><p className="eyebrow-label">REQUEST SLIP</p><h2 id="detail-title">Request details</h2></div><button className="icon-button" aria-label="Close" onClick={closePanel}>×</button></div>
            <p className="slip-charge">${(selected.cost_nano / 1_000_000_000).toFixed(9)}</p>
            <button type="button" className="button-link" onClick={() => void copyRequestId(selected)}>{copyMessage || "Copy request ID"}</button>
            <dl className="detail-list">
              <dt>Request ID</dt><dd><code>{selected.request_id}</code></dd>
              <dt>Serving provider</dt><dd>{selected.provider_name || "-"}</dd>
              <dt>Model</dt><dd><code>{selected.served_model || selected.public_model_id}</code></dd>
              <dt>Fallback</dt><dd>{selected.served_model && selected.served_model !== selected.public_model_id ? "Used" : "Not used"}</dd>
              <dt>Status</dt><dd><span className={selected.status_code >= 200 && selected.status_code < 300 ? "status-success" : "status-error"}>{selected.status_code}</span></dd>
              <dt>Error class</dt><dd>{selected.error_code || "None"}</dd>
              <dt>Latency</dt><dd>{selected.latency_ms} ms</dd>
              <dt>First token</dt><dd>{selected.ttft_ms === null ? "-" : `${selected.ttft_ms} ms`}</dd>
              <dt>Tokens in/out</dt><dd>{selected.prompt_tokens} / {selected.completion_tokens}</dd>
              <dt>Streaming</dt><dd>{selected.is_streaming ? "Yes" : "No"}</dd>
              <dt>Exact charge</dt><dd className="money-number">${(selected.cost_nano / 1_000_000_000).toFixed(9)} ({formatNumber(selected.cost_nano)} nano-USD)</dd>
            </dl>
          </aside>
          )}
        </div>
      }
      <dialog ref={shortcutsRef} className="dialog shortcuts-dialog" aria-labelledby="shortcuts-title" onClose={() => shortcutsTriggerRef.current?.focus()}>
        <div className="dialog-heading"><h2 id="shortcuts-title">Tape shortcuts</h2><button type="button" className="icon-button" aria-label="Close shortcuts" onClick={() => shortcutsRef.current?.close()}>×</button></div>
        <dl className="shortcut-list"><dt>j / k</dt><dd>Move to the next or previous request.</dd><dt>Enter</dt><dd>Open the request slip.</dd><dt>c</dt><dd>Copy the focused request ID.</dd><dt>?</dt><dd>Show these shortcuts.</dd><dt>Esc</dt><dd>Close the open slip or shortcut list.</dd></dl>
      </dialog>
    </div>
  );
}
