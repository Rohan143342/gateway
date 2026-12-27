"use client";

import { useCallback, useEffect, useState } from "react";

type Model = { id: string; pricing: { input_usd_per_1m: string; output_usd_per_1m: string } | null };

export default function DocsPage() {
  const [tab, setTab] = useState<"curl" | "python" | "javascript">("curl");
  const [models, setModels] = useState<Model[]>([]);
  const [modelsLoading, setModelsLoading] = useState(true);
  const [modelsError, setModelsError] = useState("");
  const [baseUrl, setBaseUrl] = useState("https://YOUR_DOMAIN");
  const [copyMessage, setCopyMessage] = useState("");

  const loadModels = useCallback(async () => {
    setModelsLoading(true);
    setModelsError("");
    try {
      const response = await fetch("/v1/models");
      if (!response.ok) throw new Error("The model-price service returned an error.");
      const data = await response.json();
      setModels(Array.isArray(data.data) ? data.data : []);
    } catch (error) {
      setModelsError(error instanceof Error ? error.message : "Could not load model prices.");
    } finally {
      setModelsLoading(false);
    }
  }, []);

  useEffect(() => {
    setBaseUrl(window.location.origin);
    void loadModels();
  }, [loadModels]);

  const examples = {
    curl: `curl ${baseUrl}/v1/chat/completions \\
  -H "Authorization: Bearer sk-gw-YOUR_API_KEY" \\
  -H "Content-Type: application/json" \\
  -d '{"model":"gateway/auto","messages":[{"role":"user","content":"Hello"}],"max_tokens":128}'`,
    python: `from openai import OpenAI

client = OpenAI(
    base_url="${baseUrl}/v1",
    api_key="sk-gw-YOUR_API_KEY",
)

response = client.chat.completions.create(
    model="gateway/auto",
    messages=[{"role": "user", "content": "Hello"}],
    max_tokens=128,
)`,
    javascript: `import OpenAI from "openai";

const client = new OpenAI({
  baseURL: "${baseUrl}/v1",
  apiKey: "sk-gw-YOUR_API_KEY",
});

const response = await client.chat.completions.create({
  model: "gateway/auto",
  messages: [{ role: "user", content: "Hello" }],
  max_tokens: 128,
});`,
  };

  async function copyExample() {
    try {
      await navigator.clipboard.writeText(examples[tab]);
      setCopyMessage("Copied.");
    } catch {
      setCopyMessage("Copy failed. Select the example and copy it.");
    }
  }

  return (
    <div className="app-page">
      <div className="page-heading">
        <div><p className="eyebrow-label">FIELD MANUAL / API</p><h1>Docs</h1><p className="page-lede">A short path from key to first response.</p></div>
      </div>
      <section className="manual-section" aria-labelledby="quickstart-title">
        <p className="eyebrow-label">01 / QUICKSTART</p>
        <h2 id="quickstart-title">Send a request</h2>
        <p>Create a key and add credits before the first call. <code>gateway/auto</code> selects an active model that fits the request and your routing policies.</p>
        <div className="tabs" role="tablist" aria-label="Code language">
          {(["curl", "python", "javascript"] as const).map((item) => <button key={item} role="tab" aria-selected={tab === item} className={tab === item ? "tab selected" : "tab"} onClick={() => setTab(item)}>{item === "curl" ? "cURL" : item === "python" ? "Python" : "JavaScript"}</button>)}
        </div>
        <div className="code-block">
          <div className="code-block-heading"><span>{tab === "curl" ? "SHELL" : tab.toUpperCase()}</span><button className="button-link" type="button" onClick={() => void copyExample()}>{copyMessage || "Copy"}</button></div>
          <pre><code>{examples[tab]}</code></pre>
        </div>
      </section>
      <section className="manual-section" aria-labelledby="model-rates-title">
        <p className="eyebrow-label">02 / VERIFIED CATALOG</p>
        <h2 id="model-rates-title">Model rates</h2>
        <p>Active models have verified prices. Registry discoveries stay unavailable until model support, provider access, and pricing are reviewed. Auto routing uses only active, priced models; its cost follows the selected model.</p>
        <p><a className="btn btn-secondary" href="/models">Browse the full model catalog</a></p>
        {modelsLoading ? <div className="skeleton skeleton-table" role="status" aria-label="Loading model rates" /> :
          modelsError ? <div className="page-inline-error" role="alert"><p>{modelsError} Check your connection and retry.</p><button className="button-link" type="button" onClick={() => void loadModels()}>Retry</button></div> :
          models.length === 0 ? <p className="muted">No models are currently available.</p> :
          <div className="table-wrap"><table><thead><tr><th>Model</th><th className="numeric">Input / 1M tokens</th><th className="numeric">Output / 1M tokens</th></tr></thead><tbody>{models.map((model) => <tr key={model.id}><td><code>{model.id}</code></td>{model.id === "gateway/auto" ? <><td className="numeric">Dynamic</td><td className="numeric">Based on selected model</td></> : <><td className="numeric">${model.pricing?.input_usd_per_1m || "-"}</td><td className="numeric">${model.pricing?.output_usd_per_1m || "-"}</td></>}</tr>)}</tbody></table></div>}
      </section>
      <section className="manual-section" aria-labelledby="error-codes-title">
        <p className="eyebrow-label">03 / RESPONSES</p>
        <h2 id="error-codes-title">Error codes</h2>
        <div className="table-wrap"><table><thead><tr><th>Code</th><th>Meaning</th></tr></thead><tbody><tr><td><code>insufficient_balance</code></td><td>Balance cannot cover the worst-case cost.</td></tr><tr><td><code>key_spend_limit_exceeded</code></td><td>The key spend limit was reached.</td></tr><tr><td><code>model_not_allowed</code></td><td>The key or account does not allow this model.</td></tr><tr><td><code>api_key_expired</code></td><td>The key expiry time passed.</td></tr><tr><td><code>monthly_budget_exceeded</code></td><td>The account monthly budget was reached.</td></tr></tbody></table></div>
      </section>
      <section className="manual-section" aria-labelledby="billing-rules-title">
        <p className="eyebrow-label">04 / METERING</p>
        <h2 id="billing-rules-title">Billing rules</h2>
        <p>Each request reserves a worst-case cost. The account is charged the actual token cost after the provider responds. Unused hold value is released.</p>
      </section>
    </div>
  );
}
