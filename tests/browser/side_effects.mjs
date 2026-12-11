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
  const initial = await first.goto(url);
  assert.equal(initial.headers()["content-language"], "en");
  await first.getByLabel("Language", { exact: true }).selectOption("es");
  await first.getByRole("button", { name: "Apply language" }).click();
  await first.getByRole("heading", { name: "Operaciones externas", exact: true }).waitFor();
  assert.equal(first.url(), url);
  assert.equal(await first.locator("html").getAttribute("lang"), "es");
  await first.reload();
  await first.getByRole("heading", { name: "Operaciones externas", exact: true }).waitFor();
  await first.getByLabel("Idioma", { exact: true }).selectOption("ru");
  await first.getByRole("button", { name: "Aplicar idioma" }).click();
  await first.getByRole("heading", { name: "Внешние операции", exact: true }).waitFor();
  assert.equal(await first.locator("html").getAttribute("lang"), "ru");
  for (const page of [first, stale]) {
    const response = await page.goto(`${url}&queued=1`);
    assert.equal(response.status(), 200);
    await page
      .getByRole("heading", { name: "Внешние операции", exact: true })
      .waitFor();
    assert.match(await page.locator("body").innerText(), /Тестовый провайдер/);
    assert.ok(
      !(await page.locator("body").innerText()).includes(config.full_recipient),
    );
    assert.ok(
      await page.locator('form:has(#decision) input[name="csrfmiddlewaretoken"]').inputValue(),
    );
    assert.equal(await page.getByRole("status").count(), 0);
    assert.equal(
      await page.locator('option[value="retry"]').isDisabled(),
      true,
    );
    assert.ok(await page.locator(".snapshot time").getAttribute("datetime"));
    assert.match(
      await page.locator("body").innerText(),
      /Последнее авторитетное подтверждение/,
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
  assert.match(first.url(), /decision_id=/);
  assert.ok(!first.url().includes("queued=1"));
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
  assert.equal(
    await stale
      .getByLabel("Обоснование без персональных данных и секретов")
      .inputValue(),
    "Stale tab must not authorize another attempt.",
  );
  assert.equal(
    await stale.getByLabel("Действие", { exact: true }).inputValue(),
    "",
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
  await first.getByLabel("Действие", { exact: true }).selectOption("hold");
  await first
    .getByLabel("Обоснование без персональных данных и секретов")
    .fill("Hold this synthetic operation while reviewing its evidence.");
  await first.getByRole("button", { name: "Записать решение" }).click();
  await first.getByRole("status").waitFor();
  assert.match(
    await first.getByRole("status").innerText(),
    /Удержание сохранено/,
  );
  assert.ok(
    !(await first.getByRole("status").innerText()).includes(
      "ожидает проверки worker",
    ),
  );
  console.log(
    JSON.stringify({
      native_browser_form: true,
      csrf_success: true,
      stale_tab_http_status: 409,
      full_recipient_hidden: true,
      mobile_overflow: false,
      forged_flash_ignored: true,
      reason_preserved_on_stale: true,
      hold_feedback_verified: true,
      preferred_language_persisted: true,
    }),
  );
} finally {
  await browser.close();
}
