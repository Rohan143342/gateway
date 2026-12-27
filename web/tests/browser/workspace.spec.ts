import { expect, test, type Page } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";

type MockLog = {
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
  key_prefix: string;
  served_model: string;
  error_code: string | null;
  is_streaming: boolean;
};

async function installApiMocks(page: Page) {
  const keys: Record<string, unknown>[] = [];
  const logs: MockLog[] = [];
  const byokProviders: Array<{ provider_name: string; updated_at: string }> = [];

  await page.route("**/v1/auth/signup", (route) => route.fulfill({ json: { verification_required: true } }));
  await page.route("**/v1/auth/verify-email", (route) => route.fulfill({ json: { verified: true } }));
  await page.route("**/v1/auth/login", (route) => route.fulfill({ json: { authenticated: true } }));
  await page.route("**/v1/auth/logout", (route) => route.fulfill({ json: { status: "logged_out" } }));
  await page.route("**/v1/auth/me", (route) => route.fulfill({ json: { email: "developer@example.com", data_retention_days: 90, default_routing_policy: "reliable" } }));
  await page.route("**/v1/auth/google/status", (route) => route.fulfill({ json: { enabled: false } }));
  await page.route("**/v1/workspace/list", (route) => route.fulfill({ json: { data: [
    { workspace_id: "workspace-1", name: "Default Workspace", role: "owner", is_default: true },
  ] } }));
  await page.route("**/v1/workspace/settings", (route) => route.fulfill({ json: {
    workspace_id: "workspace-1",
    name: "Default Workspace",
    role: "owner",
    data_retention_days: 90,
    store_content: false,
    allowed_models: [],
    fallback_models: [],
    monthly_budget_nano: null,
    default_model: null,
    routing_sort: "balanced",
    allowed_service_tiers: [],
  } }));
  await page.route("**/v1/workspace/members", (route) => route.fulfill({ json: { data: [
    { user_id: "user-1", email: "developer@example.com", role: "owner" },
  ] } }));
  await page.route("**/v1/workspace/guardrails", (route) => route.fulfill({ json: {
    allowed_models: [],
    monthly_budget_nano: null,
  } }));
  await page.route("**/v1/workspace/routing", (route) => route.fulfill({ json: {
    default_model: null, fallback_models: [], allowed_models: [], monthly_budget_nano: null,
    store_content: false, webhook_url: null, routing_sort: "balanced", allowed_service_tiers: [],
  } }));
  await page.route("**/v1/workspace/presets", (route) => route.fulfill({ json: { data: [] } }));
  await page.route("**/v1/workspace/byok", (route) => route.fulfill({ json: { data: byokProviders, encryption_configured: true, routing_enabled: false } }));
  await page.route("**/v1/workspace/byok/*", async (route) => {
    const providerName = new URL(route.request().url()).pathname.split("/").pop() || "";
    if (route.request().method() === "PUT") {
      byokProviders.push({ provider_name: providerName, updated_at: new Date().toISOString() });
      return route.fulfill({ json: { provider_name: providerName, configured: true, updated_at: new Date().toISOString() } });
    }
    if (route.request().method() === "DELETE") {
      const index = byokProviders.findIndex((provider) => provider.provider_name === providerName);
      if (index >= 0) byokProviders.splice(index, 1);
      return route.fulfill({ json: { deleted: true } });
    }
    return route.fulfill({ status: 405 });
  });
  await page.route("**/v1/workspace/files", (route) => route.fulfill({ json: { data: [], storage_available: false, max_file_size_bytes: 20 * 1024 * 1024, workspace_quota_bytes: 100 * 1024 * 1024 } }));
  await page.route("**/v1/workspace/tools", (route) => route.fulfill({ json: { data: [] } }));
  await page.route("**/v1/workspace/classifiers", (route) => route.fulfill({ json: { data: [], execution_enabled: false } }));
  await page.route("**/v1/workspace/plugins", (route) => route.fulfill({ json: { data: [] } }));
  await page.route("**/v1/workspace/alert-rules", (route) => route.fulfill({ json: { data: [] } }));
  await page.route("**/v1/workspace/alerts", (route) => route.fulfill({ json: { data: [] } }));
  await page.route("**/v1/workspace/observability**", (route) => route.fulfill({ json: {
    generated_at: new Date().toISOString(),
    window_minutes: 15,
    totals: {
      requests: 0, success_count: 0, error_count: 0, success_rate_bps: 0,
      throughput_per_minute: 0, tokens: 0, cost_nano: 0, latency_p50_ms: 0,
      latency_p95_ms: 0, latency_max_ms: 0, ttft_p50_ms: 0, ttft_p95_ms: 0,
    },
    top_errors: [], by_model: [], series: [],
  } }));

  await page.route("**/v1/dashboard/overview**", (route) => route.fulfill({
    json: {
      balance: { currency: "USD", available_nano: 5_000_000_000, held_nano: 0, deficit_nano: 0, available_usd: "5.000000", held_usd: "0.000000" },
      month_spend_nano: logs.reduce((sum, row) => sum + row.cost_nano, 0),
      requests_today: logs.length,
      usage_series: logs.map((row) => ({ day_utc: row.created_at.slice(0, 10), public_model_id: row.public_model_id, request_count: 1, total_tokens: row.prompt_tokens + row.completion_tokens, cost_nano: row.cost_nano })),
      keys,
      payments: [],
    },
  }));
  await page.route("**/v1/dashboard/keys", async (route) => {
    if (route.request().method() !== "POST") return route.fulfill({ json: { data: keys } });
    const body = route.request().postDataJSON() as { name: string };
    const row = {
      key_id: "key-1",
      name: body.name,
      key_prefix: "sk-gw-test",
      api_key: "sk-gw-test-key-123456789",
      user_id: "user-1",
      spend_limit_nano: null,
      spent_nano: 0,
      rpm_limit: 60,
      tpm_limit: 100000,
      max_concurrent: 10,
      expires_at: null,
      revoked_at: null,
      last_used_at: null,
      allowed_models: [],
      created_at: new Date().toISOString(),
    };
    keys.push(row);
    await route.fulfill({ json: row });
  });
  await page.route("**/v1/dashboard/keys/*", (route) => route.fulfill({ json: { status: "revoked" } }));
  await page.route("**/v1/dashboard/checkout", (route) => route.fulfill({ json: { credit_cents: 500, fee_cents: 50, gross_cents: 550, checkout_url: "http://127.0.0.1:3100/checkout" } }));
  await page.route("**/v1/workspace/logs.csv*", (route) => route.fulfill({ body: "request_id,created_at\n", contentType: "text/csv" }));
  await page.route("**/v1/workspace/logs*", (route) => route.fulfill({ json: { data: logs, total: logs.length, page: 1, page_size: 50 } }));
  await page.route("**/v1/workspace/activity*", (route) => route.fulfill({ json: { series: [], totals: { requests: logs.length, tokens: 0, cached_tokens: 0, cache_share_bps: 0, cost_nano: 0, blended_nano_per_1m_tokens: 0 }, comparison: { requests: 0, tokens: 0, cost_nano: 0, cache_share_bps: 0, blended_nano_per_1m_tokens: 0 }, by_model: [], by_key: [] } }));
  await page.route("**/v1/models", (route) => route.fulfill({ json: { object: "list", data: [
    { id: "openai/gpt-5.4-mini", pricing: { input_usd_per_1m: "0.75", output_usd_per_1m: "4.5" } },
  ] } }));
  await page.route("**/v1/catalog**", (route) => route.fulfill({
    json: {
      data: [
        {
          id: "openai/gpt-5.4-mini",
          display_name: "GPT-5.4 mini",
          provider: "openai",
          api_surface: "chat_completions",
          availability: "available",
          pricing: {
            price_version: "v-test",
            provider: "openai",
            context_window: 400000,
            max_output_tokens: 128000,
            long_context_threshold: null,
            input_usd_per_1m: "0.75",
            output_usd_per_1m: "4.5",
            cached_read_usd_per_1m: "0.075",
            long_input_usd_per_1m: null,
            long_cached_read_usd_per_1m: null,
            long_output_usd_per_1m: null,
            cache_write_5m_usd_per_1m: null,
            cache_write_1h_usd_per_1m: null,
            markup_bps: 0,
            supports_tools: true,
            supports_json_mode: true,
            supports_caching: true,
          },
        },
        {
          id: "vertex_ai/gemini-candidate",
          display_name: "<img src=x onerror=alert(1)>",
          provider: "vertex_ai",
          api_surface: "chat_completions",
          availability: "verification_pending",
          catalog_source_url: "https://github.com/BerriAI/litellm",
          pricing: null,
          capabilities: { supports_vision: true, mode: "chat", max_input_tokens: 100000 },
        },
      ],
      available_count: 1,
      verification_pending_count: 1,
      total_discovered_count: 1,
      limit: 2000,
      offset: 0,
    },
  }));
  await page.route("**/v1/chat/completions", async (route) => {
    logs.unshift({
      request_id: "req-1",
      created_at: new Date().toISOString(),
      public_model_id: "<img src=x onerror=alert(1)>",
      provider_name: "openai",
      status_code: 200,
      latency_ms: 120,
      ttft_ms: 80,
      prompt_tokens: 10,
      completion_tokens: 20,
      cost_nano: 50_000,
      key_prefix: "sk-gw-test",
      served_model: "openai/gpt-5.4-mini",
      error_code: null,
      is_streaming: false,
    });
    await route.fulfill({ json: { id: "req-1", object: "chat.completion", choices: [{ message: { role: "assistant", content: "Hello" } }] } });
  });
  return { keys, logs };
}

