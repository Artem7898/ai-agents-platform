import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { api, ApiError } from "./api";
import { I18nProvider } from "./i18n";
import { NewRunProvider, useNewRun } from "./run-dialog";

const trial = vi.hoisted(() => ({
  status: {
    can_execute: true,
    state: "active",
    limits: { runs: 200 },
    usage: { runs: 199 },
  },
  refresh: vi.fn(),
}));
vi.mock("./workspace", () => ({
  useWorkspace: () => ({
    workspace: { active: true, enrollment_mode: "managed" },
    can: () => true,
  }),
}));
vi.mock("./trial", () => ({
  useTrial: () => trial,
}));
vi.mock("./api", async (original) => ({
  ...(await original<typeof import("./api")>()),
  api: vi.fn(),
}));

function Trigger() {
  const { open, canStart, limitMessage } = useNewRun();
  return (
    <button
      disabled={!canStart}
      title={limitMessage}
      onClick={() => open("demo")}
    >
      New run
    </button>
  );
}

let root: Root;
let container: HTMLDivElement;
beforeEach(() => {
  trial.status.state = "active";
  trial.refresh.mockReset();
  vi.mocked(api)
    .mockReset()
    .mockResolvedValue({
      results: [{ id: "demo", name: "Sample", version: 1 }],
    });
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

async function render(used: number) {
  trial.status.usage.runs = used;
  await act(async () =>
    root.render(
      <I18nProvider initialLocale="en">
        <MemoryRouter>
          <NewRunProvider>
            <Trigger />
          </NewRunProvider>
        </MemoryRouter>
      </I18nProvider>,
    ),
  );
  return container.querySelector("button")!;
}
function submitButton() {
  return document.querySelector<HTMLButtonElement>('button[type="submit"]')!;
}
it.each([199, 200, 201])(
  "checks the managed trial at %i/200 runs",
  async (count) => {
    const trigger = await render(count);
    expect(trigger.disabled).toBe(count >= 200);
    await act(async () => trigger.click());
    if (count < 200) {
      expect(submitButton().disabled).toBe(false);
    } else {
      expect(trigger.title).toContain("run limit");
      expect(api).not.toHaveBeenCalled();
      expect(submitButton()).toBeNull();
    }
  },
);

it("blocks an already open form when the last slot is taken", async () => {
  const trigger = await render(199);
  await act(async () => trigger.click());
  await render(200);
  expect(submitButton().disabled).toBe(true);
  await act(async () => {
    submitButton().form!.dispatchEvent(
      new Event("submit", { bubbles: true, cancelable: true }),
    );
  });
  expect(api).toHaveBeenCalledTimes(1);
  expect(document.body.textContent).toContain("run limit");
});

it("can retrieve the last admitted run using its original key after response loss", async () => {
  const trigger = await render(199);
  await act(async () => trigger.click());
  vi.mocked(api)
    .mockRejectedValueOnce(new ApiError(0, "Interrupted"))
    .mockResolvedValueOnce({ run_id: "final", status: "pending" });
  await act(async () => submitButton().click());
  await render(200);
  expect(trigger.disabled).toBe(true);
  expect(submitButton().textContent).toContain("Retry request");
  await act(async () => submitButton().click());
  const sends = vi
    .mocked(api)
    .mock.calls.filter(([path]) => path === "execute/");
  expect(sends).toHaveLength(2);
  expect(sends[0][1]?.headers?.["Idempotency-Key"]).toBeTruthy();
  expect(sends[1]).toEqual(sends[0]);
  expect(trial.refresh).toHaveBeenCalledOnce();
});

it("does not apply historical trial usage to paid access", async () => {
  trial.status.state = "paid";
  const trigger = await render(200);
  await act(async () => trigger.click());
  expect(submitButton().disabled).toBe(false);
});
