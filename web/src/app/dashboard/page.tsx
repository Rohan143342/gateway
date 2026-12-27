"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { formatNumber, formatRequestTime } from "../format";
import { workspaceFetch } from "../workspace-api";

type UsageSeriesItem = {
  day_utc: string;
  cost_nano: number;
};

type Overview = {
  balance: { available_usd: string; held_usd: string };
  month_spend_nano: number;
  usage_series: UsageSeriesItem[];
};

type LogRow = {
  request_id: string;
  created_at: string;
  public_model_id: string;
  provider_name: string;
  served_model: string;
  status_code: number;
  latency_ms: number;
  ttft_ms: number | null;
  prompt_tokens: number;
  completion_tokens: number;
  cost_nano: number;
  error_code: string | null;
  is_streaming: boolean;
};

type DailySpendPoint = { day: string; cost_nano: number };

function buildDailySpendSeries(rows: UsageSeriesItem[]): DailySpendPoint[] {
  const spendByDay = new Map<string, number>();
  for (const row of rows) {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(row.day_utc) || !Number.isSafeInteger(row.cost_nano) || row.cost_nano < 0) {
      throw new Error("Daily usage data was invalid.");
    }
    spendByDay.set(row.day_utc, (spendByDay.get(row.day_utc) || 0) + row.cost_nano);
  }
  const today = new Date();
  const todayUtc = Date.UTC(today.getUTCFullYear(), today.getUTCMonth(), today.getUTCDate());
  return Array.from({ length: 30 }, (_, index) => {
    const day = new Date(todayUtc - (29 - index) * 86_400_000).toISOString().slice(0, 10);
    return { day, cost_nano: spendByDay.get(day) || 0 };
  });
}

function SpendTrend({ series }: { series: DailySpendPoint[] }) {
  const maximum = Math.max(...series.map((point) => point.cost_nano), 0);
  const scale = maximum || 1;
  const coordinates = series.map((point, index) => ({
    x: (index / Math.max(1, series.length - 1)) * 640,
    y: 92 - (point.cost_nano / scale) * 70,
  }));
  const path = coordinates.map((point, index) => `${index ? "L" : "M"}${point.x.toFixed(1)} ${point.y.toFixed(1)}`).join(" ");
  const peak = `$${(maximum / 1_000_000_000).toFixed(9)}`;

  return (
    <div className="instrument-trend">
      <div className="instrument-trend-scale"><span>{peak} / day</span><span>$0.000000000</span></div>
      <svg viewBox="0 0 640 104" role="img" aria-label={`Daily spend over the last 30 days, peak ${peak} per day`}>
        {[22, 57, 92].map((y) => <line key={y} x1="0" x2="640" y1={y} y2={y} className="trend-gridline" />)}
        <path d={path} className="trend-line" />
        {coordinates.length > 0 && <circle cx={coordinates[coordinates.length - 1].x} cy={coordinates[coordinates.length - 1].y} r="3" className="trend-point" />}
      </svg>
      <div className="instrument-trend-axis"><span>{series[0]?.day.slice(5)}</span><span>{series[15]?.day.slice(5)}</span><span>{series[29]?.day.slice(5)} UTC</span></div>
    </div>
  );
}

