// Exercise the same guest workflow on the Pages artifact and the Django demo.
import assert from "node:assert/strict";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import path from "node:path";

export async function navigate(page, name) {
  const link = page.locator(`[data-page="${name}"]:visible`).first();
  if (!(await link.isVisible())) await page.locator("#menu").click();
  await link.click();
}

export async function exportData(page) {
  const [download] = await Promise.all([
    page.waitForEvent("download"),
    page.locator("#export").click(),
  ]);
  return readFileSync(await download.path(), "utf8");
}

export async function checkCopy(page, button, expected) {
  await page.evaluate(() => navigator.clipboard.writeText(""));
  await page.locator(button).click();
  await page.waitForFunction(
    async () => (await navigator.clipboard.readText()) !== "",
  );
  const copied = await page.evaluate(() => navigator.clipboard.readText());
  assert.equal(copied, expected);
  return copied;
}

export async function checkDetails(
  page,
  { git_sha: sha },
  deployment = "Unavailable",
) {
  assert.equal(
    await page.locator("#build-sha").textContent(),
    sha || "SHA · Unavailable",
  );
  const details = page.locator("#technical-details");
  await details.locator("summary").click();
  const value = (key) =>
    details
      .locator("dl div")
      .filter({ hasText: key })
      .locator("dd")
      .innerText();
  assert.equal(await value("Git SHA"), sha || "Unavailable");
  assert.equal(await value("Deployment time"), deployment);
  await details.locator("summary").click();
}

export async function confirmTwice(page, expectedBuild) {
  await navigate(page, "dashboard");
  const count = page.locator("#receipt-count");
  assert.equal(await count.innerText(), "0");
  const ticket = page.locator('[data-case="ES-001"]').first();
  await ticket.click();
  assert.equal(await page.locator("#category").inputValue(), "access");
  await page.locator("#category").selectOption("billing");
  const receipt = page.locator("#receipt-id");
  assert.equal(await receipt.count(), 0);
  await page.locator("#confirm-decision").click();
  const id = await receipt.innerText();
  assert.match(id, /^RCPT-[A-Z0-9]+-ES-001$/);

  await navigate(page, "runs");
  const before = JSON.parse(await exportData(page));
  assert.deepEqual(before.build, expectedBuild);
  assert.equal(before.results.length, 1);
  const [result] = before.results;
  assert.equal(result.ticket_id, "ES-001");
  assert.ok(result.run_id);
  assert.equal(result.receipt_id, id);
  assert.equal(result.recommendation, "access");
  assert.equal(result.category, "billing");
  assert.equal(result.action, "confirm");
  assert.equal(result.repeated_confirmations, 0);
  assert.equal(result.provenance.last_replay, null);
  assert.equal(result.provenance.trust_level, "SIMULATED");
  assert.equal(result.provenance.source, "browser_simulation");

  await navigate(page, "dashboard");
  assert.equal(await count.innerText(), "1");
  await ticket.click();
  await page.locator("#repeat-decision").click();
  assert.equal(await receipt.innerText(), id);
  await navigate(page, "dashboard");
  assert.equal(await count.innerText(), "1");
  await navigate(page, "runs");
  const after = JSON.parse(await exportData(page));
  const { classified, reviewed, last_replay } = after.results[0].provenance;
  for (const stamp of [classified, reviewed, last_replay]) {
    assert.equal(stamp.sha, expectedBuild.git_sha);
    assert.ok(Number.isFinite(Date.parse(stamp.time)));
  }
  // Only the repeat counter and replay timestamp may change.
  assert.deepEqual(after, {
    synthetic: true,
    build: expectedBuild,
    results: [
      {
        ...result,
        repeated_confirmations: 1,
        provenance: { ...result.provenance, last_replay },
      },
    ],
  });
  return after.results;
}

