"use client";

import { useEffect, useState } from "react";

interface ModelOption {
  id: string;
}

export default function PlaygroundPage() {
  const [models, setModels] = useState<ModelOption[]>([]);
  const [model, setModel] = useState("gateway/auto");
  const [apiKey, setApiKey] = useState("");
  const [prompt, setPrompt] = useState("Summarize why integer nano-USD prevents rounding drift.");
  const [maxTokens, setMaxTokens] = useState(256);
  const [jsonMode, setJsonMode] = useState(false);
  const [output, setOutput] = useState("");
  const [usageText, setUsageText] = useState("");
  const [routeText, setRouteText] = useState("");
  const [running, setRunning] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    const saved = window.sessionStorage.getItem("gw_playground_key");
    if (saved) setApiKey(saved);
    fetch("/v1/models")
      .then(async (r) => {
        const data = await r.json();
        if (!r.ok) throw new Error(data?.error?.message || "Unable to load models.");
        const list = data.data || [];
        setModels(list);
        if (list.some((item: ModelOption) => item.id === "gateway/auto")) setModel("gateway/auto");
        else if (list.length > 0) setModel(list[0].id);
      })
      .catch((err) => setError(err instanceof Error ? err.message : "Unable to load models."));
  }, []);

  async function handleRun(e: React.FormEvent) {
    e.preventDefault();
    if (!apiKey.trim()) {
      setOutput("Enter a gateway API key (sk-gw-...) first.");
      return;
    }
    window.sessionStorage.setItem("gw_playground_key", apiKey.trim());
    setRunning(true);
    setError("");
    setOutput("");
    setUsageText("");
    setRouteText("");

    try {
      const resp = await fetch("/v1/chat/completions", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${apiKey.trim()}`,
        },
        body: JSON.stringify({
          model,
          messages: [{ role: "user", content: prompt }],
          max_tokens: Number(maxTokens),
          stream: true,
          ...(jsonMode ? { response_format: { type: "json_object" } } : {}),
        }),
      });

      if (!resp.ok || !resp.body) {
        const err = await resp.text();
        setOutput(`HTTP ${resp.status}: ${err}`);
        setRunning(false);
        return;
      }
      const selectedModel = resp.headers.get("X-Gateway-Selected-Model");
      const route = resp.headers.get("X-Gateway-Route");
      const strategy = resp.headers.get("X-Gateway-Route-Strategy");
      const eligible = resp.headers.get("X-Gateway-Eligible-Models");
      if (selectedModel) {
        setRouteText(`Selected ${selectedModel}${route === "auto" ? ` · auto/${strategy || "balanced"} · ${eligible || "1"} eligible model${eligible === "1" ? "" : "s"}` : ""}`);
      }

      const reader = resp.body.getReader();
      const decoder = new TextDecoder();
      let buf = "";
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        const lines = buf.split("\n");
        buf = lines.pop() || "";
        for (const line of lines) {
          const trimmed = line.trim();
          if (!trimmed.startsWith("data: ")) continue;
          const payload = trimmed.slice(6);
          if (payload === "[DONE]") continue;
          try {
            const obj = JSON.parse(payload);
            const delta = obj.choices?.[0]?.delta?.content;
            if (delta) setOutput((prev) => prev + delta);
            if (obj.usage) {
              setUsageText(
                `Prompt: ${obj.usage.prompt_tokens} | Cached: ${obj.usage.prompt_tokens_details?.cached_tokens ?? 0} | Completion: ${obj.usage.completion_tokens}`
              );
            }
          } catch {
            // ignore partial SSE chunks
          }
        }
      }
    } catch (err) {
      setOutput(`Request error: ${String(err)}`);
    } finally {
      setRunning(false);
    }
  }

  return (
    <div>
      <h1>Chat Playground</h1>
      <p className="muted">Streams through <code>POST /v1/chat/completions</code>. Choose <code>gateway/auto</code> to route each request by capability, price limits, workspace policy, and observed provider performance.</p>

      <form onSubmit={handleRun} className="card">
        <div className="grid">
          <div>
            <label>API Key (stored only in sessionStorage)</label>
            <input
              type="password"
              className="input"
              placeholder="sk-gw-..."
              value={apiKey}
              onChange={(e) => setApiKey(e.target.value)}
            />
          </div>
          <div>
            <label>Model</label>
            <select className="select" value={model} onChange={(e) => setModel(e.target.value)}>
              {models.map((m) => (
                <option key={m.id} value={m.id}>
                  {m.id === "gateway/auto" ? "Gateway Auto · request-aware routing" : m.id}
                </option>
              ))}
            </select>
          </div>
          <div>
            <label>Max Output Tokens</label>
            <input
              type="number"
              className="input"
              min={1}
              max={128000}
              value={maxTokens}
              onChange={(e) => setMaxTokens(Number(e.target.value))}
            />
          </div>
        </div>

        <div style={{ marginTop: "0.9rem" }}>
          <label>Prompt</label>
          <textarea
            className="textarea"
            rows={4}
            value={prompt}
            onChange={(e) => setPrompt(e.target.value)}
          />
        </div>

        <div style={{ display: "flex", gap: "1rem", alignItems: "center", marginTop: "0.9rem" }}>
          <button type="submit" className="btn" disabled={running}>
            {running ? "Streaming..." : "Send Request"}
          </button>
          <label style={{ display: "flex", gap: "0.4rem", alignItems: "center" }}>
            <input type="checkbox" checked={jsonMode} onChange={(e) => setJsonMode(e.target.checked)} />
            JSON output mode
          </label>
        </div>
      </form>

      {error && <div className="card" style={{ color: "var(--danger)" }}>{error}</div>}

      <div className="card">
        <h3>Response</h3>
        {routeText && <p className="muted" role="status">{routeText}</p>}
        <pre style={{ minHeight: 140, whiteSpace: "pre-wrap" }}>{output || "Output will stream here..."}</pre>
        {usageText && <p className="muted">{usageText}</p>}
      </div>
    </div>
  );
}
