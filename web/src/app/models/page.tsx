"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useState } from "react";

type ModelPricing = {
  price_version: string;
  provider: string;
  context_window: number;
  max_output_tokens: number;
  long_context_threshold: number | null;
  input_usd_per_1m: string;
  output_usd_per_1m: string;
  cached_read_usd_per_1m: string;
  long_input_usd_per_1m: string | null;
  long_cached_read_usd_per_1m: string | null;
  long_output_usd_per_1m: string | null;
  cache_write_5m_usd_per_1m: string | null;
  cache_write_1h_usd_per_1m: string | null;
  markup_bps: number;
  supports_tools: boolean;
  supports_json_mode: boolean;
  supports_caching: boolean;
  supports_vision: boolean;
  supports_reasoning: boolean;
};

type ModelItem = {
  id: string;
  display_name: string;
  provider: string;
  api_surface: string;
  availability: "available" | "verification_pending";
  catalog_source_url?: string | null;
  pricing?: ModelPricing | null;
  capabilities?: Record<string, unknown> | null;
  registry_pricing?: Record<string, number> | null;
  pricing_source_url?: string | null;
};

type CatalogSummary = {
  available_count: number;
  verification_pending_count: number;
  total_discovered_count: number;
};

const modalityTabs = [
  { id: "text", label: "Text", icon: "T", surfaces: ["chat_completions", "text_completions", "responses"] },
  { id: "image", label: "Image", icon: "▧", surfaces: ["image_generation", "image_edit"] },
  { id: "video", label: "Video", icon: "▷", surfaces: ["video"] },
  { id: "speech", label: "Speech", icon: "◖", surfaces: ["audio_speech"] },
  { id: "transcription", label: "Transcription", icon: "♩", surfaces: ["audio_transcription"] },
  { id: "embeddings", label: "Embeddings", icon: "◌", surfaces: ["embeddings"] },
  { id: "rerank", label: "Rerank", icon: "↕", surfaces: ["rerank"] },
  { id: "decisions", label: "Decisions", icon: "⌁", surfaces: ["decisions", "evaluation", "guardrail"] },
  { id: "other", label: "Other APIs", icon: "≋", surfaces: ["realtime", "moderation", "other"] },
] as const;

const PAGE_SIZE = 100;

