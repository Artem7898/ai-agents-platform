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
  if (config.revocation) {
    await verifyRevocation(context);
  } else {
    await verifyReview(context);
  }
} finally {
  await browser.close();
}

async function verifyRevocation(context) {
  const page = await context.newPage();
  page.setDefaultTimeout(5000);
  const url = (id) => `${config.base_url}/console/side-effects/?operation_id=${id}`;
  const notice = page.locator("#revocation-notice");
  const history = page.locator("#revocations");
  const revokeForm = page.locator(".revoke-form");
  let submissions = 0;
  page.on("request", (request) => {
    if (request.method() === "POST") submissions++;
  });
  const language = async (code) => {
    await page.locator("#locale").selectOption(code);
    await page.locator(".locale-form button").click();
    await page.locator(`html[lang="${code}"]`).waitFor();
  };
  const checkReload = async (id, approval) => {
    assert.equal(page.url(), url(id));
    const before = submissions;
    await page.reload();
    assert.equal(submissions, before);
    assert.equal(await history.locator(".row").count(), 1);
    assert.ok((await history.innerText()).includes(approval));
    assert.equal(await revokeForm.count(), 0);
    assert.ok(!(await page.locator("body").innerText()).includes(config.full_recipient));
  };
  const revoke = async (id, approval, button) => {
    assert.equal(await revokeForm.locator('[name="approval_id"]').inputValue(), approval);
    assert.ok(!(await page.locator("#decision").count()));
    await page.locator("#reason_code").selectOption("changed_mind");
    await page.getByRole("button", { name: button, exact: true }).click();
    await notice.waitFor();
    await checkReload(id, approval);
  };
  assert.equal((await page.goto(url(config.operation_id))).status(), 200);
  if (config.revocation === "accepted") {
    await checkReload(config.operation_id, config.late_approval);
    assert.match(await notice.innerText(), /confirmed acceptance.*Delivery is unconfirmed/);
    assert.ok((await page.locator("section").innerText()).includes("local-receipt-42"));
    assert.equal(await page.locator("#decision").count(), 0);
    await language("es");
    assert.match(await notice.innerText(), /confirmó la aceptación.*entrega no está confirmada/);
    await language("ru");
    assert.match(await notice.innerText(), /подтвердил приём запроса.*Доставка не подтверждена/);
    assert.doesNotMatch(await notice.innerText(), /неизвестен|сверк/);
    assert.match(await history.innerText(), /Отозвано после локального разрешения/);
    return;
  }

  assert.match(await page.locator("section").innerText(), /Attempt claimed/);
  await revoke(config.operation_id, config.early_approval, "Revoke approval");
  assert.match(await notice.innerText(), /Dispatch under this approval was prevented/);
  assert.ok(await page.locator('option[value="retry"]').isDisabled());
  await page.locator("#decision").selectOption("approve");
  await page.locator("#reason").fill("Approve a new synthetic attempt.");
  await page.getByRole("button", { name: "Record decision" }).click();
  await page.getByRole("status").waitFor();
  assert.ok((await history.innerText()).includes(config.early_approval));
  assert.notEqual(await revokeForm.locator('[name="approval_id"]').inputValue(), config.early_approval);

  await page.goto(url(config.late_operation));
  await page.setViewportSize({ width: 390, height: 844 });
  await language("es");
  await revoke(config.late_operation, config.late_approval, "Revocar aprobación");
  assert.match(await notice.innerText(), /pudo llegar al proveedor.*resultado se desconoce/);
  await language("ru");
  assert.match(await notice.innerText(), /Запрос мог уйти провайдеру.*пока неизвестен/);
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  assert.equal(await page.locator('option[value="retry"]:enabled').count(), 0);
}

async function verifyReview(context) {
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
}
