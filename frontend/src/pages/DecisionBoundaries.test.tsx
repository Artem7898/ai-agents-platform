import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../lib/api";
import Billing from "./Billing";
import Triage from "./Triage";
import { validateDraft } from "./Workflows";

vi.mock("../lib/api", async (original) => ({
  ...(await original<typeof import("../lib/api")>()),
  api: vi.fn(),
}));
vi.mock("../lib/session", () => ({
  useSession: () => ({
    session: {
      user: { id: 7 },
      billing: { enabled: true, mode: "test", can_attest_payments: false },
    },
  }),
}));
vi.mock("../lib/workspace", () => ({
  useWorkspace: () => ({ workspace: null, can: () => true }),
}));
vi.mock("../components/TrialPanel", () => ({ TrialPanel: () => null }));

type Draft = Parameters<typeof validateDraft>[0];

function flow(id = "extract", schema = "invoice", version = 1): Draft {
  return {
    name: "Review synthetic invoices",
    version: 1,
    nodes: [
      {
        id,
        kind: "llm_call",
        config: {},
        agent_id: "00000007-0000-4000-8000-000000000007",
        output_schema: { id: schema, version },
      },
    ],
    edges: [],
    limits: {},
    output_node_id: id,
  };
}

describe("Workflow editor boundaries", () => {
  it("V01 accepts a 128-character node ID and rejects an empty or longer ID", () => {
    expect(validateDraft(flow("a".repeat(128)))).toBeNull();
    for (const length of [0, 129])
      expect(validateDraft(flow("a".repeat(length)))).toMatch(/unique ID/);
  });
  it("V02 accepts 1 and 64 characters for a schema ID but rejects 65", () => {
    for (const length of [1, 64])
      expect(validateDraft(flow("extract", "a".repeat(length)))).toBeNull();
    expect(validateDraft(flow("extract", "a".repeat(65)))).toMatch(
      /registered schema/,
    );
  });
  it("V03 supports both endpoints of the allowed schema version range", () => {
    for (const version of [1, 1000000])
      expect(validateDraft(flow("read", "invoice", version))).toBeNull();
    for (const version of [0, 1000001])
      expect(validateDraft(flow("read", "invoice", version))).toMatch(
        /registered schema/,
      );
  });
  it("V04 accepts a two-node graph when the final incoming edge clears", () => {
    const graph = flow();
    graph.nodes.push({ id: "review", kind: "hitl_approval", config: {} });
    graph.edges.push({ source: "extract", target: "review" });
    graph.output_node_id = "review";
    expect(validateDraft(graph)).toBeNull();
  });
  it("V05 permits exact minimum budgets including zero tool calls and repairs", () => {
    const graph = flow();
    for (const [key, minimum] of Object.entries({
      max_tool_calls: 0,
      max_tool_repairs: 0,
      max_output_repairs: 0,
      max_steps: 1,
      max_tokens: 1,
      max_output_tokens: 1,
    })) {
      graph.limits = { [key]: minimum };
      expect(validateDraft(graph), key).toBeNull();
      graph.limits = { [key]: minimum - 1 };
      expect(validateDraft(graph), key).toMatch(/out of range/);
    }
  });
});

const writes = () =>
  vi
    .mocked(api)
    .mock.calls.filter(([, options]) => options?.method === "POST")
    .map(([path, options]) => ({ path, body: options?.body }));
let container: HTMLDivElement;
let root: Root;

async function input(
  field: HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement,
  value: string,
) {
  await act(async () => {
    Object.getOwnPropertyDescriptor(
      Object.getPrototypeOf(field),
      "value",
    )!.set!.call(field, value);
    field.dispatchEvent(
      new Event(field instanceof HTMLSelectElement ? "change" : "input", {
        bubbles: true,
      }),
    );
  });
}

async function submit(field: HTMLElement) {
  await act(async () => {
    field.closest("form")!.requestSubmit();
  });
}

