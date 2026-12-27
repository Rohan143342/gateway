"use client";

import { useEffect, useState } from "react";
import { workspaceFetch } from "../workspace-api";

type Tool = { tool_id: string; group: string; enabled: boolean; available: boolean };
type Plugin = {
  plugin_id: string;
  name: string;
  description: string;
  enabled: boolean;
};

export default function ToolsPage() {
  const [tools, setTools] = useState<Tool[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [expression, setExpression] = useState("(12 + 8) * 2");
  const [result, setResult] = useState("");
  const [executing, setExecuting] = useState(false);
  const [message, setMessage] = useState("");
  const [activeTab, setActiveTab] = useState<"server" | "plugins">("server");
  const [plugins, setPlugins] = useState<Plugin[]>([]);
  const [pluginText, setPluginText] = useState("");
  const [pluginOutput, setPluginOutput] = useState("");
  const [selectedPlugin, setSelectedPlugin] = useState("text_upper");

  async function reloadTools() {
    const response = await workspaceFetch("/v1/workspace/tools");
    if (response.status === 401) { window.location.href = "/auth"; return; }
    if (!response.ok) throw new Error("Could not load tools.");
    setTools((await response.json()).data || []);
  }

  async function reloadPlugins() {
    const response = await workspaceFetch("/v1/workspace/plugins");
    if (response.status === 401) { window.location.href = "/auth"; return; }
    if (!response.ok) throw new Error("Could not load plugins.");
    setPlugins((await response.json()).data || []);
  }

  async function toggleTool(tool: Tool) {
    setError("");
    setMessage("");
    try {
      const response = await workspaceFetch(`/v1/workspace/tools/${encodeURIComponent(tool.tool_id)}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled: !tool.enabled }),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data?.error?.message || "Could not update tool.");
      await reloadTools();
      setMessage(`${tool.tool_id.replaceAll("_", " ")} ${tool.enabled ? "disabled" : "enabled"}.`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not update tool.");
    }
  }

  async function togglePlugin(plugin: Plugin) {
    setError("");
    setMessage("");
    try {
      const response = await workspaceFetch(`/v1/workspace/plugins/${encodeURIComponent(plugin.plugin_id)}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled: !plugin.enabled }),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data?.error?.message || "Could not update plugin.");
      await reloadPlugins();
      setMessage(`${plugin.name} ${plugin.enabled ? "disabled" : "enabled"}.`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not update plugin.");
    }
  }

  async function executePlugin() {
    setExecuting(true);
    setError("");
    setPluginOutput("");
    try {
      const response = await workspaceFetch(`/v1/workspace/plugins/${encodeURIComponent(selectedPlugin)}/execute`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ input: { text: pluginText } }),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data?.error?.message || "Plugin execution failed.");
      setPluginOutput(String(data.output?.text || ""));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Plugin execution failed.");
    } finally {
      setExecuting(false);
    }
  }

  async function executeCalculator() {
    setExecuting(true);
    setError("");
    setResult("");
    try {
      const response = await workspaceFetch("/v1/workspace/tools/calculator/execute", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ expression }),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data?.error?.message || "Calculator execution failed.");
      setResult(String(data.result));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Calculator execution failed.");
    } finally {
      setExecuting(false);
    }
  }

  useEffect(() => {
    reloadTools().catch((err) => setError(err instanceof Error ? err.message : "Could not load tools."))
      .finally(() => setLoading(false));
    reloadPlugins().catch((err) => setError(err instanceof Error ? err.message : "Could not load plugins."));
  }, []);

  const groups = Array.from(new Set(tools.map((tool) => tool.group)));
  return <div className="app-page">
    <div className="page-heading"><div><h1>Tools</h1><p className="page-lede">Enable bounded server tools for this workspace. External plugins remain disabled.</p></div></div>
    <nav className="feature-tabs" aria-label="Tool types">
      <button type="button" aria-current={activeTab === "server" ? "page" : undefined} onClick={() => setActiveTab("server")}>Server Tools</button>
      <button type="button" aria-current={activeTab === "plugins" ? "page" : undefined} onClick={() => setActiveTab("plugins")}>Plugins</button>
    </nav>
    {error && <p className="notice-error" role="alert">{error}</p>}
    {message && <p className="notice-success" role="status">{message}</p>}
    {activeTab === "server" && (
      loading ? (
        <div className="page-state" role="status">Loading tools</div>
      ) : (
        groups.map((group) => (
          <section className="card" key={group}>
            <h2>{group}</h2>
            <ul className="tool-list">
              {tools.filter((tool) => tool.group === group).map((tool) => (
                <li key={tool.tool_id}>
                  <div>
                    <strong>{tool.tool_id.replaceAll("_", " ")}</strong>
                    <span className="workspace-beta">{tool.available ? "Available" : "Coming soon"}</span>
                  </div>
                  <input
                    type="checkbox"
                    checked={tool.enabled}
                    disabled={!tool.available}
                    onChange={() => void toggleTool(tool)}
                    aria-label={`${tool.tool_id} enabled`}
                  />
                </li>
              ))}
            </ul>
          </section>
        ))
      )
    )}
    {activeTab === "server" && tools.find((tool) => tool.tool_id === "calculator")?.enabled && (
      <section className="card">
        <h2>Calculator</h2>
        <form onSubmit={(event) => { event.preventDefault(); void executeCalculator(); }}>
          <label>Expression
            <input className="input" value={expression} onChange={(event) => setExpression(event.target.value)} maxLength={128} required />
          </label>
          <div className="dialog-actions"><button className="btn" type="submit" disabled={executing}>{executing ? "Calculating" : "Calculate"}</button></div>
        </form>
        {result && <p role="status"><strong>Result:</strong> <code>{result}</code></p>}
      </section>
    )}
    {activeTab === "plugins" && (
      <>
        {plugins.map((plugin) => (
          <section className="card" key={plugin.plugin_id}>
            <div className="section-heading">
              <div><h2>{plugin.name}</h2><p className="muted">{plugin.description}</p></div>
              <label className="checkbox-row">
                <input type="checkbox" checked={plugin.enabled} onChange={() => void togglePlugin(plugin)} aria-label={`${plugin.name} enabled`} />
                <span>{plugin.enabled ? "Enabled" : "Disabled"}</span>
              </label>
            </div>
          </section>
        ))}
        {plugins.some((plugin) => plugin.enabled) && (
          <section className="card">
            <h2>Run plugin</h2>
            <form onSubmit={(event) => { event.preventDefault(); void executePlugin(); }}>
              <label>Plugin
                <select className="select" value={selectedPlugin} onChange={(event) => setSelectedPlugin(event.target.value)}>
                  {plugins.filter((plugin) => plugin.enabled).map((plugin) => (
                    <option key={plugin.plugin_id} value={plugin.plugin_id}>{plugin.name}</option>
                  ))}
                </select>
              </label>
              <label>Text input
                <textarea className="input" value={pluginText} onChange={(event) => setPluginText(event.target.value)} maxLength={4096} required />
              </label>
              <div className="dialog-actions"><button className="btn" type="submit" disabled={executing}>{executing ? "Running" : "Run"}</button></div>
            </form>
            {pluginOutput && <p role="status"><strong>Output:</strong> <code>{pluginOutput}</code></p>}
          </section>
        )}
      </>
    )}
    <p className="muted">Plugins run only from the allowlisted local registry. Arbitrary code and outbound network execution remain disabled.</p>
  </div>;
}
