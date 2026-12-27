"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";

type MarketModel = {
  id: string;
  display_name: string;
  provider: string;
  availability: "available" | "verification_pending";
  pricing?: { input_usd_per_1m: string; output_usd_per_1m: string } | null;
};

type CatalogResponse = {
  data?: MarketModel[];
  available_count?: number;
  verification_pending_count?: number;
  total_discovered_count?: number;
};

const announcementText = process.env.NEXT_PUBLIC_ANNOUNCEMENT_TEXT?.trim() || "";

export default function HomePage() {
  const router = useRouter();
  const brandName = process.env.NEXT_PUBLIC_BRAND_NAME?.trim() || "Gateway";
  const searchRef = useRef<HTMLInputElement>(null);
  const [models, setModels] = useState<MarketModel[]>([]);
  const [activeCount, setActiveCount] = useState(0);
  const [pendingCount, setPendingCount] = useState(0);
  const [search, setSearch] = useState("");
  const [loading, setLoading] = useState(true);
  const [catalogError, setCatalogError] = useState("");
  const [noticeDismissed, setNoticeDismissed] = useState(true);

  const loadCatalog = useCallback(async () => {
    setLoading(true);
    setCatalogError("");
    try {
      const response = await fetch("/v1/catalog?limit=8&offset=0");
      if (!response.ok) throw new Error("The model catalog returned an error.");
      const data: CatalogResponse = await response.json();
      setModels(Array.isArray(data.data) ? data.data.filter((model) => model.availability === "available") : []);
      setActiveCount(data.available_count || 0);
      setPendingCount(data.verification_pending_count || 0);
    } catch (error) {
      setCatalogError(error instanceof Error ? error.message : "Could not load the model catalog.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    setNoticeDismissed(window.localStorage.getItem("landing-announcement-dismissed") === "1");
    void loadCatalog();
    function onSearchShortcut(event: KeyboardEvent) {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        searchRef.current?.focus();
      }
    }
    document.addEventListener("keydown", onSearchShortcut);
    return () => document.removeEventListener("keydown", onSearchShortcut);
  }, [loadCatalog]);

  function dismissNotice() {
    setNoticeDismissed(true);
    window.localStorage.setItem("landing-announcement-dismissed", "1");
  }

  function submitSearch(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const query = search.trim();
    router.push(query ? `/models?query=${encodeURIComponent(query)}` : "/models");
  }

  return (
    <div className="tape-landing">
      <a className="landing-skip" href="#landing-main">Skip to content</a>
      {announcementText && !noticeDismissed && (
        <div className="landing-announcement" role="status">
          <p>{announcementText}</p>
          <button type="button" aria-label="Dismiss maintenance notice" onClick={dismissNotice}>Dismiss</button>
        </div>
      )}
      <header className="tape-public-nav">
        <Link className="tape-public-brand" href="/" aria-label={`${brandName} home`}>
          <span className="tape-brand-mark" aria-hidden="true">T</span>
          <span>{brandName}</span>
        </Link>
        <nav aria-label="Main navigation">
          <Link href="/models">Models</Link>
          <Link href="/docs">Docs</Link>
          <Link href="/auth">Sign in</Link>
          <Link className="tape-nav-action" href="/auth">Create account</Link>
        </nav>
      </header>

      <main id="landing-main" className="tape-landing-main">
        <section className="tape-landing-intro" aria-labelledby="landing-title">
          <p className="eyebrow-label">A PREPAID API GATEWAY / TRANSPARENT PER-TOKEN COST</p>
          <div className="tape-landing-intro-grid">
            <h1 id="landing-title">Usage,<br /><em>down to the token.</em></h1>
            <div className="tape-landing-summary">
              <p>Every request leaves a line: model, tokens, status, exact charge. Keep the whole flow readable from the first call onward.</p>
              <form className="tape-model-search" onSubmit={submitSearch} role="search">
                <label htmlFor="landing-model-search">Find a callable model</label>
                <div>
                  <input ref={searchRef} id="landing-model-search" value={search} onChange={(event) => setSearch(event.target.value)} aria-label="Search models" placeholder="Search models and providers" />
                  <kbd>Ctrl K</kbd>
                  <button className="button-link" type="submit">Search</button>
                </div>
              </form>
            </div>
          </div>
          <dl className="tape-landing-facts">
            <div><dt>CALLABLE MODELS</dt><dd>{loading ? "—" : activeCount.toLocaleString("en-US")}</dd></div>
            <div><dt>AWAITING VERIFICATION</dt><dd>{loading ? "—" : pendingCount.toLocaleString("en-US")}</dd></div>
            <div><dt>API ENDPOINT</dt><dd><code>/v1/chat/completions</code></dd></div>
          </dl>
        </section>

        <section className="tape-public-catalog" aria-labelledby="live-catalog-title">
          <div className="tape-section-heading">
            <div><p className="eyebrow-label">LIVE CATALOG / VERIFIED PRICES</p><h2 id="live-catalog-title">Models you can call</h2></div>
            <Link href="/models">Full catalog <span aria-hidden="true">→</span></Link>
          </div>
          {pendingCount > 0 && (
            <p className="tape-pending-note">
              {pendingCount.toLocaleString("en-US")} registry {pendingCount === 1 ? "discovery is" : "discoveries are"} awaiting verification.{" "}
              <Link href="/models?availability=verification_pending">Browse discoveries</Link>
            </p>
          )}
          {loading ? <div className="skeleton skeleton-table" role="status" aria-label="Loading callable models" /> :
            catalogError ? <div className="page-inline-error" role="alert"><p>{catalogError} Check your connection and retry.</p><button className="button-link" type="button" onClick={() => void loadCatalog()}>Retry</button></div> :
            models.length ? (
              <div className="table-wrap">
                <table className="tape-public-table">
                  <thead><tr><th>Provider</th><th>Model</th><th className="numeric">Input / 1M</th><th className="numeric">Output / 1M</th></tr></thead>
                  <tbody>{models.slice(0, 6).map((model) => (
                    <tr key={model.id}>
                      <td>{model.provider}</td><td><code>{model.id}</code></td>
                      <td className="numeric">${model.pricing?.input_usd_per_1m || "—"}</td>
                      <td className="numeric">${model.pricing?.output_usd_per_1m || "—"}</td>
                    </tr>
                  ))}</tbody>
                </table>
              </div>
            ) : <p className="empty-inline">No verified models can be called right now. Check the catalog again later.</p>}
        </section>

        <section className="tape-landing-quickstart" aria-labelledby="landing-quickstart-title">
          <div><p className="eyebrow-label">FIRST CALL</p><h2 id="landing-quickstart-title">One endpoint. A clear charge for every request.</h2><p>Create a key, add credits, and start with the actual base URL shown in Docs.</p></div>
          <div className="landing-next-steps"><Link className="btn" href="/auth">Create account</Link><Link href="/docs">Read the quickstart <span aria-hidden="true">→</span></Link></div>
        </section>
      </main>
      <footer className="tape-landing-footer">
        <Link className="tape-public-brand" href="/"><span className="tape-brand-mark" aria-hidden="true">T</span><span>{brandName}</span></Link>
        <span>Metered requests. Explicit prices. Workspace controls.</span>
      </footer>
    </div>
  );
}
