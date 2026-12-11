import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, ApiError } from "../lib/api";
import { I18nProvider, useI18n, type Locale } from "../lib/i18n";
import LocalAccount from "./LocalAccount";

const mocks = vi.hoisted(() => ({
  session: { authenticated: false, local_saas: { enabled: true } },
  refresh: vi.fn(),
  refreshWorkspaces: vi.fn(),
}));
vi.mock("../lib/api", async (original) => ({
  ...(await original<typeof import("../lib/api")>()),
  api: vi.fn(),
}));
vi.mock("../lib/session", () => ({
  useSession: () => ({ session: mocks.session, refresh: mocks.refresh }),
}));
vi.mock("../lib/workspace", () => ({
  useWorkspace: () => ({ refresh: mocks.refreshWorkspaces }),
}));
let container: HTMLDivElement;
let root: Root;
let setLocale: (locale: Locale) => void;

function LocaleControl() {
  setLocale = useI18n().setLocale;
  return null;
}

async function render(
  mode: Parameters<typeof LocalAccount>[0]["mode"],
  path = "/account/register",
) {
  await act(async () => {
    root.render(
      <I18nProvider initialLocale="es">
        <LocaleControl />
        <MemoryRouter initialEntries={[path]}>
          <LocalAccount mode={mode} />
        </MemoryRouter>
      </I18nProvider>,
    );
  });
}
async function fill(index: number, value: string) {
  const input = container.querySelectorAll("input")[index];
  await act(async () => {
    Object.getOwnPropertyDescriptor(
      HTMLInputElement.prototype,
      "value",
    )!.set!.call(input, value);
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
}
async function submit() {
  await act(async () =>
    container
      .querySelector("form")!
      .dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })),
  );
}
beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.mocked(api).mockReset();
  mocks.refresh.mockReset();
  mocks.refreshWorkspaces.mockReset();
  mocks.session.authenticated = false;
  mocks.session.local_saas.enabled = true;
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
});
afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
  localStorage.removeItem("agentops.locale");
  document.cookie = "agentops_locale=; Path=/console; Max-Age=0";
  vi.unstubAllGlobals();
});

describe("local account onboarding", () => {
  it("does not expose self-service forms when the server capability is off", async () => {
    mocks.session.local_saas.enabled = false;
    await render("register");
    expect(container.textContent).toBe("");
    expect(api).not.toHaveBeenCalled();
  });
  it("submits registration without storing credentials and gives the same local-outbox message", async () => {
    vi.mocked(api).mockResolvedValue({
      accepted: true,
      delivery: "local_outbox",
    });
    await render("register");
    await fill(0, "equipo-local");
    await fill(1, "equipo@example.invalid");
    await fill(2, "Equipo local");
    await fill(3, "Private-test-password-749!");
    await submit();
    expect(api).toHaveBeenCalledWith("accounts/register/", {
      method: "POST",
      body: {
        username: "equipo-local",
        email: "equipo@example.invalid",
        workspace_name: "Equipo local",
        password: "Private-test-password-749!",
      },
    });
    expect(
      container.querySelector<HTMLInputElement>('input[type="password"]')!
        .value,
    ).toBe("");
    expect(container.querySelector('[role="status"]')?.textContent).toContain(
      "No se envió ningún correo",
    );
    expect(container.textContent).toContain(
      "no demuestra la propiedad del buzón",
    );
    expect(Object.keys(localStorage)).toEqual([]);
    expect(Object.keys(sessionStorage)).toEqual([]);
  });
  it("sends verification only in a protected request body and clears the token", async () => {
    vi.mocked(api).mockResolvedValue({ verified: true });
    await render("verify", "/account/verify#token=one-time-local-token");
    expect(container.querySelector("input")!.value).toBe(
      "one-time-local-token",
    );
    await submit();
    expect(api).toHaveBeenCalledWith("accounts/verify/", {
      method: "POST",
      body: { token: "one-time-local-token" },
    });
    expect(container.querySelector("input")!.value).toBe("");
    expect(mocks.refresh).toHaveBeenCalledOnce();
  });
  it("clears a rejected reset password without publishing a token or password", async () => {
    vi.mocked(api).mockRejectedValue(
      new ApiError(400, "Invalid or expired token"),
    );
    await render("reset-confirm");
    await fill(0, "expired-local-token");
    await fill(1, "Private-test-password-749!");
    await submit();
    expect(
      container.querySelector<HTMLInputElement>('input[type="password"]')!
        .value,
    ).toBe("");
    expect(container.querySelector('[role="alert"]')?.textContent).toContain(
      "El token no es válido",
    );
    expect(container.textContent).not.toContain("Private-test-password-749!");
  });
  it("updates open forms and errors when the language changes without discarding inputs", async () => {
    vi.mocked(api).mockRejectedValue(
      new ApiError(400, "Invalid or expired token"),
    );
    await render("reset-confirm");
    await fill(0, "same-local-token");
    await fill(1, "Private-test-password-749!");
    await act(async () => setLocale("en"));
    expect(container.querySelector("h1")?.textContent).toBe(
      "Choose a new password",
    );
    expect(container.querySelector("input")?.value).toBe("same-local-token");
    expect(
      container.querySelector<HTMLInputElement>('input[type="password"]')
        ?.value,
    ).toBe("Private-test-password-749!");

    await submit();
    expect(container.querySelector('[role="alert"]')?.textContent).toContain(
      "The token is invalid, expired or already used.",
    );
    await act(async () => setLocale("ru"));
    expect(container.querySelector("h1")?.textContent).toBe(
      "Задать новый пароль",
    );
    expect(container.querySelector('[role="alert"]')?.textContent).toContain(
      "Токен недействителен, просрочен или уже использован.",
    );
  });
  it("requires sign-in before accepting an invitation", async () => {
    await render("invitation");
    expect(container.querySelector("form")).toBeNull();
    expect(api).not.toHaveBeenCalled();
    expect(container.textContent).toContain("Primero inicia sesión");
  });
  it("switches to the explicitly accepted workspace without changing the actor", async () => {
    mocks.session.authenticated = true;
    vi.mocked(api).mockResolvedValue({
      accepted: true,
      workspace_id: "11111111-2222-4333-8444-555555555555",
    });
    await render("invitation");
    await fill(0, "invite-token");
    await submit();
    expect(mocks.refreshWorkspaces).toHaveBeenCalledWith(
      "11111111-2222-4333-8444-555555555555",
    );
    expect(mocks.refresh).not.toHaveBeenCalled();
  });
});
