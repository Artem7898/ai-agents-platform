import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { LanguageSelector } from "../components/LanguageSelector";
import { api } from "../lib/api";
import { I18nProvider } from "../lib/i18n";
import Billing from "./Billing";

const mocks = vi.hoisted(() => ({
  workspace: null as { owner_id: number } | null,
  canRead: true,
  canAttest: true,
}));

vi.mock("../lib/api", async (original) => ({
  ...(await original<typeof import("../lib/api")>()),
  api: vi.fn(),
}));
vi.mock("../lib/session", () => ({
  useSession: () => ({
    session: {
      user: { id: 1, is_staff: true },
      billing: {
        enabled: true,
        mode: "test",
        can_attest_payments: mocks.canAttest,
      },
    },
  }),
}));
vi.mock("../lib/workspace", () => ({
  useWorkspace: () => ({
    workspace: mocks.workspace,
    can: () => mocks.canRead,
  }),
}));
vi.mock("../components/TrialPanel", () => ({ TrialPanel: () => null }));

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.mocked(api).mockReset().mockResolvedValue({ count: 0, results: [] });
  mocks.workspace = null;
  mocks.canRead = true;
  mocks.canAttest = true;
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
});

afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

async function render() {
  await act(async () => root.render(<Billing />));
}

it("shows payment attestation only in an authorized platform context", async () => {
  await render();
  expect(container.textContent).toContain("Record a verified payment");

  mocks.workspace = { owner_id: 2 };
  await render();
  expect(container.textContent).not.toContain("Record a verified payment");
  expect(container.textContent).toContain("Choose a plan");

  mocks.workspace = null;
  mocks.canAttest = false;
  await render();
  expect(container.textContent).not.toContain("Record a verified payment");
});

it("does not request billing data for a role without billing read access", async () => {
  mocks.workspace = { owner_id: 2 };
  mocks.canRead = false;
  await render();
  expect(container.textContent).toContain("Billing access required");
  expect(api).not.toHaveBeenCalled();
});

it("switches billing labels, dates and currency on existing records", async () => {
  const issuedAt = "2025-11-28T01:00:00Z";
  vi.mocked(api).mockImplementation(async (path) =>
    path.startsWith("billing-invoices/")
      ? {
          count: 1,
          results: [
            {
              id: "abcdef12-3456-7890-abcd-ef1234567890",
              issued_at: issuedAt,
              kind: "base",
              status: "paid",
              amount_minor: 123456,
              currency: "USD",
            },
          ],
        }
      : { count: 0, results: [] },
  );
  await act(async () => {
    root.render(
      <I18nProvider initialLocale="en">
        <LanguageSelector />
        <Billing />
      </I18nProvider>,
    );
  });
  expect(container.querySelector("h2")?.textContent).toBe(
    "Subscription & billing",
  );
  const select = container.querySelector("select")!;
  for (const [locale, heading, paid] of [
    ["es", "Suscripción y facturación", "Pagado"],
    ["ru", "Подписка и расчёты", "Оплачено"],
  ]) {
    await act(async () => {
      select.value = locale;
      select.dispatchEvent(new Event("change", { bubbles: true }));
    });
    expect(container.querySelector("h2")?.textContent).toBe(heading);
    expect(container.querySelector(".badge-paid")?.textContent).toBe(paid);
    expect(container.textContent).toContain("abcdef12");
    expect(container.textContent).toContain(
      new Intl.DateTimeFormat(locale, {
        dateStyle: "medium",
        timeStyle: "medium",
        timeZone: "UTC",
      }).format(new Date(issuedAt)),
    );
    expect(container.textContent).toContain(
      new Intl.NumberFormat(locale, {
        style: "currency",
        currency: "USD",
      }).format(1234.56),
    );
  }
  expect(api).toHaveBeenCalledTimes(5);
});

