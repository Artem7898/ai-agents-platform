import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { I18nProvider, type Locale } from "../lib/i18n";
import { useSession } from "../lib/session";
import type { BuildInfo, Session } from "../lib/types";
import Settings from "./Settings";

vi.mock("../lib/session", () => ({ useSession: vi.fn() }));

const build = {
  git_sha: "0123456789abcdef0123456789abcdef01234567",
  version: "1.2.3",
  deployed_at: "2026-12-11T00:30:00Z",
};
let container: HTMLDivElement;
let root: Root;

async function render(locale: Locale, buildInfo?: BuildInfo) {
  const session: Session = {
    authenticated: true,
    csrf_token: "",
    user: {
      id: 1,
      username: "operator",
      first_name: "",
      last_name: "",
      is_staff: false,
    },
    environment: "production",
    timezone: "UTC",
    build_info: buildInfo,
    billing: { enabled: false, mode: "test" },
    capabilities: { knowledge_search_configured: false },
  };
  vi.mocked(useSession).mockReturnValue({
    session,
    loading: false,
    error: "",
    refresh: vi.fn(),
    login: vi.fn(),
    logout: vi.fn(),
  });
  await act(async () => {
    root.render(
      <I18nProvider initialLocale={locale}>
        <MemoryRouter>
          <Settings />
        </MemoryRouter>
      </I18nProvider>,
    );
  });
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
  ["en", "Build information", "Build version", "Git SHA", "Deployment date"],
  [
    "es",
    "Información de la compilación",
    "Versión de la compilación",
    "SHA de Git",
    "Fecha de despliegue",
  ],
  ["ru", "Сведения о сборке", "Версия сборки", "SHA Git", "Дата развёртывания"],
] as const)(
  "shows build metadata in %s",
  async (locale, title, version, sha, date) => {
    await render(locale, build);

    const heading = Array.from(container.querySelectorAll("h2")).find(
      (element) => element.textContent === title,
    );
    const card = heading!.parentElement!.parentElement!;
    expect(
      Array.from(card.querySelectorAll("dt"), (term) => term.textContent),
    ).toEqual([version, sha, date]);
    expect(card.textContent).toContain(build.version);
    expect(card.querySelector("code")?.textContent).toBe(build.git_sha);
    const time = card.querySelector("time");
    expect(time?.getAttribute("datetime")).toBe(build.deployed_at);
    expect(time?.textContent).toBe(
      new Intl.DateTimeFormat(locale, {
        dateStyle: "medium",
        timeZone: "UTC",
      }).format(new Date(build.deployed_at)),
    );
  },
);

it("shows localized unavailable values when the session has no build metadata", async () => {
  await render("ru");

  const heading = Array.from(container.querySelectorAll("h2")).find(
    (element) => element.textContent === "Сведения о сборке",
  );
  const card = heading!.parentElement!.parentElement!;
  expect(
    Array.from(card.querySelectorAll("dd"), (term) => term.textContent),
  ).toEqual(["Недоступно", "Недоступно", "Недоступно"]);
  expect(card.querySelector("time, code")).toBeNull();
});
