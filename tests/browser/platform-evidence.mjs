// Guest review must work without registration, external HTTP or a real provider.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { chromium } from "../../frontend/node_modules/playwright/index.mjs";

import {
  checkCopy,
  checkDetails,
  checkLostResponse,
  exportData,
  navigate,
} from "./platform-report-helpers.mjs";

const [, , origin, output, mode] = process.argv;
const sha = process.argv[5] || null;
const expectedBuild = {
  git_sha: sha,
  source: sha ? "server_timing" : "unavailable",
};
const url = origin + "/sandbox/platform/";
const browser = await chromium.launch({
  executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH,
  args: ["--no-sandbox", "--disable-dev-shm-usage"],
});

async function checkSummary(page) {
  const summary = page.locator("#failure-summary");
  const text = await summary.innerText();
  assert.match(text, /outcome_unknown/);
  assert.doesNotMatch(text, /\b500\b|provider_rejected/);
  assert.match(text, /simulated/i);
  const box = await summary.boundingBox();
  assert.ok(
    box && box.y >= 0 && box.y + box.height <= page.viewportSize().height,
    "The summary should fit above the fold",
  );
  assert.ok(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  );
  const panel = page.locator("#technical-details");
  const toggle = panel.locator("summary").first();
  assert.equal(await panel.evaluate((details) => details.open), false);
  await toggle.press("Enter");
  assert.equal(await panel.evaluate((details) => details.open), true);
  assert.match(await panel.innerText(), /simulated|no actual HTTP/i);
  await toggle.press("Space");
  assert.equal(await panel.evaluate((details) => details.open), false);
}

async function checkFixtures(page) {
  const choice = page.locator("#scenario");
  let sharedUrl;
  assert.equal(await choice.inputValue(), "missing");
  for (const [id, status, body, verdict, observation] of [
    [
      "interrupted",
      "Not received",
      "Not received",
      "not_sent",
      "request_failed",
    ],
    ["rejected", "422", "Non-empty", "provider_rejected", "provider_rejected"],
    ["empty", "204", "Empty", "outcome_unknown", "response_received"],
    ["nonempty", "200", "Non-empty", "outcome_unknown", "response_received"],
    [
      "web3",
      "Not received",
      "Not received",
      "outcome_unknown",
      "response_missing",
    ],
    [
      "missing",
      "Not received",
      "Not received",
      "outcome_unknown",
      "response_missing",
    ],
  ]) {
    await choice.selectOption(id);
    assert.equal(await page.locator("#http-status").innerText(), status);
    assert.equal(await page.locator("#body-state").innerText(), body);
    assert.ok(
      (await page.locator("#failure-summary").innerText()).includes(verdict),
      id,
    );
    assert.ok(
      (await page.locator("#technical-details").textContent()).includes(
        observation,
      ),
      id,
    );
    if (id === "empty") {
      sharedUrl = await checkCopy(
        page,
        "#copy-scenario",
        url + "#scenario=empty&lang=en",
      );
    }
    // Inspecting a fixture cannot dispatch a real or simulated action.
    assert.equal(await page.locator("#dispatch-count").innerText(), "0");
  }
  return sharedUrl;
}

const sensitive = /person@example\.invalid|sentinel-|5550199/i;
const sampleHeaders = [
  "Authorization: Bearer sentinel-auth",
  "Cookie: session=sentinel-cookie",
  "Set-Cookie: session=sentinel-response",
  "X-API-Key: sentinel-key",
  "person@example.invalid",
  "+1 202 5550199",
];
const operatorNote = "Internal comment from a demo reviewer";

async function checkPrivacy(page) {
  assert.doesNotMatch(await page.locator("#app").innerHTML(), sensitive);
  assert.doesNotMatch(
    await page.evaluate(() => JSON.stringify(localStorage)),
    sensitive,
  );
}