async function captureResponsive(page: Page, directory: string, name: string) {
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.screenshot({ path: path.join(directory, `${name}-1280.png`), fullPage: true });
  await page.setViewportSize({ width: 375, height: 812 });
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375);
  await page.screenshot({ path: path.join(directory, `${name}-375.png`), fullPage: true });
  await page.setViewportSize({ width: 1280, height: 900 });
}

test("signup-to-request path, keyboard, XSS, responsiveness, and screenshots", async ({ page, context }) => {
  test.setTimeout(120_000);
  let started = 0;
  const { logs: stateLogs } = await installApiMocks(page);
  const consoleErrors: string[] = [];
  const cspViolations: string[] = [];
  let workspaceListRequests = 0;
  await context.addInitScript(() => { window.localStorage.removeItem("gateway-theme"); });
  page.on("request", (request) => {
    if (request.url().endsWith("/v1/workspace/list")) workspaceListRequests += 1;
  });
  page.on("console", (message) => { if (message.type() === "error") consoleErrors.push(message.text()); });
  page.on("pageerror", (error) => consoleErrors.push(error.message));
  page.on("console", (message) => { if (message.text().includes("Content Security Policy")) cspViolations.push(message.text()); });
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);

  const screenshotDirectory = path.resolve(process.cwd(), "..", "screenshots", "tape", "amber");
  fs.mkdirSync(screenshotDirectory, { recursive: true });
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto("/");
  await expect(page.getByRole("heading", { name: /Usage,/ })).toBeVisible();
  await expect(page.locator(".tape-landing-facts")).toContainText("/v1/chat/completions");
  await page.screenshot({ path: path.join(screenshotDirectory, "home-1280.png"), fullPage: true });
  await page.setViewportSize({ width: 375, height: 812 });
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375);
  await expect(page.getByRole("link", { name: "Browse discoveries" })).toHaveAttribute("href", "/models?availability=verification_pending");
  await page.screenshot({ path: path.join(screenshotDirectory, "home-375.png"), fullPage: true });

  await page.goto("/models?availability=verification_pending");
  await expect(page.getByLabel("Availability")).toHaveValue("verification_pending");
  await expect(page.locator(".availability-tag.pending").first()).toBeVisible();

  await page.goto("/auth");
  await expect(page.getByRole("heading", { name: "Welcome back" })).toBeVisible();
  await captureResponsive(page, screenshotDirectory, "auth");
  started = Date.now();
  await page.getByRole("button", { name: "Sign Up" }).click();
  await expect(page.getByLabel("Country or region code")).toBeVisible();
  await page.getByLabel("Email").fill("developer@example.com");
  await page.getByLabel("Password", { exact: true }).fill("strong-password-123");
  const signupResponse = page.waitForResponse((response) => response.url().endsWith("/v1/auth/signup"));
  await page.getByRole("button", { name: "Create account" }).click();
  expect((await signupResponse).ok()).toBe(true);
  await expect(page.getByText("Check your email", { exact: false })).toBeVisible();
  await page.getByRole("button", { name: "Verify Email" }).click();
  await page.getByLabel("Verification token").fill("verified-token");
  await page.getByRole("button", { name: "Verify email" }).click();
  await expect(page.getByText("Email verified.", { exact: false })).toBeVisible();
  await page.getByRole("button", { name: "Sign In", exact: true }).click();
  await page.getByLabel("Email").fill("developer@example.com");
  await page.getByLabel("Password", { exact: true }).fill("strong-password-123");
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Overview" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Create key" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Add credits" })).toBeVisible();
  await captureResponsive(page, screenshotDirectory, "overview-empty");
  await page.getByRole("button", { name: "Switch to light theme" }).click();
  await captureResponsive(page, screenshotDirectory, "overview-light");
  await page.getByRole("button", { name: "Switch to dark theme" }).click();
  await page.keyboard.press("Control+k");
  const palette = page.getByRole("dialog", { name: "Search workspace" });
  await expect(palette).toBeVisible();
  await page.getByRole("searchbox", { name: "Search pages and tools" }).fill("Keys");
  await page.getByRole("button", { name: "Keys" }).last().press("Enter");
  await expect(palette).toBeHidden();

  await page.setViewportSize({ width: 1280, height: 900 });
  await page.getByRole("link", { name: "Keys", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Keys", exact: true })).toBeVisible();
  await captureResponsive(page, screenshotDirectory, "keys-empty");
  const createTrigger = page.getByRole("button", { name: "Create key" });
  await createTrigger.click();
  const keyDialog = page.getByRole("dialog", { name: "Create key" });
  await expect(keyDialog).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(keyDialog).toBeHidden();
  await expect(createTrigger).toBeFocused();
  await createTrigger.click();
  await keyDialog.getByLabel("Name").fill("<img src=x onerror=alert(1)>");
  await keyDialog.getByRole("button", { name: "Create key" }).click();
  await expect(page.getByText("Copy this key now.", { exact: false })).toBeVisible();
  await expect(page.locator("img")).toHaveCount(0);
  await expect(page.locator(".key-result .key-command")).toContainText("http://127.0.0.1:3100/v1/chat/completions");
  await page.getByRole("button", { name: "Copy request command" }).click();
  const copiedCommand = await page.evaluate(() => navigator.clipboard.readText());
  expect(copiedCommand).toContain("sk-gw-test-key-123456789");

  await page.getByRole("link", { name: "Credits", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Credits", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "$5", exact: true }).click();
  await page.getByRole("button", { name: "Review payment" }).click();
  await expect(page.getByText("Platform fee")).toBeVisible();
  await captureResponsive(page, screenshotDirectory, "credits-preview");

  const apiKey = "sk-gw-test-key-123456789";
  const completionStatus = await page.evaluate(async (key) => {
    const response = await fetch("/v1/chat/completions", {
      method: "POST",
      headers: { Authorization: `Bearer ${key}`, "Content-Type": "application/json" },
      body: JSON.stringify({ model: "openai/gpt-5.4-mini", messages: [{ role: "user", content: "Hello" }], max_tokens: 32 }),
    });
    return response.status;
  }, apiKey);
  expect(completionStatus).toBe(200);
  await page.getByRole("link", { name: "Overview", exact: true }).click();
  await expect(page.locator(".tape-model").first()).toHaveText("<img src=x onerror=alert(1)>");
  await expect(page.locator(".tape-entry img")).toHaveCount(0);
  await expect(page.locator(".tape-cost").first()).toContainText("$0.000050000");
  await captureResponsive(page, screenshotDirectory, "overview-live");
  await page.getByRole("link", { name: "Logs", exact: true }).click();
  const requestRow = page.locator("tbody tr").first();
  await expect(requestRow).toBeVisible();
  await expect(requestRow.locator("img")).toHaveCount(0);
  await captureResponsive(page, screenshotDirectory, "logs");
  const detailsTrigger = page.getByRole("button", { name: "Details for request req-1" });
  await page.keyboard.press("j");
  await expect(detailsTrigger).toBeFocused();
  await detailsTrigger.press("Enter");
  const details = page.getByRole("complementary", { name: "Request inspector" });
  await expect(details).toBeVisible();
  await expect(details).toContainText("openai");
  await expect(details).toContainText("50,000 nano-USD");
  await page.keyboard.press("j");
  await expect(details).toContainText("req-1");
  await page.keyboard.press("Escape");
  await expect(details).toBeHidden();
  await expect(detailsTrigger).toBeFocused();
  await page.keyboard.press("c");
  await expect(page.getByRole("status").filter({ hasText: "Request ID copied." })).toBeVisible();
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe("req-1");
  await page.keyboard.press("?");
  const shortcutDialog = page.getByRole("dialog", { name: "Tape shortcuts" });
  await expect(shortcutDialog).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(shortcutDialog).toBeHidden();
  await expect(detailsTrigger).toBeFocused();
  expect(stateLogs).toHaveLength(1);
  expect(Date.now() - started).toBeLessThan(120_000);

  await page.getByRole("link", { name: "Docs", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Docs" })).toBeVisible();
  await captureResponsive(page, screenshotDirectory, "docs");
  const workspaceRequestsBeforeCatalog = workspaceListRequests;
  await page.getByRole("link", { name: "Browse the full model catalog" }).click();
  await expect(page.getByRole("heading", { name: "Find the right model for your next build.", exact: true })).toBeVisible();
  await expect(page.getByRole("navigation", { name: "Main navigation" })).toBeVisible();
  await expect(page.getByRole("navigation", { name: "Workspace" })).toHaveCount(0);
  expect(workspaceListRequests).toBe(workspaceRequestsBeforeCatalog);
  await expect(page.getByText("1", { exact: true }).first()).toBeVisible();
  await expect(page.getByText("GPT-5.4 mini")).toBeVisible();
  await expect(page.getByText("<img src=x onerror=alert(1)>")).toBeVisible();
  await expect(page.locator("img")).toHaveCount(0);
  const capabilityDetails = page.locator(".model-entry").filter({ hasText: "vertex_ai/gemini-candidate" });
  await capabilityDetails.getByText("Model details").click();
  await expect(capabilityDetails).toContainText("supports vision");
  await expect(capabilityDetails).toContainText("100,000");

  await page.goto("/byok");
  await expect(page.getByRole("heading", { name: "BYOK", exact: true })).toBeVisible();
  await expect(page.locator("tbody")).toContainText("Not configured");
  await page.getByRole("searchbox", { name: "Search providers" }).fill("openai");
  const openAiRow = page.locator("tbody tr").filter({ hasText: "openai" });
  await openAiRow.getByRole("button", { name: "Configure" }).click();
  const byokDialog = page.getByRole("dialog", { name: "Configure provider" });
  await expect(byokDialog).toBeVisible();
  await byokDialog.getByLabel("Provider API key").fill("provider-secret-123456");
  await byokDialog.getByRole("button", { name: "Save key" }).click();
  await expect(page.getByText("openai key saved.", { exact: false })).toBeVisible();
  await expect(page.locator("body")).not.toContainText("provider-secret-123456");
  await expect(page.locator("tbody")).toContainText("Configured");

  const pages = [
    ["overview", "/dashboard"],
    ["logs", "/logs"],
    ["keys", "/keys"],
    ["credits", "/credits"],
    ["docs", "/docs"],
    ["models", "/models"],
    ["guardrails", "/guardrails"],
    ["routing", "/routing"],
    ["presets", "/presets"],
    ["settings", "/settings"],
    ["byok", "/byok"],
    ["files", "/files"],
    ["tools", "/tools"],
    ["observability", "/observability"],
    ["classifiers", "/classifiers"],
  ] as const;
  for (const [name, url] of pages) {
    await page.setViewportSize({ width: 1280, height: 900 });
    await page.goto(url);
    await page.waitForLoadState("networkidle");
    await page.screenshot({ path: path.join(screenshotDirectory, `${name}-1280.png`), fullPage: true });
    await page.setViewportSize({ width: 375, height: 812 });
    await page.goto(url);
    await page.waitForLoadState("networkidle");
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375);
    await page.screenshot({ path: path.join(screenshotDirectory, `${name}-375.png`), fullPage: true });
  }
  expect(cspViolations).toEqual([]);
  expect(consoleErrors).toEqual([]);
});