export async function checkLostResponse(page, expectedBuild, outputDir) {
  assert.equal(await page.locator("#scenario").inputValue(), "missing");
  assert.equal(await page.locator("html").getAttribute("lang"), "en");
  const { origin, pathname } = new URL(page.url());
  const link = origin + pathname + "#scenario=missing&lang=en";
  await checkCopy(page, "#copy-scenario", link);
  const results = await confirmTwice(page, expectedBuild);
  await navigate(page, "recovery");
  await page.locator("#scenario").selectOption("missing");
  await page.locator("#run-notification").click();
  await page.locator("#lose-response").click();
  const unknown = JSON.parse(await exportData(page)).recovery;
  assert.equal(unknown.outcome, "outcome_unknown");
  assert.equal(unknown.retry_blocked, false);
  assert.equal(unknown.dispatch_attempts, 1);
  await page.locator("#check-retry").click();
  const blocked = JSON.parse(await exportData(page));
  assert.equal(blocked.recovery.retry_blocked, true);
  assert.equal(blocked.recovery.dispatch_attempts, 1);
  await page.reload();

  const data = JSON.parse(await exportData(page));
  assert.deepEqual(data, blocked);
  assert.equal(data.synthetic, true);
  assert.deepEqual(data.build, expectedBuild);
  assert.deepEqual(data.results, results);
  const { recovery } = data;
  assert.equal(recovery.outcome, "outcome_unknown");
  assert.equal(recovery.policy, "strict");
  assert.equal(recovery.scenario, "missing");
  assert.equal(recovery.scenario_label, "Lost response");
  assert.equal(recovery.scenario_locale, "en");
  assert.equal(recovery.trust_level, "SIMULATED");
  assert.equal(recovery.source, "browser_simulation");
  assert.equal(recovery.http_status, null);
  assert.ok(!Object.hasOwn(recovery, "sample_response"));
  const events = [
    "intent_recorded",
    "dispatching",
    "outcome_unknown",
    "retry_denied",
  ];
  assert.deepEqual(recovery.events, events);
  assert.deepEqual(
    recovery.timeline.map((event) => event.code),
    events,
  );
  assert.deepEqual(
    await page.locator("#recovery-history code").allTextContents(),
    events,
  );
  assert.equal(await page.locator("#dispatch-count").innerText(), "1");
  assert.equal(
    await page
      .locator("#run-notification, #lose-response, #check-retry")
      .count(),
    0,
  );
  for (const event of recovery.timeline) {
    assert.equal(event.git_sha, expectedBuild.git_sha);
    assert.ok(Number.isFinite(Date.parse(event.observed_at)));
  }
  await checkDetails(
    page,
    expectedBuild,
    expectedBuild.source === "server_timing"
      ? process.env.APP_DEPLOYED_AT
      : undefined,
  );
  if (expectedBuild.source === "static_build") {
    assert.equal(
      await page.locator("#build-sha a, #technical-details a").count(),
      0,
    );
    assert.doesNotMatch(
      await page.locator(".build-strip").innerText(),
      /Deployed/,
    );
  }
  await navigate(page, "report");
  const receipt = results[0].receipt_id;
  const rows = [
    ["ES-001", "Access", "Access"],
    ["Review", "Billing", "Billing"],
    ["Repeat", "Same receipt", receipt],
    ["Lost response", "outcome_unknown", "outcome_unknown"],
    ["Retry safety", "retry_denied", "retry_denied"],
    ["Dispatch attempts", "1", "1"],
  ];
  assert.deepEqual(
    await page.locator("#checklist .check-grid strong").allInnerTexts(),
    rows.map((row) => row[2]),
  );
  const preview = await page.locator("#report-text").inputValue();
  const [heading, generated, sha, url, ...steps] = preview.split("\n");
  assert.equal(heading, "AgentOps · Simulated · Lost response (missing)");
  assert.match(generated, /^Report generated /);
  assert.ok(
    Number.isFinite(Date.parse(generated.slice("Report generated ".length))),
  );
  assert.equal(sha, "Git SHA " + expectedBuild.git_sha);
  assert.equal(url, link);
  assert.deepEqual(
    steps,
    rows.map(
      ([label, want, got], i) =>
        `${i + 1}. ${label} — Expected: ${want} / Actual: ${got}`,
    ),
  );
  const text = await checkCopy(page, "#copy-report", preview);
  await navigate(page, "runs");
  const raw = await exportData(page);
  assert.deepEqual(JSON.parse(raw), data);
  mkdirSync(outputDir, { recursive: true });
  writeFileSync(path.join(outputDir, "report.txt"), text);
  writeFileSync(path.join(outputDir, "report.json"), raw);
  return { text, data };
}
