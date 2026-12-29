import assert from "node:assert/strict";
import { copyFileSync, readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";
import { chromium } from "../../frontend/node_modules/playwright/index.mjs";
import {
  checkCopy,
  checkLostResponse,
  confirmTwice,
  exportData,
  navigate,
} from "./platform-report-helpers.mjs";

const [mode, base, sha, index, template, output, nextSha, nextIndex] =
  process.argv.slice(2);
const current = { git_sha: sha, source: "static_build" };
const unknown = { git_sha: null, source: "unavailable" };
const storageKey = "agentops.platform.offline.v1";
const browser = await chromium.launch({
  executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH,
  args: ["--no-sandbox", "--disable-dev-shm-usage"],
});
const download = async (page) => JSON.parse(await exportData(page));
const preview = async (page) => page.locator("#report-text").inputValue();
const fragment = (id = "missing", lang = "en") =>
  `#scenario=${id}&lang=${lang}`;

async function isolated(run, options = {}) {
  const context = await browser.newContext({
    permissions: ["clipboard-read", "clipboard-write"],
    ...options,
  });
  try {
    const page = await context.newPage();
    page.setDefaultTimeout(8000);
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    page.on("websocket", (socket) => errors.push(socket.url()));
    await context.route("**/*", (route) => {
      const request = route.request();
      const target = new URL(request.url());
      target.search = target.hash = "";
      if (
        request.method() === "GET" &&
        request.isNavigationRequest() &&
        (target.href === base ||
          (options.offline &&
            [index, template].some(
              (path) => pathToFileURL(path).href === target.href,
            )))
      ) {
        return route.continue();
      }
      errors.push(request.method() + " " + request.url());
      return route.abort();
    });
    await run(page);
    assert.deepEqual(errors, []);
  } finally {
    await context.close();
  }
}

async function openSite(page, suffix = fragment()) {
  const response = await page.goto(base + suffix);
  assert.equal(response.status(), 200);
  assert.equal(await response.headerValue("server-timing"), null);
  assert.equal(
    await page
      .locator('meta[name="agentops-source-sha"]')
      .getAttribute("content"),
    sha,
  );
}

async function originalRegressions(page) {
  await openSite(page);
  await navigate(page, "report");
  const lines = (await preview(page)).split("\n");
  if (mode === "static-sha") {
    assert.equal(lines[2], "Git SHA " + sha);
  } else {
    assert.equal(lines[0], "AgentOps · Simulated · Lost response (missing)");
  }
}

// R04, R11, R12. No mocked requests or server metrics on the actual artifact.
async function checkout(page) {
  await openSite(page);
  assert.equal(
    await page.locator(".build-strip strong").innerText(),
    "Build ·",
  );
  await checkLostResponse(page, current, output);
}

// R06. Supply controlled HTTP responses, leaving the browser's navigation timing API intact.
async function metadata() {
  const a = "a".repeat(40);
  const b = "b".repeat(64);
  const server = (value) => ({ git_sha: value, source: "server_timing" });
  const embedded = { git_sha: b, source: "static_build" };
  const source = readFileSync(template, "utf8");
  const marker = (value) =>
    `<meta name="agentops-source-sha" content="${value}">`;
  const invalid = "invalid-build-value";
  for (const [tags, metrics, expected, linked = false] of [
    [[b], { git_sha: a, published_sha: a }, server(a), true],
    [[b], { git_sha: a, published_sha: b }, server(a)],
    [[a], { git_sha: b, published_sha: [b, b] }, server(b)],
    [[], { git_sha: b }, server(b)],
    [[b], { version: "2.1.0" }, embedded],
    [[b], { published_sha: b }, embedded],
    [[b], { git_sha: invalid }, unknown],
    [[b], { git_sha: "" }, unknown],
    [[b], { git_sha: [a, b] }, unknown],
    [[b], { git_sha: [a, a] }, unknown],
    [[a, b], {}, unknown],
    [[a, a], {}, unknown],
    [[], {}, unknown],
    ...[
      "",
      invalid,
      a.slice(1),
      a + "0",
      b + "0",
      "g".repeat(40),
      a.toUpperCase(),
    ].map((value) => [[value], {}, unknown]),
  ]) {
    await isolated(async (page) => {
      const value = Object.entries(metrics)
        .flatMap(([name, values]) =>
          [values].flat().map((description) => `${name};desc="${description}"`),
        )
        .join(", ");
      await page.route(base, (route) =>
        route.fulfill({
          contentType: "text/html; charset=utf-8",
          headers: value ? { "Server-Timing": value } : {},
          body: source.replace(marker(""), tags.map(marker).join("")),
        }),
      );
      await page.goto(base + fragment());
      const prefix = JSON.stringify([tags, metrics]);
      assert.equal(
        await page.locator("#build-sha").textContent(),
        expected.git_sha || "SHA · Unavailable",
        prefix,
      );
      assert.equal(
        await page.locator("#build-sha a").count(),
        Number(linked),
        prefix,
      );
      if (linked)
        assert.equal(
          await page.locator("#build-sha a").getAttribute("href"),
          "https://github.com/Artem7898/ai-agents-platform/commit/" + a,
        );
      if (metrics.version)
        assert.equal(
          await page.locator(".build-strip strong").innerText(),
          "Build 2.1.0",
        );
      await page.locator("#run-notification").click();
      const data = await download(page);
      assert.deepEqual(data.build, expected, prefix);
      assert.equal(data.recovery.timeline[0].git_sha, expected.git_sha);
      await navigate(page, "report");
      const text = await preview(page);
      assert.equal(
        text.split("\n")[2],
        "Git SHA " + (expected.git_sha || "Unavailable"),
      );
      for (const surface of [
        text,
        JSON.stringify(data),
        await page.locator("body").innerText(),
        page.url(),
      ])
        assert.ok(!surface.includes(invalid));
    });
  }
}

const locales = [
  ["en", "Simulated", "Unavailable", "Expected", "Actual", "Pending"],
  ["es", "Simulación", "No disponible", "Esperado", "Observado", "Pendiente"],
  ["ru", "Симуляция", "Нет данных", "Ожидание", "Фактически", "Ожидается"],
];
const labels = {
  missing: ["Lost response", "Respuesta perdida", "Потеря ответа"],
  interrupted: [
    "Interrupted before dispatch",
    "Interrupción antes del envío",
    "Сбой до отправки",
  ],
  rejected: ["Explicit rejection", "Rechazo explícito", "Явный отказ"],
  empty: ["Empty response body", "Respuesta sin cuerpo", "Пустое тело ответа"],
  nonempty: [
    "Response with a body",
    "Respuesta con contenido",
    "Ответ с содержимым",
  ],
  web3: [
    "Web3 · lost acknowledgement",
    "Web3 · confirmación perdida",
    "Web3 · потеря подтверждения",
  ],
};

// R07. Both files run with Chromium offline, without HTTP headers or a share URL.
async function offline() {
  for (const [file, expected] of [
    [template, unknown],
    [index, current],
  ]) {
    for (const [lang, , fallback] of locales) {
      await isolated(
        async (page) => {
          await page.goto(pathToFileURL(file).href + fragment("missing", lang));
          assert.equal(
            await page.locator("#build-sha").textContent(),
            expected.git_sha || "SHA · " + fallback,
          );
          assert.equal(await page.locator("#copy-scenario").count(), 0);
          await page.locator("#run-notification").click();
          assert.deepEqual((await download(page)).build, expected);
          await navigate(page, "report");
          const text = await preview(page);
          assert.equal(
            text.split("\n")[2],
            "Git SHA " + (expected.git_sha || fallback),
          );
          assert.ok(!text.includes("file://"));
        },
        { offline: true },
      );
    }
  }
}

// R08. The expectations are independent of the browser's dictionary and fixtures.
async function translations() {
  const samples = { rejected: [422, 31], empty: [204, 0], nonempty: [200, 48] };
  for (const [id, names] of Object.entries(labels)) {
    for (const [
      i,
      [lang, simulated, , want, got, pending],
    ] of locales.entries()) {
      await isolated(async (page) => {
        const label = names[i];
        const outcome =
          { interrupted: "not_sent", rejected: "provider_rejected" }[id] ||
          "outcome_unknown";
        await openSite(page, fragment(id, lang));
        assert.equal(await page.locator("#scenario").inputValue(), id);
        for (const actual of [pending, outcome]) {
          await navigate(page, "report");
          const text = await preview(page);
          const lines = text.split("\n");
          assert.equal(lines[0], `AgentOps · ${simulated} · ${label} (${id})`);
          assert.equal(lines[3], base + fragment(id, lang));
          assert.equal(
            lines[7],
            `4. ${label} — ${want}: ${outcome} / ${got}: ${actual}`,
          );
          assert.equal(
            await page
              .locator("#checklist .check-grid span")
              .nth(6)
              .innerText(),
            "4. " + label,
          );
          await checkCopy(page, "#copy-report", text);
          await navigate(page, "recovery");
          if (actual === pending) {
            await page.locator("#run-notification").click();
            await page.locator("#lose-response").click();
          }
        }
        const data = await download(page);
        assert.deepEqual(data.results, []);
        assert.deepEqual(data.build, current);
        const r = data.recovery;
        assert.deepEqual(
          [r.scenario, r.scenario_label, r.scenario_locale],
          [id, label, lang],
        );
        assert.equal(r.dispatch_attempts, id === "interrupted" ? 0 : 1);
        assert.equal(r.http_status, null);
        if (samples[id]) {
          const [http_status, body_bytes] = samples[id];
          assert.deepEqual(r.sample_response, { http_status, body_bytes });
        } else assert.ok(!Object.hasOwn(r, "sample_response"));
      });
    }
  }
}

// R09. Verify the selected text after a denied write, not just the toast.
async function clipboard(page) {
  await openSite(page, "?irrelevant=ignored" + fragment());
  await checkCopy(page, "#copy-scenario", base + fragment());
  await navigate(page, "report");
  const text = await preview(page);
  await checkCopy(page, "#copy-report", text);
  await page.evaluate(() => {
    navigator.clipboard.writeText = async () => {
      throw new DOMException("Denied", "NotAllowedError");
    };
  });
  await page.locator("#copy-report").click();
  await page.waitForFunction(() => {
    const field = document.querySelector("#report-text");
    return (
      document.activeElement === field &&
      field.selectionStart === 0 &&
      field.selectionEnd === field.value.length
    );
  });
  assert.equal(await preview(page), text);
}

const readState = (page) =>
  page.evaluate((key) => JSON.parse(localStorage.getItem(key)), storageKey);
const saveState = (page, state) =>
  page.evaluate(
    ([key, value]) => localStorage.setItem(key, JSON.stringify(value)),
    [storageKey, state],
  );
async function followFragment(page, hash) {
  await page.goto(base + hash);
  await page.waitForFunction(() => location.hash === "");
}

// R10. A language switch changes only translated fields of an active exercise.
async function language() {
  await isolated(async (page) => {
    await openSite(page);
    await page.locator("#run-notification").click();
    await page.locator("#lose-response").click();
    const initial = await download(page);
    for (const [i, [lang, simulated]] of locales.entries()) {
      await page.locator("#language").selectOption(lang);
      const label = labels.missing[i];
      const actual = await download(page);
      assert.deepEqual(actual, {
        ...initial,
        recovery: {
          ...initial.recovery,
          scenario_label: label,
          scenario_locale: lang,
        },
      });
      assert.ok(!JSON.stringify(await readState(page)).includes(label));
      await navigate(page, "report");
      assert.equal(
        (await preview(page)).split("\n")[0],
        `AgentOps · ${simulated} · ${label} (missing)`,
      );
      await navigate(page, "recovery");
    }
    await followFragment(page, fragment("interrupted"));
    assert.deepEqual(await download(page), initial);
  });
  await isolated(async (page) => {
    await openSite(page, fragment("nonempty"));
    for (const key of ["constructor", "unknown-value", "__proto__"]) {
      await followFragment(page, fragment(key));
      assert.equal(await page.locator("#scenario").inputValue(), "nonempty");
      await navigate(page, "report");
      assert.ok(!(await preview(page)).includes(key));
      await navigate(page, "recovery");
    }
    await saveState(page, {
      ...(await readState(page)),
      scenario: "constructor",
    });
    await page.reload();
    assert.equal(await page.locator("#scenario").inputValue(), "missing");
    await navigate(page, "report");
    assert.ok(!(await preview(page)).includes("constructor"));
  });
}

// R13, R14. Replace only the served document. This context keeps its original v1 storage.
async function upgrade(page) {
  await openSite(page);
  const results = await confirmTwice(page, current);
  await navigate(page, "recovery");
  await page.locator("#run-notification").click();
  if (mode === "legacy") await page.locator("#lose-response").click();
  const before = await download(page);
  const original = before.recovery.timeline;
  assert.equal(original[0].git_sha, sha);
  assert.ok(Number.isFinite(Date.parse(original[0].observed_at)));
  if (mode === "legacy") {
    const v1 = await readState(page);
    delete v1.steps[0].time;
    v1.steps[1].sha = "damaged";
    delete v1.runs["ES-001"].started;
    v1.runs["ES-001"].replayed.sha = "invalid";
    await saveState(page, v1);
  }
  copyFileSync(nextIndex, index);
  await page.reload();
  assert.equal(await page.locator("#build-sha").textContent(), nextSha);
  if (mode === "mixed") await page.locator("#lose-response").click();
  await page.locator("#check-retry").click();
  const data = await download(page);
  assert.deepEqual(data.build, { git_sha: nextSha, source: "static_build" });
  const events = data.recovery.timeline;
  assert.deepEqual(
    events.map((event) => event.code),
    ["intent_recorded", "dispatching", "outcome_unknown", "retry_denied"],
  );
  assert.equal(events[3].git_sha, nextSha);
  assert.ok(Number.isFinite(Date.parse(events[3].observed_at)));
  assert.equal(events[1].observed_at, events[2].observed_at);
  if (mode === "mixed") {
    assert.deepEqual(events[0], original[0]);
    assert.ok(Number.isFinite(Date.parse(events[1].observed_at)));
    assert.deepEqual(
      events.map((event) => event.git_sha),
      [sha, nextSha, nextSha, nextSha],
    );
  } else {
    assert.deepEqual(events.slice(0, 3), [
      { ...original[0], observed_at: null },
      { ...original[1], git_sha: null },
      { ...original[2], git_sha: null },
    ]);
    results[0].provenance.classified = { sha: null, time: null };
    results[0].provenance.last_replay.sha = null;
  }
  assert.deepEqual(data.results, results);
}

// R15. Every available export is a read-only snapshot.
async function lifecycle(page) {
  await openSite(page);
  const results = await confirmTwice(page, current);
  // confirmTwice has already verified the complete pre-exercise export from Runs.
  const tickets = { synthetic: true, build: current, results };
  await navigate(page, "recovery");
  await page.locator("#run-notification").click();
  const started = await download(page);
  assert.deepEqual(started.recovery.events, ["intent_recorded"]);
  assert.deepEqual(started.results, results);
  assert.deepEqual(started.build, current);
  await page.locator("#lose-response").click();
  await page.locator("#check-retry").click();
  const done = await download(page);
  assert.equal(done.recovery.dispatch_attempts, 1);
  assert.equal(done.recovery.events.length, 4);
  assert.deepEqual(await download(page), done);
  await navigate(page, "runs");
  assert.deepEqual(await download(page), done);
  assert.deepEqual(await download(page), done);
  await navigate(page, "recovery");
  await page.locator("#again").click();
  await navigate(page, "runs");
  assert.deepEqual(await download(page), tickets);
  await navigate(page, "dashboard");
  await page.locator("#reset-demo").click();
  await page.locator("#confirm-reset").click();
  await page.reload();
  assert.equal(await page.locator("#receipt-count").innerText(), "0");
  await navigate(page, "runs");
  assert.equal(await page.locator("#export").count(), 0);
  await navigate(page, "recovery");
  assert.equal(await page.locator("#recovery-history code").count(), 0);
  await page.locator("#run-notification").click();
  const fresh = await download(page);
  assert.deepEqual(fresh.build, current);
  assert.deepEqual(fresh.results, []);
  assert.deepEqual(fresh.recovery.events, ["intent_recorded"]);
}

async function checkWidth(page) {
  assert.ok(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  );
}

// R16. Inputs may influence decisions, never the provenance of the loaded page.
async function privacy(page) {
  const fake = "f".repeat(40);
  const query = "?git_sha=" + fake + "&note=sentinel-query";
  await openSite(
    page,
    query + fragment() + "&build=" + fake + "&note=sentinel-fragment",
  );
  assert.equal(
    await page
      .locator('meta[http-equiv="Content-Security-Policy"]')
      .getAttribute("content"),
    "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:; media-src 'self'; base-uri 'none'; form-action 'none'",
  );
  await saveState(page, {
    ...(await readState(page)),
    build: { git_sha: fake },
    scenario_label: "sentinel-storage",
    published_sha: fake,
  });
  await page.reload();
  await checkWidth(page);
  await checkCopy(page, "#copy-scenario", base + fragment());
  for (const [ticket, note] of [
    ["ES-001", "person@example.invalid " + fake],
    ["ES-B02", "Private operator comment"],
  ]) {
    await navigate(page, "dashboard");
    await page.locator(`[data-case="${ticket}"]`).first().click();
    await page.locator("#reason").fill(note);
    await page.locator("#confirm-decision").click();
  }
  await navigate(page, "recovery");
  await page.locator("#run-notification").click();
  await page.locator("#lose-response").click();
  await page.locator("#check-retry").click();
  await checkWidth(page);
  const data = await download(page);
  assert.deepEqual(data.build, current);
  assert.equal(
    data.results.find((r) => r.ticket_id === "ES-001").note,
    "[redacted]",
  );
  assert.equal(
    data.results.find((r) => r.ticket_id === "ES-B02").note,
    "Private operator comment",
  );
  const unsafe = new RegExp(fake + "|sentinel-|person@example");
  assert.doesNotMatch(JSON.stringify(data), unsafe);
  await navigate(page, "report");
  await checkWidth(page);
  const text = await preview(page);
  assert.equal(text.split("\n")[2], "Git SHA " + sha);
  assert.equal(text.split("\n")[3], base + fragment());
  assert.doesNotMatch(text, /Private operator comment/);
  assert.doesNotMatch(text, unsafe);
  assert.doesNotMatch(await page.locator("#app").innerHTML(), unsafe);
  await checkCopy(page, "#copy-report", text);
  const repo = "https://github.com/Artem7898/ai-agents-platform";
  assert.deepEqual(
    await page
      .locator("#trust a")
      .evaluateAll((links) =>
        links.map((a) => [a.href, a.rel, a.referrerPolicy]),
      ),
    [
      repo + "/commit/cc7365da400732ba22be6998a9b14d29f9b03567",
      repo +
        "/blob/43c97c597570b17207f019717c791dddec3b1b31/docs/evidence/recovery-audit/README.md",
      "https://github.com/Kushmanmb/0xcon-public-evidence/blob/91d6a6c22d69c0a82e5f275266bfd5bc85c28e13c23faa3e912fa247b9dd80e7/ai-agents-platform/README.md",
    ].map((url) => [url, "noopener noreferrer", "no-referrer"]),
  );
}

try {
  const suites = { metadata, offline, translations, language };
  const cases = {
    "static-sha": originalRegressions,
    "report-heading": originalRegressions,
    checkout,
    clipboard,
    mixed: upgrade,
    legacy: upgrade,
    lifecycle,
    privacy,
  };
  if (Object.hasOwn(suites, mode)) await suites[mode]();
  else
    await isolated(
      cases[mode],
      mode === "privacy" ? { viewport: { width: 375, height: 812 } } : {},
    );
} finally {
  await browser.close();
}
