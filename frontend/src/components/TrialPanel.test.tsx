import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, ApiError } from "../lib/api";
import { I18nProvider } from "../lib/i18n";
import { LanguageSelector } from "./LanguageSelector";
import { TrialPanel } from "./TrialPanel";
import { AccessHold } from "./AccessHold";
import type { TrialStatus } from "../lib/trial";

const mocks = vi.hoisted(() => ({
  enabled: true,
  role: "owner",
  allowed: true,
  active: true,
  refresh: vi.fn(),
  status: null as TrialStatus | null,
}));
vi.mock("../lib/api", async (original) => ({
  ...(await original<typeof import("../lib/api")>()),
  api: vi.fn(),
}));
vi.mock("../lib/workspace", () => ({
  useWorkspace: () => ({
    enabled: mocks.enabled,
    workspace: {
      id: "workspace",
      enrollment_mode: "managed",
      role: mocks.role,
      active: mocks.active,
    },
    can: () => mocks.allowed,
  }),
}));
vi.mock("../lib/trial", () => ({
  useTrial: () => ({
    status: mocks.status,
    loading: false,
    error: "",
    refresh: mocks.refresh,
  }),
}));
let container: HTMLDivElement;
let root: Root;
const baseline: TrialStatus = {
  workspace_id: "workspace",
  state: "not_started",
  starts_at: null,
  ends_at: null,
  policy_version: "local-trial-v1",
  limits: {
    runs: 200,
    calls: 1000,
    tokens: 200000,
    members: 3,
    workflows: 1,
    concurrent_commands: 1,
    platform_cost_minor: 500,
  },
  usage: {
    runs: 2,
    calls: 4,
    reserved_calls: 1,
    tokens: 1400,
    reserved_tokens: 200,
    platform_cost_minor: 0,
    reserved_platform_cost_minor: 2,
  },
  can_start: true,
  can_execute: false,
  local_verification: true,
  reason: "trial_not_started",
};
async function render(held = false, onResumed = vi.fn()) {
  await act(async () => {
    root.render(
      <MemoryRouter>
        {held ? (
          <AccessHold runId="same-run-id" onResumed={onResumed} />
        ) : (
          <TrialPanel />
        )}
      </MemoryRouter>,
    );
  });
}
async function click(label: string) {
  const button = Array.from(container.querySelectorAll("button")).find(
    (item) => item.textContent === label,
  )!;
  await act(async () => button.click());
}
beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.mocked(api).mockReset();
  mocks.refresh.mockReset();
  mocks.enabled = true;
  mocks.role = "owner";
  mocks.allowed = true;
  mocks.active = true;
  mocks.status = structuredClone(baseline);
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
});
afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
  vi.unstubAllGlobals();
});

