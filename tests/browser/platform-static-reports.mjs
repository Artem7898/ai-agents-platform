import assert from "node:assert/strict";
import { chromium } from "../../frontend/node_modules/playwright/index.mjs";

const [mode, url, sha] = process.argv.slice(2);
const browser = await chromium.launch({
  executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH,
  args: ["--no-sandbox", "--disable-dev-shm-usage"],
});
try {
  const page = await browser.newPage();
  const response = await page.goto(url + "#scenario=missing&lang=en");
  assert.equal(response.status(), 200);
  assert.equal(await response.headerValue("server-timing"), null);
  assert.equal(await page.locator('meta[name="agentops-source-sha"]').getAttribute("content"), sha);
  await page.locator('[data-page="report"]').first().click();
  const lines = (await page.locator("#report-text").inputValue()).split("\n");
  if (mode === "static-sha") {
    assert.equal(lines[2], "Git SHA " + sha);
  } else {
    assert.equal(lines[0], "AgentOps · Simulated · Lost response (missing)");
  }
} finally {
  await browser.close();
}
