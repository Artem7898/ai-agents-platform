// Native browser form/CSRF and stale-tab checks against Django's live server.
// Auth material arrives through private stdin and is never written to reports.
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

const { chromium } = await import(
  process.env.SIDE_EFFECTS_PLAYWRIGHT_IMPORT ||
    new URL("../../frontend/node_modules/playwright/index.mjs", import.meta.url)
);
const config = JSON.parse(fs.readFileSync(0, "utf8"));
const browser = await chromium.launch({
  headless: true,
  ...(process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH
    ? { executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH }
    : {}),
  args: ["--no-sandbox", "--disable-dev-shm-usage"],
});
try {
  const context = await browser.newContext({
    viewport: { width: 1440, height: 1080 },
  });
  await context.addCookies([
    {
      name: config.session_name,
      value: config.session_value,
      url: config.base_url,
      httpOnly: true,
      sameSite: "Lax",
    },
  ]);
  const first = await context.newPage();
  const stale = await context.newPage();
  const url = `${config.base_url}/console/side-effects/?operation_id=${config.operation_id}`;
  for (const page of [first, stale]) {
    const response = await page.goto(url);
    assert.equal(response.status(), 200);
    await page
      .getByRole("heading", { name: "Внешние операции", exact: true })
      .waitFor();
    assert.match(await page.locator("body").innerText(), /Тестовый провайдер/);
    assert.ok(
      !(await page.locator("body").innerText()).includes(config.full_recipient),
    );
    assert.ok(
      await page.locator('input[name="csrfmiddlewaretoken"]').inputValue(),
    );
  }
  fs.mkdirSync(config.output, { recursive: true });
  await first.screenshot({
    path: path.join(config.output, "side-effects-desktop.png"),
    fullPage: true,
  });
  await first
    .getByLabel("Обоснование без персональных данных и секретов")
    .fill("Check fresh provider evidence.");
  await first.getByRole("button", { name: "Записать решение" }).click();
  await first.getByRole("status").waitFor();
  assert.match(
    await first.getByRole("status").innerText(),
    /Нажатие кнопки само по себе не отправляет/,
  );

  await stale
    .getByLabel("Обоснование без персональных данных и секретов")
    .fill("Stale tab must not authorize another attempt.");
  const conflicting = stale.waitForResponse(
    (r) =>
      r.request().method() === "POST" &&
      r.url().endsWith("/console/side-effects/"),
  );
  await stale.getByRole("button", { name: "Записать решение" }).click();
  assert.equal((await conflicting).status(), 409);
  assert.match(
    await stale.getByRole("alert").innerText(),
    /Состояние изменилось/,
  );

  await first.setViewportSize({ width: 390, height: 844 });
  await first.goto(url);
  assert.ok(
    await first.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth + 1,
    ),
  );
  await first.screenshot({
    path: path.join(config.output, "side-effects-mobile.png"),
    fullPage: true,
  });
  console.log(
    JSON.stringify({
      native_browser_form: true,
      csrf_success: true,
      stale_tab_http_status: 409,
      full_recipient_hidden: true,
      mobile_overflow: false,
    }),
  );
} finally {
  await browser.close();
}