describe("local trial access UX", () => {
  it("stays hidden for the unchanged legacy console", async () => {
    mocks.enabled = false;
    await render();
    expect(container.textContent).toBe("");
    expect(api).not.toHaveBeenCalled();
  });
  it("starts a trial only through the server and explains BYOK and pending reservations", async () => {
    vi.mocked(api).mockResolvedValue({});
    await render();
    expect(container.textContent).toContain("BYOK");
    expect(container.textContent).toContain(
      "Reserved, including unresolved usage",
    );
    expect(container.textContent).toContain("does not charge cards");
    await click("Start the 14-day trial");
    expect(api).toHaveBeenCalledWith("trial/start/", {
      method: "POST",
      body: {},
    });
    expect(mocks.refresh).toHaveBeenCalledOnce();
  });
  it("omits redacted cost without treating it as zero spend", async () => {
    await render();
    expect(container.textContent).toContain("Platform model budget");
    delete mocks.status!.limits.platform_cost_minor;
    delete mocks.status!.usage.platform_cost_minor;
    delete mocks.status!.usage.reserved_platform_cost_minor;
    await render();
    expect(container.textContent).not.toContain("Platform model budget");
    expect(container.textContent).toContain("Reported tokens");
  });
  it("does not offer trial activation to a nonowner", async () => {
    mocks.role = "admin";
    await render();
    expect(container.textContent).not.toContain("Start the 14-day trial");
  });
  it("switches the trial labels and quota numbers while keeping trial state", async () => {
    await act(async () => {
      root.render(
        <I18nProvider initialLocale="en">
          <MemoryRouter>
            <LanguageSelector />
            <TrialPanel />
          </MemoryRouter>
        </I18nProvider>,
      );
    });
    expect(container.textContent).toContain("Trial and execution access");
    const select = container.querySelector("select")!;
    for (const [locale, heading, refreshLabel] of [
      ["es", "Prueba y acceso de ejecución", "Actualizar acceso de prueba"],
      ["ru", "Пробный период и доступ к выполнению", "Обновить пробный доступ"],
    ]) {
      await act(async () => {
        select.value = locale;
        select.dispatchEvent(new Event("change", { bubbles: true }));
      });
      expect(container.querySelector("h2")?.textContent).toBe(heading);
      expect(
        container
          .querySelector("button[aria-label]")
          ?.getAttribute("aria-label"),
      ).toBe(refreshLabel);
      expect(container.textContent).toContain(
        new Intl.NumberFormat(locale).format(200000),
      );
      expect(container.textContent).toContain("local-trial-v1");
    }
    expect(api).not.toHaveBeenCalled();
  });
  it("lets the server resume a pre-enrollment run without starting a trial or creating a new run", async () => {
    const onResumed = vi.fn();
    vi.mocked(api).mockResolvedValue({
      run_id: "same-run-id",
      status: "pending",
    });
    await render(true, onResumed);
    expect(container.querySelector("button")!.disabled).toBe(false);
    await click("Retry access");
    expect(api).toHaveBeenCalledExactlyOnceWith(
      "trial/runs/same-run-id/resume/",
      {
        method: "POST",
        body: {},
        headers: { "Idempotency-Key": expect.any(String) },
      },
    );
    expect(onResumed).toHaveBeenCalledOnce();
    expect(mocks.refresh).toHaveBeenCalledOnce();
    expect(container.textContent).toContain("Resume queued");
  });
  it("keeps an expired managed run on hold when the server rejects access", async () => {
    mocks.status!.can_start = false;
    mocks.status!.state = "expired";
    const onResumed = vi.fn();
    vi.mocked(api).mockRejectedValue(
      new ApiError(409, "trial expired", { code: "trial_expired" }),
    );
    await render(true, onResumed);
    await click("Retry access");
    expect(api).toHaveBeenCalledOnce();
    expect(vi.mocked(api).mock.calls[0][0]).toBe(
      "trial/runs/same-run-id/resume/",
    );
    expect(container.querySelector('[role="alert"]')?.textContent).toContain(
      "The 14-day trial has ended",
    );
    expect(container.textContent).toContain("same run");
    expect(onResumed).not.toHaveBeenCalled();
    expect(mocks.refresh).not.toHaveBeenCalled();
  });
  it.each(["closed", "revoked"])(
    "does not offer a resume from a %s workspace context",
    async (condition) => {
      if (condition === "closed") mocks.active = false;
      else mocks.allowed = false;
      await render(true);
      const button = container.querySelector("button")!;
      expect(button.disabled).toBe(true);
      await act(async () => button.click());
      expect(api).not.toHaveBeenCalled();
    },
  );
  it("retries an uncertain resume with the same run and idempotency key", async () => {
    mocks.status!.can_execute = true;
    mocks.status!.can_start = false;
    const onResumed = vi.fn();
    vi.mocked(api)
      .mockRejectedValueOnce(new ApiError(0, "Network unavailable"))
      .mockResolvedValueOnce({ run_id: "same-run-id", status: "pending" });
    await render(true, onResumed);
    await click("Resume this run");
    await click("Retry the same request");
    expect(vi.mocked(api).mock.calls[0][0]).toBe(
      "trial/runs/same-run-id/resume/",
    );
    expect(vi.mocked(api).mock.calls[0][1]?.headers?.["Idempotency-Key"]).toBe(
      vi.mocked(api).mock.calls[1][1]?.headers?.["Idempotency-Key"],
    );
    expect(onResumed).toHaveBeenCalledOnce();
  });
});
