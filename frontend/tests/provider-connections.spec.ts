import { expect, test, type Page } from "@playwright/test";
import { env } from "node:process";

// The Django wrapper supplies an isolated DB and encrypted temporary vault.
// Its probe/catalog functions return explicit synthetic fixtures; no vendor is called.
const base = env.CONSOLE_E2E_BASE_URL;
if (
  !base ||
  !["localhost", "127.0.0.1", "[::1]"].includes(new URL(base).hostname)
)
  throw new Error(
    "Run provider connection checks through the isolated Django wrapper.",
  );

const fixtureKey = "browser-provider-fixture-only";

async function connect(page: Page, provider: string, name: string) {
  await page
    .getByRole("button", { name: "Connect provider", exact: true })
    .first()
    .click();
  const dialog = page.getByRole("dialog", { name: "Connect a model provider" });
  await dialog.getByLabel("Provider", { exact: true }).selectOption(provider);
  await dialog.getByLabel("Connection name", { exact: true }).fill(name);
  await dialog.getByLabel("API key", { exact: true }).fill(fixtureKey);
  const saved = page.waitForResponse(
    (response) =>
      response.url().endsWith("/console/api/provider-connections/") &&
      response.request().method() === "POST",
  );
  await dialog
    .getByRole("button", { name: "Save connection", exact: true })
    .click();
  const response = await saved;
  expect(response.status()).toBe(201);
  const data = await response.json();
  expect(JSON.stringify(data)).not.toContain(fixtureKey);
  expect(data.enabled).toBe(false);
  await expect(dialog).not.toBeVisible();
  await expect(page.getByRole("heading", { name, exact: true })).toBeVisible();
  await page
    .getByLabel("Model ID to verify", { exact: true })
    .fill("browser/model-fixture");
  await page.getByLabel("Verify tool calling", { exact: true }).check();
  await page.getByLabel("Verify structured JSON", { exact: true }).check();
  const tested = page.waitForResponse((response) =>
    response.url().endsWith(`/${data.id}/test/`),
  );
  await page
    .getByRole("button", { name: "Verify key & model", exact: true })
    .click();
  expect((await tested).status()).toBe(200);
  await expect(
    page.getByText("Tool calling", { exact: false }).first(),
  ).toBeVisible();
  return data;
}

test("owner connects, verifies, routes and revokes models through the real backend", async ({
  page,
  context,
}, testInfo) => {
  await page.goto(`${base}/console/`);
  await page
    .getByLabel("Username", { exact: true })
    .fill(env.CONSOLE_E2E_USERNAME!);
  await page
    .getByLabel("Password", { exact: true })
    .fill(env.CONSOLE_E2E_PASSWORD!);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: /dashboard/i }).first(),
  ).toBeVisible();
  await page.goto(`${base}/console/connections`);
  await expect(
    page
      .getByRole("heading", { name: "Model connections", exact: true })
      .first(),
  ).toBeVisible();

  const backup = await connect(page, "groq", "Browser backup connection");
  const primary = await connect(page, "openai", "Browser primary connection");
  const catalog = page.waitForResponse((response) =>
    response.url().endsWith(`/${primary.id}/sync-models/`),
  );
  await page
    .getByRole("button", { name: "Refresh models", exact: true })
    .click();
  expect((await catalog).status()).toBe(200);
  await expect(
    page.getByRole("cell", { name: /Synthetic browser model/ }),
  ).toBeVisible();
  await expect(
    page.getByRole("cell", { name: "32,768", exact: true }),
  ).toBeVisible();

  await page
    .getByLabel("Fallback 1 connection", { exact: true })
    .selectOption(backup.runtime_id);
  await page
    .getByLabel("Fallback 1 model", { exact: true })
    .selectOption("browser/model-fixture");
  await page.getByLabel(/I authorize sending workflow input/).check();
  const routeSaved = page.waitForResponse(
    (response) =>
      response.url().endsWith(`/${primary.id}/`) &&
      response.request().method() === "PATCH",
  );
  await page
    .getByRole("button", { name: "Save fallback route", exact: true })
    .click();
  expect((await routeSaved).status()).toBe(200);
  const actual = await context.request.get(
    `${base}/console/api/provider-connections/${primary.id}/`,
  );
  expect((await actual.json()).fallback_targets).toEqual([
    { runtime_id: backup.runtime_id, model_name: "browser/model-fixture" },
  ]);
  await page.reload();
  await expect(
    page.getByLabel("Fallback 1 connection", { exact: true }),
  ).toHaveValue(backup.runtime_id);
  expect(
    await page.evaluate(() =>
      JSON.stringify({ ...localStorage, ...sessionStorage }),
    ),
  ).not.toContain(fixtureKey);
  await expect(page.locator("body")).not.toContainText(fixtureKey);
  await page.screenshot({
    path: testInfo.outputPath("provider-connections-desktop.png"),
    fullPage: true,
  });

  await page.getByRole("button", { name: "Revoke", exact: true }).click();
  const revoked = page.waitForResponse((response) =>
    response.url().endsWith(`/${primary.id}/revoke/`),
  );
  await page
    .getByRole("dialog")
    .getByRole("button", { name: "Revoke connection", exact: true })
    .click();
  expect((await revoked).status()).toBe(200);
  const after = await context.request.get(
    `${base}/console/api/provider-connections/${primary.id}/`,
  );
  const final = await after.json();
  expect(final.enabled).toBe(false);
  expect(final.status).toBe("revoked");
  expect(JSON.stringify(final)).not.toContain(fixtureKey);
});