export default function ModelsPage() {
  const [models, setModels] = useState<ModelItem[]>([]);
  const [summary, setSummary] = useState<CatalogSummary>({
    available_count: 0,
    verification_pending_count: 0,
    total_discovered_count: 0,
  });
  const [query, setQuery] = useState("");
  const [provider, setProvider] = useState("all");
  const [surface, setSurface] = useState("all");
  const [modality, setModality] = useState("text");
  const [availability, setAvailability] = useState("all");
  const [visibleCount, setVisibleCount] = useState(PAGE_SIZE);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  const loadCatalog = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const allModels = new Map<string, ModelItem>();
      let offset = 0;
      let total = 0;
      let activeCount = 0;
      do {
        const response = await fetch(`/v1/catalog?limit=2000&offset=${offset}`);
        const data = await response.json();
        if (!response.ok) throw new Error(data?.error?.message || "Unable to load the model catalog.");
        total = data.total_discovered_count || 0;
        activeCount = data.available_count || 0;
        for (const model of data.data || []) {
          allModels.set(`${model.id}:${model.api_surface}`, model);
        }
        offset += data.limit || 2000;
      } while (offset < total);
      setModels(Array.from(allModels.values()));
      setSummary({
        available_count: activeCount,
        verification_pending_count: total,
        total_discovered_count: total,
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to load the model catalog.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const initialQuery = params.get("query") || "";
    const initialSurface = params.get("surface") || "all";
    const initialAvailability = params.get("availability");
    setQuery(initialQuery);
    setSurface(initialSurface);
    if (initialAvailability === "available" || initialAvailability === "verification_pending") {
      setAvailability(initialAvailability);
    }
    if (initialQuery && initialSurface === "all") setModality("all");
    if (initialSurface !== "all") {
      const matching = modalityTabs.find((tab) => (tab.surfaces as readonly string[]).includes(initialSurface));
      if (matching) setModality(matching.id);
    }
    if (initialAvailability === "verification_pending") setModality("all");
    void loadCatalog();
  }, [loadCatalog]);

  const providers = useMemo(
    () => Array.from(new Set(models.map((model) => model.provider))).sort(),
    [models],
  );
  const surfaces = useMemo(
    () => Array.from(new Set(models.map((model) => model.api_surface))).sort(),
    [models],
  );
  const filtered = useMemo(() => {
    const needle = query.trim().toLowerCase();
    return models.filter((model) => {
      const selected = modalityTabs.find((tab) => tab.id === modality);
      if (selected && !(selected.surfaces as readonly string[]).includes(model.api_surface)) return false;
      if (provider !== "all" && model.provider !== provider) return false;
      if (surface !== "all" && model.api_surface !== surface) return false;
      if (availability !== "all" && model.availability !== availability) return false;
      if (!needle) return true;
      const capabilityText = JSON.stringify(model.capabilities || {}).toLowerCase();
      return `${model.id} ${model.display_name} ${model.provider} ${model.api_surface} ${capabilityText}`
        .toLowerCase()
        .includes(needle);
    });
  }, [availability, modality, models, provider, query, surface]);
  const visibleModels = filtered.slice(0, visibleCount);

  function resetFilters() {
    setQuery("");
    setProvider("all");
    setSurface("all");
    setModality("text");
    setAvailability("all");
    setVisibleCount(PAGE_SIZE);
  }

  return (
    <div className="app-page model-catalog-page">
      <div className="page-heading">
        <div>
          <p className="eyebrow-label">MODEL DIRECTORY</p>
          <h1>Find the right model for your next build.</h1>
          <p className="page-lede">Compare models from every provider in one place. Check pricing, context, and capabilities before you route a request.</p>
        </div>
        <Link className="btn btn-secondary" href="/docs">API quickstart</Link>
      </div>

      <section className="catalog-auto-callout" aria-label="Automatic model routing">
        <div><span className="eyebrow-label">GATEWAY AUTO</span><h2>Let each request find its model.</h2><p>Use <code>gateway/auto</code> to route across live, priced models that meet the request and your workspace policies.</p></div>
        <Link className="btn" href="/playground">Try automatic routing</Link>
      </section>

      <section className="catalog-summary" aria-label="Catalog totals">
        <div className="catalog-stat">
          <span>Callable now</span>
          <strong>{summary.available_count.toLocaleString("en-US")}</strong>
            <small>Ready to use with your key</small>
        </div>
        <div className="catalog-stat">
          <span>Registry discoveries</span>
          <strong>{summary.total_discovered_count.toLocaleString("en-US")}</strong>
            <small>New models under review</small>
        </div>
        <div className="catalog-stat">
          <span>Providers found</span>
          <strong>{providers.length.toLocaleString("en-US")}</strong>
            <small>One API, many providers</small>
        </div>
      </section>

      <div className="model-modality-tabs" role="tablist" aria-label="Filter models by capability">
        {modalityTabs.map((tab) => {
          const count = models.filter((model) => (tab.surfaces as readonly string[]).includes(model.api_surface)).length;
          return (
            <button
              key={tab.id}
              type="button"
              role="tab"
              aria-selected={modality === tab.id}
              className={modality === tab.id ? "is-active" : ""}
              onClick={() => { setModality(tab.id); setSurface("all"); setVisibleCount(PAGE_SIZE); }}
            >
              <span aria-hidden="true">{tab.icon}</span>{tab.label}<small>{loading ? "…" : count.toLocaleString("en-US")}</small>
            </button>
          );
        })}
      </div>

      <section className="catalog-browser" aria-label="Browse models">
        <div className="catalog-toolbar">
          <label className="catalog-search">
            Search models
            <input
              className="input"
              type="search"
              value={query}
              onChange={(event) => { setQuery(event.target.value); setVisibleCount(PAGE_SIZE); }}
              placeholder="Try GPT, Claude, Gemini, tools…"
            />
          </label>
          <label>
            Provider
            <select className="select" value={provider} onChange={(event) => { setProvider(event.target.value); setVisibleCount(PAGE_SIZE); }}>
              <option value="all">All providers</option>
              {providers.map((item) => <option key={item} value={item}>{item}</option>)}
            </select>
          </label>
          <label>
            API surface
            <select className="select" value={surface} onChange={(event) => {
              const nextSurface = event.target.value;
              setSurface(nextSurface);
              const matching = modalityTabs.find((tab) => (tab.surfaces as readonly string[]).includes(nextSurface));
              setModality(nextSurface === "all" ? "all" : matching?.id || "all");
              setVisibleCount(PAGE_SIZE);
            }}>
              <option value="all">All APIs</option>
              {surfaces.map((item) => <option key={item} value={item}>{item.replaceAll("_", " ")}</option>)}
            </select>
          </label>
          <label>
            Availability
            <select className="select" value={availability} onChange={(event) => { setAvailability(event.target.value); setVisibleCount(PAGE_SIZE); }}>
              <option value="all">All models</option>
              <option value="available">Callable</option>
              <option value="verification_pending">Review pending</option>
            </select>
          </label>
          <button type="button" className="btn btn-secondary" onClick={resetFilters}>Reset</button>
        </div>

        <div className="catalog-results-header" aria-live="polite">
          <span>{loading ? "Loading registry catalog…" : `${filtered.length.toLocaleString("en-US")} models`}</span>
          {!loading && <span>Showing {Math.min(visibleCount, filtered.length).toLocaleString("en-US")}</span>}
        </div>

        {loading ? (
          <div className="page-state" role="status">Loading model catalog</div>
        ) : error ? (
          <div className="page-state">
            <p role="alert">{error}</p>
            <button type="button" className="btn" onClick={() => void loadCatalog()}>Try again</button>
          </div>
        ) : filtered.length === 0 ? (
          <div className="empty-inline">
            <h2>No matching models</h2>
            <p>Try a different search or reset the filters.</p>
            <button type="button" className="btn btn-secondary" onClick={resetFilters}>Reset filters</button>
          </div>
        ) : (
          <>
            <div className="model-list" role="list" aria-label="Model catalog results">
              {visibleModels.map((model) => (
                <article className="model-entry" role="listitem" key={`${model.id}:${model.api_surface}`}>
                  <div className="model-entry-main">
                    <div className="model-meta">
                      <span>{model.provider}</span>
                      <span aria-hidden="true">·</span>
                      <span>{model.api_surface.replaceAll("_", " ")}</span>
                    </div>
                    <h2>{model.display_name}</h2>
                    <code className="model-id">{model.id}</code>
                    {model.catalog_source_url && (
                      <a className="model-source" href={model.catalog_source_url} target="_blank" rel="noreferrer">
                        LiteLLM registry source
                      </a>
                    )}
                  </div>
                  <div className="model-entry-status">
                    <span className={model.availability === "available" ? "availability-tag available" : "availability-tag pending"}>
                      {model.availability === "available" ? "Callable" : "Review pending"}
                    </span>
                    {model.pricing ? (
                      <div className="model-price-summary">
                        <span>Input <strong>${model.pricing.input_usd_per_1m}</strong> / 1M</span>
                        <span>Output <strong>${model.pricing.output_usd_per_1m}</strong> / 1M</span>
                      </div>
                    ) : null}
                  </div>
                  <details className="model-entry-details">
                    <summary>Model details</summary>
                    {model.pricing && (
                      <dl className="model-details-grid">
                        <Detail label="Price version" value={model.pricing.price_version} />
                        <Detail label="Context window" value={model.pricing.context_window.toLocaleString("en-US")} />
                        <Detail label="Maximum output" value={model.pricing.max_output_tokens.toLocaleString("en-US")} />
                        <Detail label="Cached input / 1M" value={`$${model.pricing.cached_read_usd_per_1m}`} />
                        <Detail label="Cache write (5m)" value={priceOrDash(model.pricing.cache_write_5m_usd_per_1m)} />
                        <Detail label="Cache write (1h)" value={priceOrDash(model.pricing.cache_write_1h_usd_per_1m)} />
                        <Detail label="Tools" value={yesNo(model.pricing.supports_tools)} />
                        <Detail label="JSON mode" value={yesNo(model.pricing.supports_json_mode)} />
                        <Detail label="Prompt caching" value={yesNo(model.pricing.supports_caching)} />
                        <Detail label="Vision" value={yesNo(model.pricing.supports_vision)} />
                        <Detail label="Reasoning" value={yesNo(model.pricing.supports_reasoning)} />
                      </dl>
                    )}
                    {model.registry_pricing && Object.keys(model.registry_pricing).length > 0 && (
                      <>
                        <h3 className="catalog-registry-pricing-title">LiteLLM registry pricing snapshot</h3>
                        <p className="catalog-safety-note">Reference rates from the pinned registry. A listed rate does not make a model callable.</p>
                        <dl className="model-details-grid">
                          {Object.entries(model.registry_pricing).map(([key, value]) => (
                            <Detail key={key} label={key.replaceAll("_", " ")} value={formatRegistryPrice(value)} />
                          ))}
                        </dl>
                        {model.pricing_source_url && <a className="model-source" href={model.pricing_source_url} target="_blank" rel="noreferrer">Pricing registry source</a>}
                      </>
                    )}
                    {model.capabilities && Object.keys(model.capabilities).length > 0 ? (
                      <dl className="model-details-grid">
                        {Object.entries(model.capabilities).map(([key, value]) => (
                          <Detail key={key} label={key.replaceAll("_", " ")} value={formatCapability(value)} />
                        ))}
                      </dl>
                    ) : !model.pricing ? (
                      <p className="muted">No capability metadata was published for this registry entry.</p>
                    ) : null}
                    {model.availability === "verification_pending" && (
                      <p className="catalog-safety-note">Discovery metadata only. This model cannot receive requests or affect billing.</p>
                    )}
                  </details>
                </article>
              ))}
            </div>
            {visibleCount < filtered.length && (
              <div className="catalog-load-more">
                <button type="button" className="btn btn-secondary" onClick={() => setVisibleCount((count) => count + PAGE_SIZE)}>
                  Show {Math.min(PAGE_SIZE, filtered.length - visibleCount)} more
                </button>
              </div>
            )}
          </>
        )}
      </section>
    </div>
  );
}

function Detail({ label, value }: { label: string; value: string }) {
  return <div><dt>{label}</dt><dd>{value}</dd></div>;
}

function yesNo(value: boolean) {
  return value ? "Yes" : "No";
}

function priceOrDash(value: string | null) {
  return value ? `$${value}` : "-";
}

function formatCapability(value: unknown): string {
  if (value === null || typeof value === "undefined") return "—";
  if (typeof value === "number") return value.toLocaleString("en-US");
  if (typeof value === "string" || typeof value === "boolean") return String(value);
  return JSON.stringify(value);
}

function formatRegistryPrice(value: number): string {
  if (!Number.isFinite(value) || value < 0) return "—";
  return `$${(value * 1_000_000).toLocaleString("en-US", { maximumFractionDigits: 4 })} per 1M units`;
}
