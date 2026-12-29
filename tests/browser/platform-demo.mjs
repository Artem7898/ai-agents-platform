// Exercise the synthetic platform tour without contacting providers or writing to the API.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import { chromium } from "../../frontend/node_modules/playwright/index.mjs";

import { exportData, navigate } from "./platform-report-helpers.mjs";

const release = process.env.APP_RELEASE_SHA || "";
const expectedBuild = /^(?:[a-f0-9]{40}|[a-f0-9]{64})$/i.test(release)
  ? { git_sha: release.toLowerCase(), source: "server_timing" }
  : { git_sha: null, source: "unavailable" };

const [, , origin, output] = process.argv;
const url = origin + "/sandbox/platform/";
const file = new URL(
  "../../src/console/templates/sandbox/platform.html",
  import.meta.url,
);
const browser = await chromium.launch({
  executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH,
  args: ["--no-sandbox", "--disable-dev-shm-usage"],
});

async function exercisePage(options = {}) {
  const context = await browser.newContext(options);
  const page = await context.newPage();
  page.setDefaultTimeout(8000);
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("websocket", (socket) => errors.push(socket.url()));
  await context.route("**/*", async (route) => {
    const request = route.request();
    if (
      request.method() === "GET" &&
      request.isNavigationRequest() &&
      [url, file.href].includes(request.url().split(/[?#]/)[0])
    ) {
      await route.continue();
    } else {
      errors.push(request.url());
      await route.abort();
    }
  });
  return { page, errors };
}

async function dashboard(page) {
  await page.locator("#receipt-count").waitFor();
  return Number(await page.locator("#receipt-count").innerText());
}

async function review(page, ticket) {
  await page.locator("#new-run").click();
  const selection = page.locator("#case-id");
  if (ticket === "ES-001") assert.equal(await selection.inputValue(), ticket);
  else await selection.selectOption(ticket);
  await page.locator("#start-run").click();
  await page.locator(`[data-ticket-id="${ticket}"]`).first().waitFor();
  await page.locator("#confirm-decision").waitFor();
  assert.equal(await page.locator("#receipt-id").count(), 0);
}

async function fitsViewport(page) {
  assert.ok(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  );
}

async function downloadReport(page) {
  return JSON.parse(await exportData(page));
}

async function checkExport(page, firstReceipt, note) {
  const report = await downloadReport(page);
  assert.equal(report.synthetic, true);
  assert.deepEqual(report.build, expectedBuild);
  assert.ok(!Object.hasOwn(report, "recovery"));
  assert.deepEqual(
    report.results.map((r) => [
      r.ticket_id,
      r.recommendation,
      r.action,
      r.category,
    ]),
    [
      ["ES-001", "access", "confirm", "billing"],
      ["ES-B02", "billing", "confirm", "billing"],
      ["ES-B08", "billing", "confirm", "support"],
      ["ES-B19", "handoff", "handoff", null],
      ["ES-B11", "reject", "reject", null],
    ],
  );
  const [first, ...later] = report.results;
  assert.equal(first.receipt_id, firstReceipt);
  assert.equal(first.repeated_confirmations, 1);
  assert.equal(first.note, note);
  assert.equal(first.model, "Qwen 2.5 7B");
  assert.equal(first.output_limit, 512);
  assert.ok(
    later.every(
      (row) => row.model === "Qwen 2.5 3B" && row.output_limit === 256,
    ),
  );
  const receipts = report.results
    .filter((row) => row.action === "confirm")
    .map((row) => row.receipt_id);
  assert.ok(receipts.every(Boolean));
  assert.equal(new Set(receipts).size, 3);
  assert.ok(report.results.slice(-2).every((row) => row.receipt_id === null));
  return report.results;
}

async function checkBlockedExport(page, results) {
  await page.reload();
  assert.equal(await page.locator("#dispatch-count").innerText(), "1");
  assert.equal(await page.locator("#check-retry, #lose-response").count(), 0);
  const report = await downloadReport(page);
  assert.equal(report.synthetic, true);
  assert.deepEqual(report.build, expectedBuild);
  assert.deepEqual(report.results, results);
  assert.equal(report.recovery.scenario, "missing");
  assert.equal(report.recovery.scenario_label, "Потеря ответа");
  assert.equal(report.recovery.scenario_locale, "ru");
  assert.equal(report.recovery.source, "browser_simulation");
  assert.equal(report.recovery.trust_level, "SIMULATED");
  assert.equal(report.recovery.http_status, null);
  assert.equal(report.recovery.policy, "strict");
  assert.equal(report.recovery.retry_blocked, true);
  assert.equal(report.recovery.dispatch_attempts, 1);
  assert.deepEqual(report.recovery.events, [
    "intent_recorded",
    "dispatching",
    "outcome_unknown",
    "retry_denied",
  ]);
  assert.deepEqual(
    await page.locator("#recovery-history code").allTextContents(),
    report.recovery.events,
  );
  assert.deepEqual(
    report.recovery.timeline.map((event) => event.code),
    report.recovery.events,
  );
  // Downloading again, including via Runs, must never advance the exercise.
  assert.deepEqual(await downloadReport(page), report);
  await navigate(page, "runs");
  assert.deepEqual(await downloadReport(page), report);
}

try {
  const { page, errors } = await exercisePage();
  const response = await page.goto(url);
  assert.equal(response.status(), 200);
  assert.equal(await dashboard(page), 0);
  assert.equal(await page.locator("html").getAttribute("lang"), "en");
  await page.screenshot({
    path: path.join(output, "platform-dashboard.png"),
    fullPage: true,
  });
  await navigate(page, "workspace");
  for (const id of ["register", "create", "verify", "activate"]) {
    await page.locator(`#${id}`).click();
  }
  assert.equal(await dashboard(page), 0);
  await review(page, "ES-001");
  const category = page.locator("#category");
  assert.equal(await category.inputValue(), "access");
  await category.selectOption("billing");
  const note = "<demo note> & synthetic details";
  await page.locator("#reason").fill(note);
  await page.locator("#confirm-decision").click();
  assert.equal(await page.locator(".note").innerText(), note);
  assert.equal(await page.locator("demo").count(), 0);
  const receipt = page.locator("#receipt-id");
  const id = (await receipt.innerText()).trim();
  assert.match(id, /^RCPT-[A-Z0-9]+-ES-001$/);
  const decisions = page.locator("[data-ticket-id] dl dd");
  assert.deepEqual(await decisions.allInnerTexts(), ["Access", "Billing"]);
  await page.screenshot({
    path: path.join(output, "platform-approval.png"),
    fullPage: true,
  });
  await page.locator("#repeat-decision").click();
  assert.equal((await receipt.innerText()).trim(), id);
  await page.locator("#language").selectOption("es");
  await page.reload();
  assert.equal(await page.locator("html").getAttribute("lang"), "es");
  assert.equal((await receipt.innerText()).trim(), id);
  assert.deepEqual(await decisions.allInnerTexts(), ["Acceso", "Facturación"]);
  await navigate(page, "dashboard");
  assert.equal(await dashboard(page), 1);
  await navigate(page, "agents");
  await page.locator("#model").selectOption("Qwen 2.5 3B");
  await page.locator("#limit").selectOption("256");
  await page.locator("#probe").click();
  await page.locator(".notice.ok").waitFor();
  await page.locator("#save-agent").click();
  await page.reload();
  assert.equal(await page.locator("#model").inputValue(), "Qwen 2.5 3B");
  assert.equal(await page.locator("#limit").inputValue(), "256");
  await navigate(page, "dashboard");
  await review(page, "ES-B02");
  assert.equal(await category.inputValue(), "billing");
  await page.locator("#confirm-decision").click();
  assert.notEqual((await receipt.innerText()).trim(), id);
  await navigate(page, "dashboard");
  assert.equal(await dashboard(page), 2);
  await review(page, "ES-B08");
  assert.equal(await category.inputValue(), "billing");
  await category.selectOption("support");
  await page.locator("#confirm-decision").click();
  await receipt.waitFor();
  assert.deepEqual(await decisions.allInnerTexts(), [
    "Facturación",
    "Soporte técnico",
  ]);
  await navigate(page, "dashboard");
  assert.equal(await dashboard(page), 3);

  for (const [ticket, decision, reason] of [
    ["ES-B19", "handoff", "Faltan detalles para identificar el problema."],
    ["ES-B11", "reject", "Oferta publicitaria sin pregunta sobre el servicio."],
  ]) {
    await review(page, ticket);
    await page.locator("#decision").selectOption(decision);
    const confirm = page.locator("#confirm-decision");
    assert.ok(await confirm.isDisabled());
    const reasonField = page.locator("#reason");
    await reasonField.fill(reason);
    await confirm.click();
    await page.getByText(reason, { exact: true }).waitFor();
    assert.equal(await page.locator("#receipt-id").count(), 0);
    await navigate(page, "dashboard");
    assert.equal(await dashboard(page), 3);
  }

  await page.setViewportSize({ width: 375, height: 850 });
  await page.locator("#language").selectOption("ru");
  await page.reload();
  assert.equal(await page.locator("html").getAttribute("lang"), "ru");
  assert.equal(await dashboard(page), 3);
  assert.match(await page.locator("#new-run").innerText(), /[а-я]/i);
  await fitsViewport(page);
  let results;
  for (const name of [
    "agents",
    "workflow",
    "tickets",
    "runs",
    "usage",
    "workspace",
  ]) {
    await navigate(page, name);
    if (name === "runs") results = await checkExport(page, id, note);
    assert.equal(
      await page
        .locator('[aria-current="page"][data-page]')
        .getAttribute("data-page"),
      name,
    );
    await fitsViewport(page);
  }
  await navigate(page, "recovery");
  await page.locator("#run-notification").click();
  await page.locator("#lose-response").click();
  const history = page.locator("#recovery-history");
  assert.match(await history.innerText(), /outcome_unknown/);
  await page.reload();
  const unknown = await downloadReport(page);
  assert.equal(unknown.recovery.retry_blocked, false);
  assert.equal(unknown.recovery.dispatch_attempts, 1);
  assert.equal(unknown.recovery.events.at(-1), "outcome_unknown");
  await page.locator("#check-retry").click();
  assert.match(await history.innerText(), /retry_denied/);
  assert.equal(await page.locator("#dispatch-count").innerText(), "1");
  await fitsViewport(page);
  await page.screenshot({
    path: path.join(output, "platform-recovery-ru.png"),
    fullPage: true,
  });
  await checkBlockedExport(page, results);
  await navigate(page, "recovery");
  await page.locator("#again").click();
  await navigate(page, "runs");
  assert.deepEqual(await downloadReport(page), {
    synthetic: true,
    build: expectedBuild,
    results,
  });
  await navigate(page, "dashboard");
  await page.locator("#reset-demo").click();
  await page.locator("#confirm-reset").click();
  assert.equal(await dashboard(page), 0);
  await page.reload();
  assert.equal(await dashboard(page), 0);
  // A standalone exercise requires no ticket, approval or receipt.
  await navigate(page, "recovery");
  await page.locator("#run-notification").click();
  const queued = await downloadReport(page);
  assert.deepEqual(queued.recovery.events, ["intent_recorded"]);
  assert.equal(queued.recovery.dispatch_attempts, 0);
  await page.locator("#lose-response").click();
  await page.locator("#check-retry").click();
  await checkBlockedExport(page, []);
  await navigate(page, "recovery");
  await page.locator("#again").click();
  await page.reload();
  assert.equal(await page.locator("#dispatch-count").innerText(), "0");
  assert.equal(await page.locator("#recovery-history code").count(), 0);
  await navigate(page, "runs");
  assert.equal(await page.locator("#export").count(), 0);
  await page.goto(url + "#lang=es");
  await page.reload();
  assert.equal(await page.locator("html").getAttribute("lang"), "es");
  await page.locator("#language").selectOption("ru");
  await page.reload();
  assert.equal(await page.locator("html").getAttribute("lang"), "ru");
  assert.deepEqual(errors, []);

  // Managed Chromium can forbid file navigation. The same raw document must still
  // initialize in an offline blank page without a server, storage or asset URLs.
  let offline = await exercisePage({ offline: true });
  try {
    await offline.page.goto(file.href);
  } catch (error) {
    if (!error.message.includes("ERR_BLOCKED_BY_ADMINISTRATOR")) throw error;
    await offline.page.context().close();
    offline = await exercisePage({ offline: true });
    await offline.page.setContent(readFileSync(file, "utf8"));
  }
  assert.equal(await dashboard(offline.page), 0);
  await review(offline.page, "ES-001");
  assert.equal(await offline.page.locator("#category").inputValue(), "access");
  await offline.page.locator("#category").selectOption("billing");
  await offline.page.locator("#confirm-decision").click();
  await offline.page.locator("#receipt-id").waitFor();
  await navigate(offline.page, "dashboard");
  assert.equal(await dashboard(offline.page), 1);
  assert.deepEqual(offline.errors, []);
} finally {
  await browser.close();
}
