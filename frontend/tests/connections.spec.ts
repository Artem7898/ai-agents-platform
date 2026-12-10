import { expect, test, type Page } from "@playwright/test";
import { env } from "node:process";

const base = env.CONSOLE_E2E_BASE_URL;
if (
  !base ||
  !["localhost", "127.0.0.1", "[::1]"].includes(new URL(base).hostname)
)
  throw new Error("Run provider UI checks against an isolated local server.");

const connection = {
  id: "11111111-1111-4111-8111-111111111111",
  runtime_id: "21111111-1111-4111-8111-111111111111",
  name: "Team OpenRouter",
  provider_id: "openrouter",
  auth_mode: "byok",
  status: "connected",
  enabled: true,
  base_url: "https://openrouter.ai/api/v1",
  allowed_models: ["example/model"],
  capabilities: { tools: true, structured_outputs: true },
  models: [
    {
      id: "example/model",
      name: "Example model",
      context_length: 128000,
      input_price_per_million: "0.25",
      output_price_per_million: "1",
      currency: "USD",
      tools: true,
      vision: null,
      structured_outputs: true,
      metadata_source: "Fixture catalog",
      updated_at: "2026-12-10T10:00:00Z",
    },
  ],
  catalog_updated_at: "2026-12-10T10:00:00Z",
  last_checked_at: "2026-12-10T10:00:00Z",
  last_error_code: "",
  last_error_message: "",
  credential_hint: "sha256:fixture-fingerprint",
  fallback_targets: [],
  created_at: "2026-12-10T10:00:00Z",
  updated_at: "2026-12-10T10:00:00Z",
};
const backup = {
  ...connection,
  id: "31111111-1111-4111-8111-111111111111",
  runtime_id: "41111111-1111-4111-8111-111111111111",
  name: "Backup model",
  provider_id: "openai",
};

async function fixtureApi(page: Page) {
  const writes: {
    path: string;
    data: Record<string, unknown>;
    csrf: string | undefined;
  }[] = [];
  await page.route("**/console/api/**", async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    const data =
      request.method() === "GET"
        ? {}
        : (request.postDataJSON() as Record<string, unknown>);
    if (request.method() !== "GET")
      writes.push({ path, data, csrf: request.headers()["x-csrftoken"] });
    let result: unknown;
    let status = 200;
    if (path.endsWith("/session/"))
      result = {
        authenticated: true,
        csrf_token: "fixture-csrf",
        user: {
          id: 1,
          username: "fixture-operator",
          first_name: "Demo",
          last_name: "Operator",
          is_staff: false,
        },
        environment: "development",
        timezone: "UTC",
        billing: { enabled: false, mode: "test" },
        capabilities: {
          knowledge_search_configured: false,
          side_effects_enabled: false,
        },
      };
    else if (path.endsWith("/dashboard/"))
      result = {
        metrics: { system_health: { status: "ready" } },
        alerts: [],
        recent_runs: [],
      };
    else if (path.endsWith("/providers/"))
      result = {
        enabled: true,
        secret_store_configured: true,
        account_auth_enabled: { openrouter: false },
        providers: ["openrouter", "openai"].map((id) => ({
          id,
          name: id === "openrouter" ? "OpenRouter" : "OpenAI",
          default_base_url:
            id === "openrouter"
              ? "https://openrouter.ai/api/v1"
              : "https://api.openai.com/v1",
          profile: "openai_compatible",
          auth_methods: id === "openrouter" ? ["byok", "account"] : ["byok"],
          requires_custom_endpoint: false,
          secret_headers: [],
          endpoint_allowed: true,
          docs_url: "https://openrouter.ai/docs",
          token_limit_parameter: "max_tokens",
        })),
      };
    else if (
      path.endsWith("/provider-connections/") &&
      request.method() === "GET"
    )
      result = {
        count: 2,
        next: null,
        previous: null,
        results: [connection, backup],
      };
    else if (
      path.endsWith("/provider-connections/") &&
      request.method() === "POST"
    ) {
      status = 400;
      result = {
        code: "invalid_key",
        message: "Do not display fixture-entered-key",
      };
    } else if (request.method() === "PATCH")
      result = { ...connection, ...data, updated_at: "2026-12-10T11:00:00Z" };
    else {
      status = 404;
      result = { detail: "No fixture for this endpoint" };
    }
    await route.fulfill({
      status,
      contentType: "application/json",
      body: JSON.stringify(result),
    });
  });
  return writes;
}

test("mocked provider UI is responsive and clears a rejected one-time key", async ({
  page,
}, testInfo) => {
  const writes = await fixtureApi(page);
  await page.goto(`${base}/console/connections/`);
  await expect(
    page.getByRole("heading", { name: "Team OpenRouter", exact: true }),
  ).toBeVisible();
  await expect(page.getByText("USD 0.25", { exact: true })).toBeVisible();
  await expect(page.getByText("Unknown", { exact: true })).toBeVisible();
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth,
    ),
  ).toBe(true);
  await page.screenshot({
    path: testInfo.outputPath("connections-fixture-desktop.png"),
    fullPage: true,
    animations: "disabled",
  });
  await page.setViewportSize({ width: 390, height: 844 });
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth,
    ),
  ).toBe(true);
  await page.screenshot({
    path: testInfo.outputPath("connections-fixture-mobile.png"),
    fullPage: true,
    animations: "disabled",
  });
  await page
    .getByRole("button", { name: "Connect provider", exact: true })
    .click();
  const dialog = page.getByRole("dialog", { name: "Connect a model provider" });
  await dialog
    .getByLabel("API key", { exact: true })
    .fill("fixture-entered-key");
  await dialog
    .getByRole("button", { name: "Save connection", exact: true })
    .click();
  await expect(dialog.getByLabel("API key", { exact: true })).toHaveValue("");
  await expect(dialog.getByRole("alert")).toContainText(
    "provider did not accept this key",
  );
  await expect(dialog).not.toContainText("fixture-entered-key");
  expect(writes).toHaveLength(1);
  expect(writes[0].csrf).toBe("fixture-csrf");
  expect(writes[0].path).toBe("/console/api/provider-connections/");
  expect(
    await page.evaluate(() =>
      Object.values(localStorage).some((value) =>
        value.includes("fixture-entered-key"),
      ),
    ),
  ).toBe(false);
});

test("mocked fallback UI requires consent and saves the chosen verified runtime", async ({
  page,
}) => {
  const writes = await fixtureApi(page);
  await page.goto(`${base}/console/connections/`);
  await page
    .getByLabel("Fallback 1 connection", { exact: true })
    .selectOption(backup.runtime_id);
  await expect(
    page.getByRole("button", { name: "Save fallback route", exact: true }),
  ).toBeDisabled();
  await page.getByLabel(/I authorize sending workflow input/).check();
  await page
    .getByRole("button", { name: "Save fallback route", exact: true })
    .click();
  await expect(page.getByText("Route saved", { exact: true })).toBeVisible();
  expect(writes[0].data).toEqual({
    fallback_targets: [
      { runtime_id: backup.runtime_id, model_name: "example/model" },
    ],
    fallback_consent: true,
  });
});
