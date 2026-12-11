import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, ApiError } from "../lib/api";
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
    expect(container.textContent).toContain("reservados");
    expect(container.textContent).toContain("no cobra tarjetas");
    await click("Activar prueba de 14 días");
    expect(api).toHaveBeenCalledWith("trial/start/", {
      method: "POST",
      body: {},
    });
    expect(mocks.refresh).toHaveBeenCalledOnce();
  });
  it("omits redacted cost without treating it as zero spend", async () => {
    await render();
    expect(container.textContent).toContain(
      "Presupuesto de modelos de la plataforma",
    );
    delete mocks.status!.limits.platform_cost_minor;
    delete mocks.status!.usage.platform_cost_minor;
    delete mocks.status!.usage.reserved_platform_cost_minor;
    await render();
    expect(container.textContent).not.toContain(
      "Presupuesto de modelos de la plataforma",
    );
    expect(container.textContent).toContain("Tokens declarados");
  });
  it("does not offer trial activation to a nonowner", async () => {
    mocks.role = "admin";
    await render();
    expect(container.textContent).not.toContain("Activar prueba de 14 días");
  });
  it("lets the server resume a pre-enrollment run without starting a trial or creating a new run", async () => {
    const onResumed = vi.fn();
    vi.mocked(api).mockResolvedValue({
      run_id: "same-run-id",
      status: "pending",
    });
    await render(true, onResumed);
    expect(container.querySelector("button")!.disabled).toBe(false);
    await click("Reintentar acceso");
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
    expect(container.textContent).toContain("Reanudación en cola");
  });
  it("keeps an expired managed run on hold when the server rejects access", async () => {
    mocks.status!.can_start = false;
    mocks.status!.state = "expired";
    const onResumed = vi.fn();
    vi.mocked(api).mockRejectedValue(
      new ApiError(409, "trial expired", { code: "trial_expired" }),
    );
    await render(true, onResumed);
    await click("Reintentar acceso");
    expect(api).toHaveBeenCalledOnce();
    expect(vi.mocked(api).mock.calls[0][0]).toBe(
      "trial/runs/same-run-id/resume/",
    );
    expect(container.querySelector('[role="alert"]')?.textContent).toContain(
      "La prueba de 14 días ha finalizado",
    );
    expect(container.textContent).toContain("misma ejecución");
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
    await click("Reanudar esta ejecución");
    await click("Reintentar la misma petición");
    expect(vi.mocked(api).mock.calls[0][0]).toBe(
      "trial/runs/same-run-id/resume/",
    );
    expect(vi.mocked(api).mock.calls[0][1]?.headers?.["Idempotency-Key"]).toBe(
      vi.mocked(api).mock.calls[1][1]?.headers?.["Idempotency-Key"],
    );
    expect(onResumed).toHaveBeenCalledOnce();
  });
});
