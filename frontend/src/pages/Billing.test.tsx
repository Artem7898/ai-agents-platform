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