async function checkRedaction(page) {
  await page.locator('[data-case="ES-001"]').first().click();
  await page.locator("#category").selectOption("billing");
  const reason = page.locator("#reason");
  await reason.fill(sampleHeaders.join("\n"));
  assert.doesNotMatch(await reason.inputValue(), sensitive);
  // A partly masked header must not let its value through on later keystrokes.
  await reason.clear();
  await reason.pressSequentially(sampleHeaders[0]);
  assert.doesNotMatch(await reason.inputValue(), sensitive);
  await page.locator("#confirm-decision").click();
  const provenance = page.locator("[data-ticket-id] .provenance");
  assert.equal(await provenance.count(), 2);
  for (const entry of await provenance.all()) {
    assert.match(await entry.innerText(), /simulated/i);
    assert.equal(await entry.locator("time").count(), 1);
  }
  await checkPrivacy(page);
  // Old v1 sessions may already contain unmasked notes. Check each kind separately.
  for (const sample of sampleHeaders) {
    await page.evaluate((note) => {
      const key = "agentops.platform.offline.v1";
      const session = JSON.parse(localStorage.getItem(key));
      const run = session.runs["ES-001"];
      run.note = note;
      delete run.started;
      delete run.reviewed;
      localStorage.setItem(key, JSON.stringify(session));
    }, sample);
    await page.reload();
    await checkPrivacy(page);
  }
  assert.equal(await provenance.locator("time, a").count(), 0);
  assert.match(await provenance.first().innerText(), /unavailable/i);
  await navigate(page, "runs");
  await checkPrivacy(page);
  const exported = await exportData(page);
  assert.doesNotMatch(exported, sensitive);
  assert.equal(JSON.parse(exported).results[0].category, "billing");

  // Even benign free text from local results must stay out of the shareable report.
  await navigate(page, "dashboard");
  await page.locator('[data-case="ES-B02"]').first().click();
  await page.locator("#reason").fill(operatorNote);
  await page.locator("#confirm-decision").click();
}

async function checkReport(page) {
  await navigate(page, "report");
  await checkPrivacy(page);
  assert.ok(await page.locator("#checklist").isVisible());
  const trust = page.locator("#trust");
  const labels = await trust.innerText();
  for (const label of [
    /simulated/i,
    /locally tested/i,
    /limited scope/i,
    /not verified/i,
  ]) {
    assert.match(labels, label);
  }
  const links = await trust
    .locator("a")
    .evaluateAll((items) => items.map((a) => a.href));
  assert.ok(
    links.some((href) =>
      href.endsWith("/commit/" + process.env.APP_RELEASE_SHA),
    ),
  );
  for (const href of links) {
    assert.match(
      href,
      /\/(commit|blob|tree)\/([a-f0-9]{40}|[a-f0-9]{64})(\/|$)/,
    );
  }
  const text = await page.locator("#report-text").inputValue();
  assert.match(text, /expected/i);
  assert.match(text, /actual/i);
  assert.ok(text.includes(process.env.APP_RELEASE_SHA));
  assert.doesNotMatch(text, sensitive);
  assert.ok(!text.includes(operatorNote));
  assert.equal(
    text.split("\n")[0],
    "AgentOps · Simulated · Lost response (missing)",
  );
  await checkCopy(page, "#copy-report", text);
}

async function guestPage() {
  const context = await browser.newContext({
    viewport: { width: 1366, height: 768 },
  });
  await context.grantPermissions(["clipboard-read", "clipboard-write"], {
    origin,
  });
  const page = await context.newPage();
  page.setDefaultTimeout(7000);
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("websocket", (socket) => errors.push(socket.url()));
  page.on("console", (message) => {
    if (sensitive.test(message.text()))
      errors.push("Privacy violation in console");
  });
  await context.route("**/*", async (route) => {
    const request = route.request();
    if (
      request.method() === "GET" &&
      request.isNavigationRequest() &&
      request.url().split("#")[0] === url
    ) {
      await route.continue();
    } else {
      errors.push(request.url());
      await route.abort();
    }
  });
  return { page, errors };
}

