// Run from the repository with frontend dependencies, Playwright Chromium and FFmpeg.
// node scripts/record_platform_walkthrough.mjs [input.html] [output.mp4]
// The adjacent VTT files are timed to this sequence. No browser, API or wallet
// credentials are required. A new Chromium context has no network access.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { readFile, rename } from "node:fs/promises";
import { pathToFileURL } from "node:url";
import { chromium } from "../frontend/node_modules/playwright/index.mjs";

const base = "src/console/templates/sandbox";
const [, , input = `${base}/platform.html`, output = `${base}/walkthrough.mp4`] = process.argv;
const width = 1280;
const height = 680;
const fps = 20;
const duration = 120;
const browser = await chromium.launch({
  executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH,
});
const encoder = spawn(
  "ffmpeg",
  [
    "-nostdin",
    "-loglevel",
    "error",
    "-y",
    "-f",
    "image2pipe",
    "-framerate",
    String(fps),
    "-c:v",
    "png",
    "-i",
    "-",
    // Leave the bottom of the frame clear for the selectable captions.
    "-filter_complex",
    `[0:v]pad=1920:1200:0:0:color=0x191726[ui];color=0xab93ff:s=1920x6:r=${fps}[bar];[ui][bar]overlay=x='-W+W*t/${duration}':y=1020:shortest=1`,
    "-an",
    "-c:v",
    "libx264",
    "-preset",
    "veryfast",
    "-crf",
    "16",
    "-threads",
    "2",
    "-pix_fmt",
    "yuv420p",
    "-g",
    String(fps * 4),
    "-movflags",
    "+faststart",
    output + ".partial.mp4",
  ],
  { stdio: ["pipe", "ignore", "inherit"] },
);
const finished = once(encoder, "close");
try {
  const page = await browser.newPage({
    offline: true,
    viewport: { width, height },
    deviceScaleFactor: 1.5,
  });
  page.setDefaultTimeout(4500);
  await page.goto(pathToFileURL(input).href);
  await page.locator("#receipt-count").waitFor();
  let frame = 0;

  // Repeat still frames without re-rendering, for consistent reading time
  // independent of the host clock, browser latency or encoding speed.
  async function until(seconds = (frame + 1) / fps) {
    const end = Math.round(seconds * fps);
    assert.ok(end >= frame, `Overlapping cues at ${seconds}s`);
    if (end === frame) return;
    const png = await page.screenshot({ animations: "disabled" });
    while (frame < end) {
      if (!encoder.stdin.write(png)) await once(encoder.stdin, "drain");
      frame++;
    }
  }

  let pointer = { x: 650, y: 120 };
  // Move a presentation pointer to the actual control. Keep all application
  // content, decisions, event codes and receipt IDs as rendered by the demo.
  async function focus(seconds, selector, action) {
    await until(seconds);
    const element = page.locator(selector).first();
    await element.waitFor();
    const goal = await element.evaluate((target) => {
      const r = target.getBoundingClientRect();
      const y = r.y + r.height / 2;
      const adjustment = r.bottom > innerHeight - 22 || r.top < 84 ? y - innerHeight / 2 : 0;
      const last = document.documentElement.scrollHeight - innerHeight;
      const scroll = target.closest("aside")
        ? 0
        : Math.min(last, Math.max(0, scrollY + adjustment)) - scrollY;
      return { x: r.x + r.width * 0.72, y: y - scroll, scrollY, scroll };
    });
    for (let i = 1; i <= 20; i++) {
      const ratio = Math.min(i / 13, 1);
      const ease = ratio * ratio * (3 - 2 * ratio);
      const x = pointer.x + (goal.x - pointer.x) * ease;
      const y = pointer.y + (goal.y - pointer.y) * ease;
      await page.evaluate(
        ({ x, y, top, pulse }) => {
          window.scrollTo(0, top);
          let cursor = document.getElementById("walkthrough-pointer");
          if (!cursor) {
            cursor = document.createElement("div");
            cursor.id = "walkthrough-pointer";
            cursor.style.cssText = "position:fixed;z-index:99999;pointer-events:none";
            cursor.innerHTML = `<div style="position:absolute;border-radius:50%;background:#9561f73c;border:2px solid #8e5ae7a6;transform:translate(-50%,-50%)"></div>
          <svg width="26" height="31" viewBox="0 0 26 31" style="position:relative;filter:drop-shadow(0 1px 2px #29104d77)"><path d="M1 1L2 25L9 19L15 30L20 27L14 16L24 15Z" fill="#282236" stroke="white" stroke-width="2" stroke-linejoin="round"/></svg>`;
            document.body.append(cursor);
          }
          Object.assign(cursor.style, { left: x + "px", top: y + "px" });
          const size = 34 + 40 * pulse + "px";
          Object.assign(cursor.firstChild.style, { width: size, height: size, opacity: 1 - pulse });
        },
        { x, y, top: goal.scrollY + goal.scroll * ease, pulse: Math.max(0, (i - 13) / 7) },
      );
      await until();
    }
    pointer = { x: goal.x, y: goal.y };
    await page.evaluate(() => document.getElementById("walkthrough-pointer").remove());
    if (action === "click") await element.click();
    if (action === "billing") await element.selectOption("billing");
  }

  // The operator corrects a simulated recommendation. Only approval writes.
  await focus(3, "#start-example", "click");
  assert.equal(await page.locator("#category").inputValue(), "access");
  await focus(7, ".review-text");
  await focus(13, "[data-ticket-id] .badge.purple");
  await focus(18, "#category", "billing");
  assert.equal(await page.locator("#receipt-id").count(), 0);
  await focus(25, "#confirm-decision", "click");
  const receipt = await page.locator("#receipt-id").innerText();
  await focus(29, "#receipt-id");
  await focus(35, "#repeat-decision", "click");
  assert.equal(await page.locator("#receipt-id").innerText(), receipt);
  await focus(39, ".notice.ok");
  await focus(45, '[data-page="runs"]', "click");
  await focus(48, "details summary", "click");
  await focus(53, '[data-page="recovery"]', "click");

  // Loss of the response must never trigger a second simulated dispatch.
  await focus(58, "#run-notification", "click");
  await focus(64, "#lose-response", "click");
  await focus(70, "#failure-summary");
  await focus(74, "#technical-details summary", "click");
  await focus(81, "#check-retry", "click");
  await focus(86, "#dispatch-count");
  // Mark the reload on screen so an unchanged outcome is easy to follow.
  await until(88);
  await page.evaluate(() => {
    const shortcut = document.createElement("kbd");
    shortcut.textContent = "↻  Ctrl + R";
    shortcut.style.cssText =
      "position:fixed;bottom:5%;left:50%;transform:translateX(-50%);z-index:99999;background:#211937ea;color:white;border-radius:12px;padding:12px 20px;font:600 20px monospace";
    document.body.append(shortcut);
  });
  await until(90);
  await page.reload();
  assert.equal(await page.locator("#dispatch-count").innerText(), "1");
  await focus(94, "#recovery-history");
  await focus(99, "#export");
  const download = page.waitForEvent("download");
  await page.click("#export");
  const report = JSON.parse(await readFile(await (await download).path(), "utf8"));
  assert.equal(report.results[0].receipt_id, receipt);
  assert.equal(report.recovery.dispatch_attempts, 1);
  assert.equal(report.recovery.retry_blocked, true);
  assert.deepEqual(report.recovery.events, [
    "intent_recorded",
    "dispatching",
    "outcome_unknown",
    "retry_denied",
  ]);

  // Show only the recorded recovery fields, clearly labelled as a JSON excerpt.
  await until(103);
  const { policy, dispatch_attempts, retry_blocked, events } = report.recovery;
  await page.setContent(`<style>
    body{margin:0;display:grid;place-items:center;background:#f5f4fa;color:#2b263d;font:18px Arial,sans-serif}
    section{width:800px;background:white;border:1px solid #e1ddef;border-radius:22px;box-shadow:0 8px 30px #21103909}
    h1{font-size:23px;padding:0 36px}span{float:right;color:#6941c2;background:#f2eefe;font-size:15px;padding:5px 12px;border-radius:6px}
    pre{margin:0;background:#28243b;color:#f2eeff;border-radius:0 0 20px 20px;padding:24px 36px;font:24px/1.55 monospace}
    </style><section><h1>AgentOps &nbsp; / &nbsp; JSON &nbsp; / &nbsp; recovery <span>SIMULATED</span></h1><pre></pre></section>`);
  await page.locator("pre").evaluate(
    (node, fields) => {
      for (const line of JSON.stringify(fields, null, 2).split("\n")) {
        const row = document.createElement("div");
        row.textContent = line;
        node.append(row);
      }
    },
    { policy, dispatch_attempts, retry_blocked, events },
  );
  const emphasize = async (term) =>
    page.locator("pre div").evaluateAll((rows, key) => {
      for (const row of rows) row.style.background = row.textContent.includes(key) ? "#543f8c" : "";
    }, term);
  await emphasize("dispatch_attempts");
  await until(106);
  await emphasize("retry_denied");
  await until(109);
  await page.goto(pathToFileURL(input).href);
  await page.locator("#failure-summary").waitFor();
  await focus(110, '[data-page="report"]', "click");
  await focus(114, "#checklist");
  await until(duration);
} finally {
  encoder.stdin.end();
  await browser.close();
  assert.equal((await finished)[0], 0, "FFmpeg encoding failed");
}
await rename(output + ".partial.mp4", output);
