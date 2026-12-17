// The new exercise must work through native forms, even without JavaScript.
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
  const origins = new Set();
  page.on("request", (request) => origins.add(new URL(request.url()).origin));
  const action = (value) =>
    page.locator(`button[name="action"][value="${value}"]`);
  const stage = (value) =>
    page.locator(`main[data-stage="${value}"]`).waitFor();
  const signatures = () => page.locator('[id^="signature-"]').allTextContents();
  const fitsViewport = async () => {
    assert.ok(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
    );
  };
  const checkDebit = async () => {
    assert.equal(await page.locator("#debit-count").innerText(), "4");
    assert.equal(await page.locator("#payer-balance").innerText(), "989980000");
    assert.equal(await page.locator("#fee-total").innerText(), "20000");
  };

  await page.goto(origin + "/sandbox/");
  await page.locator('a[href^="/sandbox/solana/"]').click();
  await stage("new");
  assert.equal(await page.locator("html").getAttribute("lang"), "en");
  await action("start").click();
  await stage("ready");
  assert.equal(
    await page.locator('[data-transfer-status="prepared"]').count(),
    4,
  );
  assert.equal(await page.locator("#debit-count").innerText(), "0");
  await action("interrupt").click();
  await stage("interrupted");
  await checkDebit();
  assert.equal(
    await page.locator('[data-transfer-status="outcome_unknown"]').count(),
    1,
  );
  const receipts = await signatures();
  assert.equal(new Set(receipts).size, 4);
  for (const receipt of receipts)
    assert.match(receipt.trim(), /^[1-9A-HJ-NP-Za-km-z]{64,88}$/);
  await fitsViewport();
  await page.screenshot({
    path: path.join(output, "solana-interrupted.png"),
    fullPage: true,
  });

  const english = await action("recover").innerText();
  await page.locator('a[href="?lang=es"]').click();
  await page.locator('html[lang="es"]').waitFor();
  await page.reload();
  assert.equal(await page.locator("html").getAttribute("lang"), "es");
  assert.notEqual(await action("recover").innerText(), english);
  assert.deepEqual(await signatures(), receipts);
  await action("recover").click();
  await stage("recovered");
  await checkDebit();
  assert.equal(
    await page.locator('[data-transfer-status="accepted"]').count(),
    4,
  );
  assert.deepEqual(await signatures(), receipts);

  await page.setViewportSize({ width: 375, height: 850 });
  await page.locator('a[href="?lang=ru"]').click();
  await page.locator('html[lang="ru"]').waitFor();
  assert.match(await action("replay").innerText(), /[а-я]/i);
  await action("replay").click();
  await stage("replayed");
  assert.equal(await page.locator("html").getAttribute("lang"), "ru");
  assert.deepEqual(await signatures(), receipts);
  await checkDebit();
  await page
    .locator("details")
    .filter({ has: page.locator("#signature-4") })
    .locator("summary")
    .click();
  await page.locator("#signature-4").waitFor();
  await fitsViewport();
  await page.screenshot({
    path: path.join(output, "solana-replayed-ru.png"),
    fullPage: true,
  });
  await action("reset").click();
  await stage("new");
  assert.equal((await signatures()).length, 0);
  assert.deepEqual([...origins], [new URL(origin).origin]);
} finally {
  await browser.close();
}