describe("Synthetic console actions", () => {
  beforeEach(() => {
    vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
    vi.stubGlobal(
      "fetch",
      vi.fn(() => {
        throw new Error("No network permitted");
      }),
    );
    vi.mocked(api).mockReset();
    container = document.createElement("div");
    document.body.append(container);
    root = createRoot(container);
  });
  afterEach(async () => {
    await act(async () => root.unmount());
    container.remove();
    const attempts = vi.mocked(fetch).mock.calls.length;
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    expect(attempts).toBe(0);
  });

  const start = "2026-12-15T09:00:00+09:00";
  const end = "2027-01-15T00:00:00Z";
  const instant = Date.parse("2026-12-15T00:00:00Z");
  const capPath = "billing-subscriptions/s/set-overage-limit/";

  async function renderPeriod(
    now = instant + 1,
    paid = true,
    currency = "USD",
  ) {
    const data: Record<string, unknown[]> = {
      "billing-plans": [
        {
          id: "p",
          code: "demo",
          version: "1",
          name: "Synthetic",
          currency,
          price_minor: 1500,
          overage_per_million_tokens_minor: 5,
          overage_per_request_minor: 1,
          included_tokens: 300,
          included_requests: 30,
          enabled: true,
        },
      ],
      "billing-subscriptions": [
        {
          id: "s",
          owner: 7,
          mode: "test",
          plan: "p",
          status: "active",
          cancel_at_period_end: false,
          next_overage_limit_minor: 12345,
        },
      ],
      "billing-periods": [
        {
          id: "test-period",
          subscription: "s",
          plan: "p",
          starts_at: start,
          ends_at: end,
          paid_at: paid ? start : null,
          closed_at: null,
          overage_limit_minor: 250,
          used_tokens: 14,
          reserved_tokens: 0,
          used_calls: 1,
          reserved_calls: 0,
          invoices: [],
        },
      ],
    };
    vi.spyOn(Date, "now").mockReturnValue(now);
    vi.mocked(api).mockImplementation(async (path) => {
      const results = data[path.split("/")[0]] ?? [];
      return { count: results.length, results };
    });
    await act(async () => root.render(<Billing />));
    expect(writes()).toEqual([]);
  }

  async function openLimit(currency = "USD") {
    await renderPeriod(instant + 1, true, currency);
    const open = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Set future limit"),
    );
    await act(async () => open!.click());
    return document.querySelector<HTMLInputElement>('input[type="number"]')!;
  }
  it("V06 rejects one cent above the cap and accepts exactly a trillion minor units", async () => {
    const field = await openLimit();
    await input(field, "10000000000.01");
    await submit(field);
    expect(writes()).toEqual([]);
    expect(document.body.textContent).toContain(
      "outside the supported billing limit",
    );
    await input(field, "10000000000.00");
    await submit(field);
    expect(writes()).toEqual([
      { path: capPath, body: { overage_limit_minor: 1000000000000 } },
    ]);
  });
  it("V07 never calls an unpaid active period funded", async () => {
    await renderPeriod(instant + 1, false);
    expect(container.textContent).toContain(
      "No funded period is currently available",
    );
    expect(container.textContent).not.toContain("Funded through");
  });
  it.each([
    [instant - 1, false],
    [instant, true],
    [instant + 1, true],
    [Date.parse(end), false],
  ] as const)(
    "V08 honors the half-open paid interval at UTC millisecond %i",
    async (now, funded) => {
      await renderPeriod(now);
      const expected = funded
        ? "Funded through Jan 15, 2027 (UTC)"
        : "No funded period is currently available";
      expect(container.textContent).toContain(expected);
    },
  );
  it.each([
    ["USD", "123.45"],
    ["KWD", "12.345"],
    ["JPY", "12345"],
  ])(
    "V09 opens and resubmits the unchanged spending cap in %s",
    async (currency, displayed) => {
      const field = await openLimit(currency);
      expect(field.value).toBe(displayed);
      await submit(field);
      expect(writes()).toEqual([
        { path: capPath, body: { overage_limit_minor: 12345 } },
      ]);
    },
  );

  const ticket = "22222222-2222-4222-8222-222222222222";
  const confirmPath = "triage/runs/" + ticket + "/confirm/";
  async function renderDecision() {
    const run = {
      id: ticket,
      schema_version: 2,
      status: "waiting_for_approval",
      ticket_id: "SYNTHETIC",
      text: "Synthetic invoice question",
      classification: {
        category: "Facturación",
        outcome: "classify",
        reason: "Synthetic billing request",
      },
      confirmation: null,
      waiting_for_approval: true,
      created_at: start,
      updated_at: start,
      receipt: null,
    };
    vi.mocked(api).mockImplementation(async (_path, options) =>
      options?.method === "POST"
        ? { run_id: ticket, status: "queued" }
        : {
            enabled: true,
            categories: ["Facturación", "Otros"],
            results: [run],
          },
    );
    await act(async () => root.render(<Triage />));
    expect(writes()).toEqual([]);
    return container.querySelector<HTMLSelectElement>("form select")!;
  }
  it.each(["handoff", "reject"])(
    "V10 preserves an explicit %s without approving the suggested category",
    async (action) => {
      const field = await renderDecision();
      await input(field, action);
      const reason = container.querySelector(
        "form textarea",
      ) as HTMLTextAreaElement;
      await input(reason, "  Check details  ");
      expect(writes()).toEqual([]);
      await submit(reason);
      expect(writes()).toEqual([
        {
          path: confirmPath,
          body: {
            action,
            approved: false,
            category: null,
            note: "Check details",
          },
        },
      ]);
    },
  );
  it("V11 requires a non-whitespace reason for a handoff", async () => {
    const field = await renderDecision();
    await input(field, "handoff");
    const reason = container.querySelector(
      "form textarea",
    ) as HTMLTextAreaElement;
    await input(reason, "  \t\n ");
    expect(reason.checkValidity()).toBe(true);
    await submit(reason);
    expect(writes()).toEqual([]);
    expect(container.textContent).toContain(
      "Explain why you are handing off or rejecting this ticket.",
    );
  });
  it("V12 includes the original category once the operator confirms it", async () => {
    const field = await renderDecision();
    expect(field.value).toBe("confirm");
    await submit(field);
    expect(writes()).toEqual([
      {
        path: confirmPath,
        body: {
          action: "confirm",
          approved: true,
          category: "Facturación",
          note: "",
        },
      },
    ]);
  });
});
