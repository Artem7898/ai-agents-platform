// The complete exercise must work with ordinary browser forms and no scripts.
import assert from "node:assert/strict";
import path from "node:path";
import { chromium } from "../../frontend/node_modules/playwright/index.mjs";

const [, , origin, output] = process.argv;
const browser = await chromium.launch({
  executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH,
  args: ["--no-sandbox", "--disable-dev-shm-usage"],
});
try {
  const context = await browser.newContext({ javaScriptEnabled: false });
  const page = await context.newPage();
  page.setDefaultTimeout(10000);
  const button = (name) => page.getByRole("button", { name, exact: true });
  const requests = new Set();
  page.on("request", (request) => requests.add(new URL(request.url()).origin));
  const initial = await page.goto(origin + "/sandbox/");
  assert.equal(initial.status(), 200);
  await button("Create test account").click();
  await button("Run synthetic workflow").click();
  const operation = await page.locator("#operation-id").innerText();
  assert.match(operation, /[a-f0-9-]{36}/);
  await button("Simulate lost response").click();
  const history = page.locator("#operation-journal");
  assert.match(await history.innerText(), /outcome_unknown/);
  await page.reload();
  assert.equal(await page.locator("#operation-id").innerText(), operation);
  await button("Check retry safety").click();
  await page.getByText("Retry blocked", { exact: true }).first().waitFor();
  assert.equal(await button("Check retry safety").isDisabled(), true);
  assert.match(await history.innerText(), /retry_denied/);
  assert.equal(await page.locator("#dispatch-attempts").innerText(), "1");
  assert.equal(await page.locator("#reconciliation-checks").innerText(), "1");
  await page.screenshot({ path: path.join(output, "sandbox.png"), fullPage: true });
  await page.setViewportSize({ width: 375, height: 850 });
  await page.locator('a[href="?lang=ru"]').click();
  await page.reload();
  assert.match(await page.locator("body").innerText(), /Повтор заблокирован/);
  assert.equal(await page.locator("#operation-id").innerText(), operation);
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  await page.screenshot({ path: path.join(output, "sandbox-ru.png"), fullPage: true });
  // Keep the full translated link readable even with wide system fonts.
  await page.setViewportSize({ width: 320, height: 850 });
  for (const language of ["ru", "es", "en"]) {
    if (language !== "ru") {
      await page.locator(`a[href="?lang=${language}"]`).click();
    }
    const link = page.locator(`a[href="/sandbox/platform/#lang=${language}"]`);
    assert.ok(await link.isVisible());
    assert.ok(await link.evaluate((element) => element.scrollWidth <= element.clientWidth));
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  }
  await button("Reset session").click();
  await button("Create test account").waitFor();
  assert.equal(await page.locator("#operation-id").count(), 0);
  assert.deepEqual([...requests], [new URL(origin).origin]);
} finally {
  await browser.close();
}