export default function OverviewPage() {
  const [overview, setOverview] = useState<Overview | null>(null);
  const [logs, setLogs] = useState<LogRow[]>([]);
  const [freshRequestIds, setFreshRequestIds] = useState<string[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [copyMessage, setCopyMessage] = useState("");
  const [baseUrl, setBaseUrl] = useState("https://YOUR_DOMAIN");
  const previousRequestIds = useRef(new Set<string>());

  const load = useCallback(async (silent = false) => {
    if (!silent) setLoading(true);
    setError("");
    try {
      const [overviewResponse, logsResponse] = await Promise.all([
        workspaceFetch("/v1/dashboard/overview"),
        workspaceFetch("/v1/workspace/logs?page_size=10"),
      ]);
      if (overviewResponse.status === 401 || logsResponse.status === 401) {
        window.location.href = "/auth";
        return;
      }
      if (!overviewResponse.ok) throw new Error("Could not load workspace balance.");
      if (!logsResponse.ok) throw new Error("Could not load recent requests.");
      const [overviewData, logsData]: [Overview, { data: LogRow[] }] = await Promise.all([
        overviewResponse.json(),
        logsResponse.json(),
      ]);
      if (!overviewData.balance || typeof overviewData.balance.available_usd !== "string" ||
          typeof overviewData.balance.held_usd !== "string" ||
          !Number.isSafeInteger(overviewData.month_spend_nano) ||
          !Array.isArray(overviewData.usage_series) ||
          !Array.isArray(logsData.data)) {
        throw new Error("Workspace activity data was invalid.");
      }
      const recentLogs = logsData.data;
      buildDailySpendSeries(overviewData.usage_series);
      const priorIds = previousRequestIds.current;
      setFreshRequestIds(priorIds.size
        ? recentLogs.filter((row) => !priorIds.has(row.request_id)).map((row) => row.request_id)
        : []);
      previousRequestIds.current = new Set(recentLogs.map((row) => row.request_id));
      setOverview(overviewData);
      setLogs(recentLogs);
      if (priorIds.size && recentLogs.some((row) => !priorIds.has(row.request_id))) {
        window.setTimeout(() => setFreshRequestIds([]), 500);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load workspace activity.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
    setBaseUrl(window.location.origin);
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible") void load(true);
    }, 15_000);
    return () => window.clearInterval(timer);
  }, [load]);

  const dailySpend = useMemo(
    () => overview ? buildDailySpendSeries(overview.usage_series) : [],
    [overview],
  );

  const curl = `curl ${baseUrl}/v1/chat/completions \\
  -H "Authorization: Bearer sk-gw-YOUR_API_KEY" \\
  -H "Content-Type: application/json" \\
  -d '{"model":"gateway/auto","messages":[{"role":"user","content":"Hello"}],"max_tokens":128}'`;

  async function copyCurl() {
    try {
      await navigator.clipboard.writeText(curl);
      setCopyMessage("Copied.");
    } catch {
      setCopyMessage("Copy failed. Select the command and copy it.");
    }
  }

  if (loading) {
    return (
      <div className="app-page">
        <div className="page-heading"><div className="skeleton skeleton-heading" /><div className="skeleton skeleton-control" /></div>
        <div className="skeleton skeleton-total" />
        <div className="tape-skeleton" role="status" aria-label="Loading recent requests">
          {[0, 1, 2, 3].map((item) => <div className="skeleton skeleton-tape-row" key={item} />)}
        </div>
      </div>
    );
  }

  if (error) {
    return (
      <div className="app-page page-error" role="alert">
        <p className="eyebrow-label">WORKSPACE ACTIVITY</p>
        <h1>Requests are unavailable</h1>
        <p>{error} Check your connection, then try again.</p>
        <button className="btn" type="button" onClick={() => void load()}>Try again</button>
      </div>
    );
  }

  if (!overview) {
    return <div className="app-page page-error" role="alert"><p>Workspace data was empty. Reload to try again.</p><button className="btn" type="button" onClick={() => void load()}>Reload</button></div>;
  }

  const totalSpent = overview.month_spend_nano / 1_000_000_000;
  const latestRequest = logs[0];

  return (
    <div className="app-page overview-page">
      <div className="page-heading">
        <div>
          <p className="eyebrow-label">WORKSPACE / ACTIVITY</p>
          <h1>Overview</h1>
          <p className="page-lede">Recent requests, in the order they arrived.</p>
        </div>
        <button className="btn btn-secondary" type="button" onClick={() => void load()}>Refresh tape</button>
      </div>

      <section className="tape-total amber-instrument" aria-label="Month-to-date spend">
        <div className="instrument-readout">
          <div>
            <span className="eyebrow-label">SPENT THIS MONTH · USD</span>
            <strong className="tape-total-amount">${totalSpent.toFixed(9)}</strong>
          </div>
          <dl>
            <div><dt>Available</dt><dd className="money-number">${overview.balance.available_usd}</dd></div>
            <div><dt>Held</dt><dd className="money-number">${overview.balance.held_usd}</dd></div>
          </dl>
        </div>
        <div className="instrument-chart">
          <div className="instrument-chart-heading">
            <span className="eyebrow-label">DAILY SPEND · LAST 30 DAYS</span>
            <span>USD / DAY</span>
          </div>
          {overview.usage_series.length
            ? <SpendTrend series={dailySpend} />
            : <p className="instrument-chart-empty">No request spend in the last 30 days.</p>}
        </div>
      </section>

      {logs.length ? (
        <section className="tape-section" aria-labelledby="latest-requests-title">
          <div className="tape-section-heading">
            <h2 id="latest-requests-title">Request tape</h2>
            <Link href="/logs">All requests <span aria-hidden="true">→</span></Link>
          </div>
          <div className="overview-tape-layout">
            <div className="overview-tape-list">
              <div className="tape-column-labels" aria-hidden="true">
                <span>TIME · UTC</span><span>STATUS</span><span>MODEL</span><span>TOKENS IN / OUT</span><span>LATENCY</span><span className="numeric">COST</span>
              </div>
              <ol className="tape-list">
                {logs.map((row, index) => (
                  <li className={`tape-entry ${index === 0 ? "is-latest" : ""} ${freshRequestIds.includes(row.request_id) ? "is-new" : ""}`} key={row.request_id}>
                    <time dateTime={row.created_at}>{formatRequestTime(row.created_at)}</time>
                    <span className={row.status_code >= 200 && row.status_code < 300 ? "tape-status status-success" : "tape-status status-error"}>{row.status_code}</span>
                    <code className="tape-model">{row.public_model_id}</code>
                    <span className="tape-token-counts">
                      <span><b>IN</b> {formatNumber(row.prompt_tokens)}</span>
                      <span><b>OUT</b> {formatNumber(row.completion_tokens)}</span>
                    </span>
                    <span className="tape-latency">{row.latency_ms} ms</span>
                    <strong className="tape-cost">${(row.cost_nano / 1_000_000_000).toFixed(9)}</strong>
                  </li>
                ))}
              </ol>
              <footer className="tape-running-total">
                <span>Month-to-date total</span>
                <strong>${totalSpent.toFixed(9)}</strong>
                <span className="tape-total-note">Includes requests outside this page.</span>
              </footer>
            </div>
            {latestRequest && (
              <aside className="overview-inspector" aria-labelledby="latest-request-title">
                <p className="eyebrow-label">LATEST REQUEST · {formatRequestTime(latestRequest.created_at)}</p>
                <h3 id="latest-request-title">Request inspector</h3>
                <strong className="overview-inspector-cost">${(latestRequest.cost_nano / 1_000_000_000).toFixed(9)}</strong>
                <dl>
                  <div><dt>Request ID</dt><dd><code>{latestRequest.request_id}</code></dd></div>
                  <div><dt>Provider</dt><dd>{latestRequest.provider_name || "Not reported"}</dd></div>
                  <div><dt>Served model</dt><dd><code>{latestRequest.served_model || latestRequest.public_model_id}</code></dd></div>
                  <div><dt>Status</dt><dd><span className={latestRequest.status_code >= 200 && latestRequest.status_code < 300 ? "status-success" : "status-error"}>{latestRequest.status_code}{latestRequest.error_code ? ` · ${latestRequest.error_code}` : ""}</span></dd></div>
                  <div><dt>Latency</dt><dd>{latestRequest.latency_ms} ms</dd></div>
                  <div><dt>First token</dt><dd>{latestRequest.ttft_ms === null ? "Not reported" : `${latestRequest.ttft_ms} ms`}</dd></div>
                  <div><dt>Tokens in/out</dt><dd>{formatNumber(latestRequest.prompt_tokens)} / {formatNumber(latestRequest.completion_tokens)}</dd></div>
                </dl>
                <Link href="/logs">Open logs →</Link>
              </aside>
            )}
          </div>
        </section>
      ) : (
        <section className="first-request" aria-labelledby="first-request-title">
          <div className="first-request-intro">
            <p className="eyebrow-label">NO REQUESTS RECORDED</p>
            <h2 id="first-request-title">Make the first request.</h2>
            <p>Create a key, add credits, then run this command. The model router selects from models enabled for this workspace.</p>
            <div className="action-row">
              <Link className="btn" href="/keys">Create key</Link>
              <Link className="btn btn-secondary" href="/credits">Add credits</Link>
            </div>
          </div>
          <div className="code-block first-request-code">
            <div className="code-block-heading">
              <span>RUN WITH cURL</span>
              <button className="button-link" type="button" onClick={() => void copyCurl()}>{copyMessage || "Copy"}</button>
            </div>
            <pre><code>{curl}</code></pre>
          </div>
        </section>
      )}
    </div>
  );
}