it("renders equal invoice instants identically and distinguishes different times in UTC", async () => {
  const issuedAt = [
    "2026-12-15T09:00:00+09:00",
    "2026-12-15T00:00:00Z",
    "2026-12-15T09:00:01+09:00",
  ];
  vi.mocked(api).mockImplementation(async (path) =>
    path.startsWith("billing-invoices/")
      ? {
          count: issuedAt.length,
          results: issuedAt.map((value, index) => ({
            id: `invoice-${index}`,
            issued_at: value,
            kind: "base",
            status: "paid",
            amount_minor: 100,
            currency: "USD",
          })),
        }
      : { count: 0, results: [] },
  );
  await act(async () => {
    root.render(
      <I18nProvider initialLocale="en">
        <Billing />
      </I18nProvider>,
    );
  });

  const formatter = new Intl.DateTimeFormat("en", {
    dateStyle: "medium",
    timeStyle: "medium",
    timeZone: "UTC",
  });
  const same = formatter.format(Date.UTC(2026, 11, 15, 0, 0, 0));
  const later = formatter.format(Date.UTC(2026, 11, 15, 0, 0, 1));
  expect(container.textContent).toContain("Issued · UTC");
  expect(
    Array.from(
      container.querySelectorAll("tbody time"),
      (time) => time.textContent,
    ),
  ).toEqual([same, same, later]);
  expect(same).not.toBe(later);
});

async function renderFundedPeriod(offset = -1000) {
  const end = "2026-12-15T22:20:00Z";
  const rows: Record<string, unknown[]> = {
    "billing-plans": [
      {
        id: "p",
        version: "1",
        code: "p",
        name: "Synthetic",
        currency: "USD",
        price_minor: 1000,
        overage_per_million_tokens_minor: 1,
        overage_per_request_minor: 1,
        included_tokens: 100,
        included_requests: 10,
        enabled: true,
      },
    ],
    "billing-subscriptions": [
      {
        id: "s",
        mode: "test",
        owner: 1,
        status: "active",
        plan: "p",
        cancel_at_period_end: false,
        next_overage_limit_minor: 200,
      },
    ],
    "billing-periods": [
      {
        id: "1",
        subscription: "s",
        plan: "p",
        starts_at: "2026-11-15T22:20:00Z",
        ends_at: end,
        paid_at: "2026-11-15T22:20:00Z",
        closed_at: null,
        overage_limit_minor: 500,
        used_tokens: 1,
        reserved_tokens: 0,
        used_calls: 1,
        reserved_calls: 0,
        invoices: [],
      },
    ],
  };
  vi.mocked(api)
    .mockReset()
    .mockImplementation(async (path) => {
      const results = rows[path.split("/")[0]] ?? [];
      return { count: results.length, results };
    });
  vi.spyOn(Date, "now").mockReturnValue(Date.parse(end) + offset);
  await render();
}

it("uses the UTC day, even near midnight", async () => {
  await renderFundedPeriod();
  expect(container.textContent).toContain("Funded through Dec 15, 2026 (UTC)");
});
it("excludes a period at the exact end instant", async () => {
  await renderFundedPeriod(0);
  expect(container.textContent).toContain(
    "No funded period is currently available",
  );
});
it("keeps the hundredths correctly aligned for a single fractional digit", async () => {
  await renderFundedPeriod();
  const button = Array.from(container.querySelectorAll("button")).find((b) =>
    b.textContent?.includes("Set future limit"),
  )!;
  await act(async () => button.click());
  const input = document.querySelector<HTMLInputElement>(
    'input[type="number"]',
  )!;
  await act(async () => {
    Object.getOwnPropertyDescriptor(
      HTMLInputElement.prototype,
      "value",
    )!.set!.call(input, "12.5");
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
  await act(async () => {
    input
      .closest("form")!
      .dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
  });
  const req = vi
    .mocked(api)
    .mock.calls.find(([path]) => path.includes("set-overage-limit"));
  expect(req?.[1]?.body).toEqual({ overage_limit_minor: 1250 });
});
it("marks localized content with the correct language", async () => {
  const previous = document.documentElement.lang;
  try {
    await act(async () =>
      root.render(
        <I18nProvider initialLocale="ru">
          <span>Тест</span>
        </I18nProvider>,
      ),
    );
    expect(document.documentElement.lang).toEqual("ru");
  } finally {
    document.documentElement.lang = previous;
  }
});
