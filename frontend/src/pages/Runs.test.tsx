import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { api } from "../lib/api";
import { I18nProvider, type Locale } from "../lib/i18n";
import { NewRunProvider } from "../lib/run-dialog";
import Runs from "./Runs";

vi.mock("../lib/api", async (original) => ({
  ...(await original<typeof import("../lib/api")>()),
  api: vi.fn(),
}));

const run = {
  id: "run-1",
  workflow: "workflow-1",
  workflow_name: "Support workflow",
  status: "failed",
  input_data: {},
  output_data: null,
  created_at: "2026-12-11T10:00:00Z",
  updated_at: "2026-12-11T10:00:02Z",
};
const timeout = {
  node_id: "save_ticket",
  error_code: "tool_timeout",
  tool_name: "save_ticket_classification",
  duration_ms: 1250,
  error: "Compatibility message",
  arguments: { text: "Private ticket text" },
};

let container: HTMLDivElement;
let root: Root;

async function render(locale: Locale, ...payloads: Record<string, unknown>[]) {
  vi.mocked(api).mockImplementation(async (path) => {
    if (path === `runs/${run.id}/`) return run as never;
    if (path === `runs/${run.id}/events/?after=0&limit=100`)
      return {
        status: run.status,
        events: payloads.map((payload, index) => ({
          id: `event-${index}`,
          sequence: index + 1,
          type: "node_failed",
          payload,
          timestamp: run.updated_at,
        })),
        next_after: payloads.length,
        has_more: false,
      } as never;
    if (path.startsWith("llm-calls/?"))
      return { count: 0, results: [], next: null, previous: null } as never;
    throw new Error(`Unexpected API path ${path}`);
  });
  await act(async () => {
    root.render(
      <I18nProvider initialLocale={locale}>
        <MemoryRouter initialEntries={[`/runs/${run.id}`]}>
          <NewRunProvider>
            <Routes>
              <Route path="/runs/:id" element={<Runs />} />
            </Routes>
          </NewRunProvider>
        </MemoryRouter>
      </I18nProvider>,
    );
  });
  return container.querySelectorAll(".runs-timeline > li");
}

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
});

afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
  vi.unstubAllGlobals();
});

it.each([
  ["en", "Tool save_ticket_classification timed out after 1,250 ms.", "Node"],
  [
    "es",
    "La herramienta save_ticket_classification agotó el tiempo de espera tras 1250 ms.",
    "Nodo",
  ],
  [
    "ru",
    "Время ожидания инструмента save_ticket_classification истекло через 1 250 мс.",
    "Узел",
  ],
] as const)(
  "shows a payload-free tool timeout in %s",
  async (locale, reason, nodeLabel) => {
    const [event] = await render(locale, timeout);

    expect(event.textContent?.replace(/\s+/g, " ")).toContain(reason);
    expect(event.textContent).toContain(`${nodeLabel} save_ticket`);
    expect(event.querySelector("details, pre")).toBeNull();
    expect(container.textContent).not.toContain("Compatibility message");
    expect(container.textContent).not.toContain("Private ticket text");
  },
);

it("keeps older event details and safely displays incomplete timeout diagnostics", async () => {
  const [legacy, incomplete] = await render(
    "en",
    { error: "Legacy node diagnostic" },
    { ...timeout, duration_ms: "unknown", tool_name: "<raw tool content>" },
  );

  expect(legacy.querySelector("details pre")?.textContent).toContain(
    "Legacy node diagnostic",
  );
  expect(incomplete.textContent).toContain("The tool timed out.");
  expect(incomplete.textContent).not.toContain("raw tool content");
  expect(incomplete.querySelector("pre")).toBeNull();
});
