"use client";

import { useCallback, useEffect, useState } from "react";
import { formatNumber, formatTimestamp } from "../format";
import { workspaceFetch } from "../workspace-api";

type ObservabilityData = {
  generated_at: string;
  window_minutes: number;
  totals: {
    requests: number;
    success_count: number;
    error_count: number;
    success_rate_bps: number;
    throughput_per_minute: number;
    tokens: number;
    cost_nano: number;
    latency_p50_ms: number;
    latency_p95_ms: number;
    latency_max_ms: number;
    ttft_p50_ms: number;
    ttft_p95_ms: number;
  };
  top_errors: Array<{ code: string; count: number }>;
  by_model: Array<{ model: string; requests: number; errors: number; cost_nano: number }>;
  series: Array<{ bucket_start: string; requests: number; success_count: number; error_count: number; latency_p95_ms: number }>;
};

type AlertRule = {
  id: string;
  name: string;
  metric: "success_rate_bps" | "error_count" | "latency_p95_ms" | "throughput_per_minute" | "cost_nano";
  comparator: "lt" | "gt" | "gte";
  threshold: number;
  window_minutes: number;
  enabled: boolean;
};

type ActiveAlert = AlertRule & {
  rule_id: string;
  value: number;
  triggered_at: string;
};

export default function ObservabilityPage() {
  const [windowMinutes, setWindowMinutes] = useState(15);
  const [data, setData] = useState<ObservabilityData | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [refreshing, setRefreshing] = useState(false);
  const [rules, setRules] = useState<AlertRule[]>([]);
  const [activeAlerts, setActiveAlerts] = useState<ActiveAlert[]>([]);
  const [ruleName, setRuleName] = useState("");
  const [ruleMetric, setRuleMetric] = useState<AlertRule["metric"]>("error_count");
  const [ruleComparator, setRuleComparator] = useState<AlertRule["comparator"]>("gt");
  const [ruleThreshold, setRuleThreshold] = useState("10");

  const loadAlerts = useCallback(async () => {
    const [rulesResponse, alertsResponse] = await Promise.all([
      workspaceFetch("/v1/workspace/alert-rules"),
      workspaceFetch("/v1/workspace/alerts"),
    ]);
    if (rulesResponse.ok) setRules((await rulesResponse.json()).data || []);
    if (alertsResponse.ok) setActiveAlerts((await alertsResponse.json()).data || []);
  }, []);

  const load = useCallback(async (manual = false) => {
    if (manual) setRefreshing(true);
    try {
      const response = await workspaceFetch(`/v1/workspace/observability?window_minutes=${windowMinutes}`);
      if (response.status === 401) {
        window.location.href = "/auth";
        return;
      }
      if (!response.ok) throw new Error("Failed to load live observability");
      setData(await response.json());
      setError("");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load live observability");
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, [windowMinutes]);

  useEffect(() => {
    setLoading(true);
    void load();
    void loadAlerts();
    const interval = window.setInterval(() => {
      void load();
      void loadAlerts();
    }, 10_000);
    return () => window.clearInterval(interval);
  }, [load, loadAlerts]);

  const totals = data?.totals;
  const maxRequests = Math.max(1, ...(data?.series.map((point) => point.requests) || [0]));

  async function createRule(event: React.FormEvent) {
    event.preventDefault();
    if (!ruleName.trim()) return;
    const threshold = Number(ruleThreshold);
    if (!Number.isFinite(threshold) || threshold < 0) return;
    await workspaceFetch("/v1/workspace/alert-rules", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        name: ruleName.trim(),
        metric: ruleMetric,
        comparator: ruleComparator,
        threshold: Math.round(threshold),
        window_minutes: windowMinutes,
        enabled: true,
      }),
    });
    setRuleName("");
    await loadAlerts();
  }

  async function toggleRule(rule: AlertRule) {
    await workspaceFetch(`/v1/workspace/alert-rules/${rule.id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...rule, enabled: !rule.enabled }),
    });
    await loadAlerts();
  }

  async function deleteRule(rule: AlertRule) {
    await workspaceFetch(`/v1/workspace/alert-rules/${rule.id}`, { method: "DELETE" });
    await loadAlerts();
  }

  return (
    <div className="app-page">
      <div className="page-heading">
        <div>
          <h1>Observability</h1>
          <p className="page-lede">Live metadata-only health and performance for this workspace.</p>
        </div>
        <div className="action-row">
          <label className="compact-select">Window
            <select className="select" value={windowMinutes} onChange={(event) => setWindowMinutes(Number(event.target.value))}>
              <option value={15}>15 minutes</option>
              <option value={60}>1 hour</option>
              <option value={1440}>24 hours</option>
            </select>
          </label>
          <button className="btn btn-secondary" type="button" disabled={refreshing} onClick={() => void load(true)}>
            {refreshing ? "Refreshing" : "Refresh"}
          </button>
        </div>
      </div>

      {loading ? <div className="page-state" role="status">Connecting to live telemetry</div> :
        error ? <div className="page-state"><p role="alert">{error}</p><button className="btn" type="button" onClick={() => void load(true)}>Retry</button></div> :
        data && totals ? (
          <>
            <div className="observability-status">
              <span className="live-indicator"><span aria-hidden="true" /> Live</span>
              <span>Updated {formatTimestamp(data.generated_at)} · polls every 10 seconds</span>
            </div>

            <section className="metric-grid observability-metrics" aria-label="Live request metrics">
              <div><span>Success rate</span><strong>{(totals.success_rate_bps / 100).toFixed(2)}%</strong></div>
              <div><span>Requests</span><strong>{formatNumber(totals.requests)}</strong></div>
              <div><span>Throughput</span><strong>{totals.throughput_per_minute}/min</strong></div>
              <div><span>Latency p95</span><strong>{totals.latency_p95_ms} ms</strong></div>
              <div><span>TTFT p95</span><strong>{totals.ttft_p95_ms} ms</strong></div>
              <div><span>Spend</span><strong>${(totals.cost_nano / 1_000_000_000).toFixed(6)}</strong></div>
            </section>

            <section className="card observability-chart">
              <div className="section-heading">
                <div><h2>Request volume</h2><p className="muted">{totals.success_count} successful · {totals.error_count} failed</p></div>
              </div>
              {data.series.length === 0 || totals.requests === 0 ? (
                <div className="empty-inline"><h3>No traffic in this window</h3><p>Make a request and it will appear here within 10 seconds.</p></div>
              ) : (
                <div className="traffic-bars" aria-label="Requests by time bucket">
                  {data.series.map((point) => (
                    <div className="traffic-bar-column" key={point.bucket_start} title={`${point.requests} requests · p95 ${point.latency_p95_ms} ms`}>
                      <div
                        className="traffic-bar"
                        style={{ height: `${Math.max(point.requests ? 8 : 2, (point.requests / maxRequests) * 100)}%` }}
                        aria-label={`${point.requests} requests`}
                      />
                    </div>
                  ))}
                </div>
              )}
            </section>

            <div className="observability-grid">
              <section className="card">
                <h2>Top errors</h2>
                {data.top_errors.length === 0 ? <p className="empty-inline">No request errors</p> : (
                  <div className="table-wrap"><table><thead><tr><th>Error</th><th className="numeric">Count</th></tr></thead><tbody>
                    {data.top_errors.map((item) => <tr key={item.code}><td><code>{item.code}</code></td><td className="numeric">{formatNumber(item.count)}</td></tr>)}
                  </tbody></table></div>
                )}
              </section>
              <section className="card">
                <h2>Models</h2>
                {data.by_model.length === 0 ? <p className="empty-inline">No model traffic</p> : (
                  <div className="table-wrap"><table><thead><tr><th>Model</th><th className="numeric">Requests</th><th className="numeric">Errors</th><th className="numeric">Spend</th></tr></thead><tbody>
                    {data.by_model.slice(0, 8).map((item) => (
                      <tr key={item.model}><td><code>{item.model}</code></td><td className="numeric">{formatNumber(item.requests)}</td><td className="numeric">{formatNumber(item.errors)}</td><td className="numeric">${(item.cost_nano / 1_000_000_000).toFixed(6)}</td></tr>
                    ))}
                  </tbody></table></div>
                )}
              </section>
            </div>

            <div className="observability-grid alert-grid">
              <section className="card">
                <div className="section-heading">
                  <div><h2>Active alerts</h2><p className="muted">{activeAlerts.length} triggered</p></div>
                </div>
                {activeAlerts.length === 0 ? (
                  <p className="empty-inline">All alert rules are currently healthy.</p>
                ) : (
                  <div className="alert-list">
                    {activeAlerts.map((alert) => (
                      <div className="alert-row alert-firing" key={alert.rule_id}>
                        <span aria-hidden="true" />
                        <div><strong>{alert.name}</strong><code>{alert.metric}: {formatNumber(alert.value)} {alert.comparator} {formatNumber(alert.threshold)}</code></div>
                        <time>{formatTimestamp(alert.triggered_at)}</time>
                      </div>
                    ))}
                  </div>
                )}
              </section>

              <section className="card">
                <div className="section-heading"><h2>Alert rules</h2></div>
                <form className="alert-rule-form" onSubmit={createRule}>
                  <input className="input" aria-label="Rule name" placeholder="Rule name" value={ruleName} onChange={(event) => setRuleName(event.target.value)} />
                  <select className="select" aria-label="Alert metric" value={ruleMetric} onChange={(event) => setRuleMetric(event.target.value as AlertRule["metric"])}>
                    <option value="error_count">Error count</option>
                    <option value="success_rate_bps">Success rate (bps)</option>
                    <option value="latency_p95_ms">Latency p95 (ms)</option>
                    <option value="throughput_per_minute">Throughput / minute</option>
                    <option value="cost_nano">Spend (nano-USD)</option>
                  </select>
                  <select className="select" aria-label="Comparison" value={ruleComparator} onChange={(event) => setRuleComparator(event.target.value as AlertRule["comparator"])}>
                    <option value="gt">Greater than</option>
                    <option value="gte">Greater or equal</option>
                    <option value="lt">Less than</option>
                  </select>
                  <input className="input" aria-label="Alert threshold" type="number" min="0" value={ruleThreshold} onChange={(event) => setRuleThreshold(event.target.value)} />
                  <button className="btn" type="submit">Add rule</button>
                </form>
                {rules.length === 0 ? <p className="empty-inline">No alert rules configured</p> : (
                  <div className="alert-rule-list">
                    {rules.map((rule) => (
                      <div className="alert-rule-row" key={rule.id}>
                        <div><strong>{rule.name}</strong><code>{rule.metric} {rule.comparator} {formatNumber(rule.threshold)} · {rule.window_minutes}m</code></div>
                        <button type="button" className="btn btn-secondary btn-small" onClick={() => void toggleRule(rule)}>{rule.enabled ? "Disable" : "Enable"}</button>
                        <button type="button" className="icon-button" aria-label={`Delete ${rule.name}`} onClick={() => void deleteRule(rule)}>×</button>
                      </div>
                    ))}
                  </div>
                )}
              </section>
            </div>
          </>
        ) : null
      }
    </div>
  );
}