async function checkDjangoRelease(page) {
  const response = await page.goto(url + "#scenario=missing&lang=en");
  const template = new URL(
    "../../src/console/templates/sandbox/platform.html",
    import.meta.url,
  );
  assert.deepEqual(await response.body(), readFileSync(template));
  const published = sha && process.env.SANDBOX_PUBLIC_REVISION === "1";
  const timing = await page.evaluate(() =>
    performance
      .getEntriesByType("navigation")[0]
      .serverTiming.filter((entry) =>
        ["git_sha", "published_sha"].includes(entry.name),
      )
      .map((entry) => [entry.name, entry.description]),
  );
  assert.deepEqual(timing, [
    ...(sha ? [["git_sha", sha]] : []),
    ...(published ? [["published_sha", sha]] : []),
  ]);
  await checkDetails(page, expectedBuild, process.env.APP_DEPLOYED_AT);
  for (const scope of ["#build-sha", "#technical-details"]) {
    const links = await page
      .locator(scope + " a")
      .evaluateAll((items) => items.map((a) => a.href));
    assert.deepEqual(
      links,
      published
        ? ["https://github.com/Artem7898/ai-agents-platform/commit/" + sha]
        : [],
    );
  }
  await page.locator("#run-notification").click();
  const report = JSON.parse(await exportData(page));
  assert.deepEqual(report.build, expectedBuild);
  assert.equal(report.recovery.timeline[0].git_sha, sha);
  await navigate(page, "report");
  const text = await page.locator("#report-text").inputValue();
  assert.equal(text.split("\n")[2], "Git SHA " + (sha || "Unavailable"));
  await checkCopy(page, "#copy-report", text);
}

async function checkEvidence(page) {
  await page.goto(url);
  assert.equal(
    await page.locator("#build-sha").textContent(),
    process.env.APP_RELEASE_SHA,
  );
  await checkSummary(page);
  await checkRedaction(page);
  await navigate(page, "recovery");
  const sharedUrl = await checkFixtures(page);
  await page.locator("#run-notification").click();
  await page.locator("#lose-response").click();
  await page.setViewportSize({ width: 375, height: 812 });
  await checkSummary(page);
  assert.equal(await page.locator("#stage").innerText(), "response");
  await page.locator("#check-retry").click();
  await page.reload();
  assert.equal(await page.locator("#dispatch-count").innerText(), "1");
  assert.equal(await page.locator("#check-retry, #lose-response").count(), 0);
  await checkReport(page);
  // A recipient can open the shared fixture in a fresh session without any local data.
  await page.evaluate(() =>
    localStorage.removeItem("agentops.platform.offline.v1"),
  );
  await page.goto("about:blank");
  await page.goto(sharedUrl);
  assert.equal(await page.locator("#scenario").inputValue(), "empty");
  assert.equal(await page.locator("#body-state").innerText(), "Empty");
  assert.equal(await page.locator("#dispatch-count").innerText(), "0");
  await page.locator("#run-notification").click();
  await page.locator("#lose-response").click();
  const { build, recovery } = JSON.parse(await exportData(page));
  assert.deepEqual(build, expectedBuild);
  assert.equal(recovery.scenario, "empty");
  assert.equal(recovery.scenario_locale, "en");
  assert.equal(recovery.scenario_label, "Empty response body");
  assert.equal(recovery.http_status, null);
  assert.equal(recovery.sample_response.http_status, 204);
  assert.equal(recovery.sample_response.body_bytes, 0);
  assert.equal(recovery.response_body, "empty");
  assert.equal(recovery.trust_level, "SIMULATED");
  for (const event of recovery.timeline) {
    assert.equal(event.git_sha, process.env.APP_RELEASE_SHA);
    assert.ok(Number.isFinite(Date.parse(event.observed_at)));
  }
}

try {
  const { page, errors } = await guestPage();
  if (mode === "metadata") {
    await checkDjangoRelease(page);
  } else {
    await checkEvidence(page);
    await page.context().close();
    const fresh = await guestPage();
    await fresh.page.goto(url + "#scenario=missing&lang=en");
    await checkLostResponse(fresh.page, expectedBuild, output);
    assert.deepEqual(fresh.errors, []);
  }
  assert.deepEqual(errors, []);
} finally {
  await browser.close();
}
