import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { api } from "../lib/api";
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
