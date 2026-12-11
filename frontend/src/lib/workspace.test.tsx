import { act, useState } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, setWorkspaceId } from "./api";
import { I18nProvider } from "./i18n";
import {
  WorkspaceProvider,
  WorkspaceSelector,
  useWorkspace,
  type Workspace,
} from "./workspace";

const mocks = vi.hoisted(() => ({ enabled: true }));
vi.mock("./api", async (original) => ({
  ...(await original<typeof import("./api")>()),
  api: vi.fn(),
}));
vi.mock("./session", () => ({
  useSession: () => ({
    session: { local_saas: { enabled: mocks.enabled }, user: { id: 7 } },
  }),
}));
const own: Workspace = {
  id: "11111111-2222-4333-8444-555555555555",
  name: "Propio",
  owner_id: 7,
  role: "owner",
  active: true,
  enrollment_mode: "managed",
  enrolled_at: null,
  created_at: "2026-12-10",
  capabilities: ["definitions_manage"],
};
const team: Workspace = {
  ...own,
  id: "22222222-2222-4333-8444-555555555555",
  name: "Equipo",
  owner_id: 12,
  role: "operator",
  capabilities: ["runs_read"],
};
let container: HTMLDivElement;
let root: Root;
function ScopedChild() {
  const { workspace, can } = useWorkspace();
  const [draft, setDraft] = useState("");
  return (
    <>
      <WorkspaceSelector />
      <span data-scope>{workspace?.name ?? "legacy"}</span>
      <button disabled={!can("definitions_manage")}>Manage definitions</button>
      <input
        aria-label="Unsaved draft"
        value={draft}
        onChange={(event) => setDraft(event.target.value)}
      />
    </>
  );
}
async function render(initialLocale: "en" | "es" = "en") {
  await act(async () =>
    root.render(
      <I18nProvider initialLocale={initialLocale}>
        <WorkspaceProvider>
          <ScopedChild />
        </WorkspaceProvider>
      </I18nProvider>,
    ),
  );
}
beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  mocks.enabled = true;
  vi.mocked(api).mockReset();
  setWorkspaceId("");
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
});
afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
  setWorkspaceId("");
  vi.unstubAllGlobals();
});

describe("explicit workspace context", () => {
  it("preserves the default legacy console without onboarding requests", async () => {
    mocks.enabled = false;
    await render();
    expect(api).not.toHaveBeenCalled();
    expect(container.querySelector("[data-scope]")?.textContent).toBe("legacy");
    expect(container.querySelector("button")!.disabled).toBe(false);
  });
  it("selects the actor's own workspace and clears an unsaved draft when switching to an assigned team", async () => {
    vi.mocked(api).mockResolvedValue({ results: [team, own] });
    await render();
    expect(container.querySelector("[data-scope]")?.textContent).toBe("Propio");
    const input = container.querySelector("input")!;
    await act(async () => {
      Object.getOwnPropertyDescriptor(
        HTMLInputElement.prototype,
        "value",
      )!.set!.call(input, "private draft");
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });
    expect(input.value).toBe("private draft");
    await act(async () => {
      const select = container.querySelector("select")!;
      select.value = team.id;
      select.dispatchEvent(new Event("change", { bubbles: true }));
    });
    expect(container.querySelector("[data-scope]")?.textContent).toBe("Equipo");
    expect(container.querySelector("input")!.value).toBe("");
    expect(container.querySelector("button")!.disabled).toBe(true);
  });
  it("does not mount resource views when membership discovery fails", async () => {
    vi.mocked(api).mockRejectedValue(new Error("Membership unavailable"));
    await render("es");
    expect(container.querySelector("[data-scope]")).toBeNull();
    expect(container.textContent).toContain(
      "No se pudo completar la solicitud",
    );
    expect(container.textContent).toContain("Reintentar acceso al espacio");
  });
});
