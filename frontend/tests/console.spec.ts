import { expect, test, type Page } from "@playwright/test";
import { env } from "node:process";

const base = env.CONSOLE_E2E_BASE_URL;
const username = env.CONSOLE_E2E_USERNAME;
const password = env.CONSOLE_E2E_PASSWORD;
if (!base || !username || !password) {
  throw new Error(
    "Run the console browser suite through the isolated Django test wrapper.",
  );
}
if (!["localhost", "127.0.0.1", "[::1]"].includes(new URL(base).hostname)) {
  throw new Error(
    "Console browser mutations are restricted to a local test server.",
  );
}
const url = (path: string) => `${base}${path}`;

async function signIn(
  page: Page,
  login = username!,
  loginPassword = password!,
) {
  await page.goto(url("/console/"));
  await page.getByLabel("Username", { exact: true }).fill(login);
  await page.getByLabel("Password", { exact: true }).fill(loginPassword);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: /dashboard/i }).first(),
  ).toBeVisible();
}

test("language selection preserves the current page and draft across the console", async ({
  page,
  context,
}) => {
  await page.goto(url("/console/"));
  await expect(page.locator("html")).toHaveAttribute("lang", "en");
  const english = page.getByRole("combobox", { name: "Language", exact: true });
  await expect(english).toHaveValue("en");
  await expect(
    page.getByRole("button", { name: "Sign in", exact: true }),
  ).toBeVisible();
  await english.selectOption({ label: "Español" });
  await expect(page.locator("html")).toHaveAttribute("lang", "es");
  await page.getByLabel("Usuario", { exact: true }).fill(username!);
  await page.getByLabel("Contraseña", { exact: true }).fill(password!);
  await page
    .getByRole("button", { name: "Iniciar sesión", exact: true })
    .click();
  await expect(
    page.getByRole("heading", { name: "Panel general", exact: true, level: 1 }),
  ).toBeVisible();

  const settings = url(
    "/console/settings?source=locale-check#settings-profile",
  );
  await page.goto(settings);
  await expect(
    page.getByRole("heading", { name: "Tu perfil", exact: true }),
  ).toBeVisible();
  const firstName = page.getByLabel("Nombre", { exact: true });
  const savedName = await firstName.inputValue();
  const draft = "Unsaved browser profile draft";
  await firstName.fill(draft);
  await page
    .getByRole("combobox", { name: "Idioma", exact: true })
    .selectOption({ label: "Русский" });
  await expect(page.locator("html")).toHaveAttribute("lang", "ru");
  await expect(page).toHaveURL(settings);
  await expect(
    page.getByRole("heading", {
      name: "Настройки пространства",
      exact: true,
      level: 1,
    }),
  ).toBeVisible();
  await expect(
    page.getByRole("heading", { name: "Ваш профиль", exact: true }),
  ).toBeVisible();
  await expect(page.getByLabel("Имя", { exact: true })).toHaveValue(draft);

  await page.getByRole("link", { name: "Агенты", exact: true }).click();
  await expect(page).toHaveURL(url("/console/agents"));
  const russian = page.getByRole("combobox", { name: "Язык", exact: true });
  await expect(russian).toHaveValue("ru");
  await page.reload();
  await expect(
    page.getByRole("heading", { name: "Ваши агенты", exact: true, level: 1 }),
  ).toBeVisible();
  await expect(russian).toHaveValue("ru");
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(russian).toBeInViewport();
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth + 1,
    ),
  ).toBe(true);

  const reopened = await context.newPage();
  await reopened.goto(settings);
  await expect(reopened.locator("html")).toHaveAttribute("lang", "ru");
  await expect(
    reopened.getByRole("combobox", { name: "Язык", exact: true }),
  ).toHaveValue("ru");
  await expect(reopened.getByLabel("Имя", { exact: true })).toHaveValue(
    savedName,
  );
  await reopened.close();
});

test("real password sign-in preserves cookie, CSRF and token API boundaries", async ({
  page,
  context,
}, testInfo) => {
  await signIn(page);
  const cookie = (await context.cookies()).find(
    (item) => item.name === "sessionid",
  );
  expect(cookie?.httpOnly).toBe(true);
  expect(
    await page.evaluate(() => document.cookie.includes("sessionid=")),
  ).toBe(false);
  const storedCredentials = await page.evaluate(() =>
    [localStorage, sessionStorage].flatMap((storage) =>
      Object.keys(storage).filter((key) =>
        /(token|password|credential)/i.test(key),
      ),
    ),
  );
  expect(storedCredentials).toEqual([]);
  const tokenApi = await context.request.get(url("/api/v1/agents/"));
  expect(tokenApi.status()).toBe(401);
  const noCsrf = await context.request.post(url("/console/api/agents/"), {
    data: { name: "Rejected CSRF request" },
  });
  expect(noCsrf.status()).toBe(403);
  if (env.CONSOLE_E2E_OTHER_AGENT_ID) {
    const other = await context.request.get(
      url(`/console/api/agents/${env.CONSOLE_E2E_OTHER_AGENT_ID}/`),
    );
    expect(other.status()).toBe(404);
  }
  const dashboard = await context.request.get(url("/console/api/dashboard/"));
  expect(dashboard.ok()).toBe(true);
  const data = await dashboard.json();
  expect(data.metrics.system_health.uptime_percent).toBeNull();
  expect(data.knowledge.documents_count).toBeNull();
  await expect(page.getByText("Run activity", { exact: true })).toBeVisible();
  await page.screenshot({
    path: testInfo.outputPath("console-desktop-1440.png"),
    fullPage: true,
    animations: "disabled",
  });
  await page.setViewportSize({ width: 1920, height: 1200 });
  await page.screenshot({
    path: testInfo.outputPath("console-desktop-1920.png"),
    fullPage: true,
    animations: "disabled",
  });
});

test("agent creation and editing persist through browser reload", async ({
  page,
}) => {
  await signIn(page);
  await page.goto(url("/console/agents"));
  await page.getByRole("button", { name: "New agent", exact: true }).click();
  const dialog = page.getByRole("dialog");
  const name = `Browser-created agent ${Date.now()}`;
  await dialog.getByLabel("Agent name", { exact: true }).fill(name);
  await dialog
    .getByRole("combobox", { name: "Exact model name", exact: true })
    .fill("gpt-4o");
  await dialog
    .getByLabel(/^System instructions/)
    .fill("Synthetic browser test. Do not call any external service.");
  await dialog.getByRole("button", { name: "Save agent", exact: true }).click();
  await expect(dialog).not.toBeVisible();
  await expect(page.getByRole("heading", { name, exact: true })).toBeVisible();
  await page.reload();
  await expect(page.getByRole("heading", { name, exact: true })).toBeVisible();
  await page.getByRole("button", { name: `Edit ${name}`, exact: true }).click();
  const revised = `${name} edited`;
  await page
    .getByRole("dialog")
    .getByLabel("Agent name", { exact: true })
    .fill(revised);
  await page
    .getByRole("dialog")
    .getByRole("button", { name: "Save agent", exact: true })
    .click();
  await expect(
    page.getByRole("heading", { name: revised, exact: true }),
  ).toBeVisible();
  await page.reload();
  await expect(
    page.getByRole("heading", { name: revised, exact: true }),
  ).toBeVisible();
});

test("an empty workspace provides honest onboarding", async ({ page }) => {
  expect(env.CONSOLE_E2E_EMPTY_USERNAME).toBeTruthy();
  await signIn(page, env.CONSOLE_E2E_EMPTY_USERNAME!);
  await expect(
    page.getByText("No reported usage yet", { exact: true }),
  ).toBeVisible();
  await expect(
    page.getByText("Your agents will appear here", { exact: true }),
  ).toBeVisible();
  await page.goto(url("/console/agents"));
  await expect(
    page.getByText("Your first agent starts here", { exact: true }),
  ).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Create agent", exact: true }),
  ).toBeVisible();
});

test("account deletion requires password confirmation and signs out the requester", async ({
  page,
}) => {
  const deletionUser = env.CONSOLE_E2E_DELETION_USERNAME;
  if (!deletionUser)
    throw new Error("The deletion test requires its own disposable user.");
  await signIn(page, deletionUser);
  await page.goto(url("/console/settings"));
  await page.getByRole("tab", { name: "Security" }).click();
  await page.getByRole("button", { name: "Request account deletion" }).click();
  const dialog = page.getByRole("dialog", { name: "Confirm account deletion" });
  const confirm = dialog.getByRole("button", {
    name: "Confirm deletion request",
  });
  await expect(confirm).toBeDisabled();
  await dialog
    .getByLabel("Current password")
    .fill("incorrect browser test password");
  await confirm.click();
  await expect(dialog.getByRole("alert")).toContainText("Check your password");
  await expect(dialog.getByLabel("Current password")).toHaveValue("");
  await dialog.getByLabel("Current password").fill(password!);
  await confirm.click();
  const receipt = page.getByRole("dialog", { name: "Deletion requested" });
  await expect(receipt.locator("code")).toHaveText(/^[0-9a-f-]{36}$/);
  await receipt.getByRole("button", { name: "Done", exact: true }).click();
  await expect(
    page.getByRole("button", { name: "Sign in", exact: true }),
  ).toBeVisible();
  const session = await page.request.get(url("/console/api/session/"));
  expect((await session.json()).authenticated).toBe(false);
});

test("a dashboard outage offers a working retry", async ({ page }) => {
  let recovering = false;
  await page.route("**/console/api/dashboard/", async (route) => {
    if (recovering) await route.continue();
    else
      await route.fulfill({
        status: 503,
        contentType: "application/json",
        body: '{"code":"temporary_test_failure"}',
      });
  });
  await signIn(page);
  await expect(
    page.getByText("Your dashboard is temporarily unavailable", {
      exact: true,
    }),
  ).toBeVisible();
  recovering = true;
  await page.getByRole("button", { name: "Try again", exact: true }).click();
  await expect(page.getByText("Run activity", { exact: true })).toBeVisible();
});

test("screens expose actual resources and honest disconnected states", async ({
  page,
}) => {
  await signIn(page);
  for (const [path, heading] of [
    ["workflows", /workflow/i],
    ["runs", /runs|traces/i],
    ["billing", /billing|subscription/i],
    ["observability", /observability/i],
    ["knowledge", /knowledge|memory/i],
    ["settings", /settings/i],
  ] as const) {
    await page.goto(url(`/console/${path}`));
    await expect(
      page.getByRole("heading", { name: heading }).first(),
    ).toBeVisible();
    await expect(page.locator("body")).not.toContainText(
      "Unexpected Application Error",
    );
  }
  await page.goto(url("/console/knowledge"));
  await expect(
    page.getByText(/not connected|not configured|not available/i).first(),
  ).toBeVisible();
});

test("workflow builder saves a real graph and rejects a cycle", async ({
  page,
  context,
}) => {
  await signIn(page);
  await page.goto(url("/console/workflows"));
  await page.getByRole("button", { name: "New workflow", exact: true }).click();
  await page
    .getByRole("dialog")
    .getByRole("button", { name: /^Condition/ })
    .click();
  const name = `Browser-created flow ${Date.now()}`;
  await page.getByLabel("Workflow name", { exact: true }).fill(name);
  const saved = page.waitForResponse(
    (response) =>
      response.url().endsWith("/console/api/workflows/") &&
      response.request().method() === "POST",
  );
  await page.getByRole("button", { name: "Save", exact: true }).click();
  const response = await saved;
  expect(response.status()).toBe(201);
  const definition = await response.json();
  await expect(
    page.getByText(/Workflow saved\. Existing runs keep/),
  ).toBeVisible();
  await page.reload();
  await expect(page.getByLabel("Workflow name", { exact: true })).toHaveValue(
    name,
  );
  const persisted = await context.request.get(
    url(`/console/api/workflows/${definition.id}/`),
  );
  expect((await persisted.json()).nodes).toHaveLength(1);
  const parallel = page.getByLabel("Max parallel nodes", { exact: true });
  await expect(parallel).toHaveValue("1");
  await parallel.selectOption("3");
  const updated = page.waitForResponse(
    (response) =>
      response.url().endsWith(`/console/api/workflows/${definition.id}/`) &&
      response.request().method() === "PATCH",
  );
  await page.getByRole("button", { name: "Save", exact: true }).click();
  const result = await updated;
  expect(result.status()).toBe(200);
  expect((await result.json()).limits).toEqual({
    ...definition.limits,
    max_parallel_nodes: 3,
  });
  await expect(
    page.getByText(/Workflow saved\. Existing runs keep/),
  ).toBeVisible();
  await page.reload();
  await expect(parallel).toHaveValue("3");
  await page
    .getByRole("button", { name: "Advanced JSON", exact: true })
    .click();
  const condition = {
    kind: "condition",
    config: { condition: { path: "input.enabled", op: "truthy" } },
  };
  await page.getByLabel("Advanced workflow JSON", { exact: true }).fill(
    JSON.stringify({
      nodes: [
        { ...condition, id: "a" },
        { ...condition, id: "b" },
      ],
      edges: [
        { source: "a", target: "b" },
        { source: "b", target: "a" },
      ],
    }),
  );
  await expect(parallel).toBeDisabled();
  await page.getByRole("button", { name: "Apply JSON", exact: true }).click();
  await expect(page.getByRole("alert")).toContainText(/acyclic/i);
});

test("workflow builder preserves parallel limits and locks read-only controls", async ({
  page,
}) => {
  await signIn(page);
  await page.goto(url("/console/workflows"));
  const parallel = page.getByLabel("Max parallel nodes", { exact: true });
  await expect(parallel.locator("option")).toHaveText([
    "1",
    "2",
    "3",
    "4",
    "5",
    "6",
    "7",
    "8",
  ]);
  await page
    .getByRole("button", { name: "Advanced JSON", exact: true })
    .click();
  const editor = page.getByLabel("Advanced workflow JSON", { exact: true });
  const next = JSON.parse(await editor.inputValue());
  next.limits.max_steps = 17;
  next.limits.max_tokens = 2100;
  await editor.fill(JSON.stringify(next));
  await expect(parallel).toBeDisabled();
  await page.getByRole("button", { name: "Apply JSON", exact: true }).click();
  await parallel.selectOption("8");
  expect(JSON.parse(await editor.inputValue()).limits).toEqual({
    ...next.limits,
    max_parallel_nodes: 8,
  });
  for (const [locale, language, label] of [
    ["Language", "Русский", "Узлов параллельно"],
    ["Язык", "Español", "Máx. nodos en paralelo"],
    ["Idioma", "English", "Max parallel nodes"],
  ]) {
    await page
      .getByRole("combobox", { name: locale, exact: true })
      .selectOption({ label: language });
    await expect(page.getByLabel(label, { exact: true })).toHaveValue("8");
  }
  // Exercise the same editor with a synthetic read-only workspace.
  await page.route("**/console/api/session/", async (route) => {
    const response = await route.fetch();
    const session = await response.json();
    await route.fulfill({
      response,
      json: { ...session, local_saas: { enabled: true } },
    });
  });
  await page.route("**/console/api/workspaces/", (route) =>
    route.fulfill({
      json: {
        results: [
          {
            id: "00000000-0000-4000-8000-000000000048",
            owner_id: 1,
            role: "operator",
            name: "Read",
            active: true,
            capabilities: ["definitions_view"],
          },
        ],
      },
    }),
  );
  await page.route("**/console/api/workflows/**", (route) =>
    route.fulfill({
      json: {
        count: 1,
        results: [
          {
            name: "Read-only sample",
            version: 1,
            id: "00000000-0000-4000-8000-000000000049",
            owner: 1,
            ...next,
          },
        ],
      },
    }),
  );
  for (const path of ["agents", "tools", "output-schemas"]) {
    await page.route("**/console/api/" + path + "/**", (route) =>
      route.fulfill({ json: { count: 0, results: [] } }),
    );
  }
  await page.reload();
  await expect(parallel).toBeVisible();
  await expect(
    page.getByRole("button", { name: "New workflow", exact: true }).first(),
  ).toBeDisabled();
  await expect(parallel).toBeDisabled();
});

test("a new workflow draft survives the initial library selection", async ({
  page,
}) => {
  await signIn(page);
  await page.route(
    url("/console/api/workflows/?limit=100"),
    async (route) => {
      await page
        .getByRole("button", { name: "New workflow", exact: true })
        .evaluate((button: HTMLButtonElement) => {
          // Click as the loaded list enters the DOM, before passive effects run.
          const library = document.querySelector(".wf-library")!;
          const observer = new MutationObserver(() => {
            if (!library.querySelector(".wf-library-item")) return;
            observer.disconnect();
            button.click();
          });
          observer.observe(library, { childList: true, subtree: true });
        });
      await route.continue();
    },
    { times: 1 },
  );
  await page.goto(url("/console/workflows"));
  await page
    .getByRole("dialog", { name: "Add a workflow node" })
    .getByRole("button", { name: /^Condition/ })
    .click();
  await expect(page.getByLabel("Workflow name", { exact: true })).toHaveValue(
    "Untitled workflow",
  );
  await expect(
    page.getByText("New definition · Unsaved changes"),
  ).toBeVisible();
});

test("workflow navigation protects an unsaved draft", async ({ page }) => {
  await signIn(page);
  await page.goto(url("/console/workflows"));
  await page
    .getByLabel("Workflow name", { exact: true })
    .fill("Unsaved browser draft");
  await page.getByRole("link", { name: "Agents", exact: true }).click();
  let dialog = page.getByRole("dialog", { name: "Discard unsaved changes?" });
  await dialog
    .getByRole("button", { name: "Keep editing", exact: true })
    .click();
  await expect(page.getByLabel("Workflow name", { exact: true })).toHaveValue(
    "Unsaved browser draft",
  );
  await page.getByRole("link", { name: "Agents", exact: true }).click();
  dialog = page.getByRole("dialog", { name: "Discard unsaved changes?" });
  await dialog
    .getByRole("button", { name: "Discard changes", exact: true })
    .click();
  await expect(page).toHaveURL(/\/console\/agents$/);
  await expect(
    page.getByRole("heading", { name: "Agents", exact: true }).first(),
  ).toBeVisible();
});

test("a harmless workflow is queued and cancelled through real commands", async ({
  page,
  context,
}) => {
  expect(env.CONSOLE_E2E_SAFE_WORKFLOW_ID).toBeTruthy();
  await signIn(page);
  await page
    .getByRole("button", { name: "New run", exact: true })
    .first()
    .click();
  const dialog = page.getByRole("dialog");
  await dialog
    .getByRole("combobox", { name: "Workflow", exact: true })
    .selectOption(env.CONSOLE_E2E_SAFE_WORKFLOW_ID!);
  await dialog.getByLabel(/^Input JSON/).fill('{"enabled":true}');
  const queued = page.waitForResponse(
    (response) =>
      response.url().endsWith("/console/api/execute/") &&
      response.request().method() === "POST",
  );
  await dialog.getByRole("button", { name: "Start run", exact: true }).click();
  const response = await queued;
  expect(response.status()).toBe(202);
  const { run_id } = await response.json();
  await expect(page).toHaveURL(new RegExp(`/console/runs/${run_id}$`));
  await page.getByRole("button", { name: "Cancel run", exact: true }).click();
  await page
    .getByRole("dialog")
    .getByRole("button", { name: "Request cancellation", exact: true })
    .click();
  await expect
    .poll(async () => {
      const run = await context.request.get(
        url(`/console/api/runs/${run_id}/`),
      );
      return (await run.json()).status;
    })
    .toBe("cancelled");
});

test("human approval is queued without pretending the worker has finished", async ({
  page,
}) => {
  expect(env.CONSOLE_E2E_WAITING_RUN_ID).toBeTruthy();
  await signIn(page);
  await page.goto(url(`/console/runs/${env.CONSOLE_E2E_WAITING_RUN_ID}`));
  await page
    .getByRole("button", { name: "Review & respond", exact: true })
    .click();
  await page
    .getByRole("dialog")
    .getByLabel(/^Response JSON/)
    .fill('{"approved":true}');
  const resumed = page.waitForResponse(
    (response) =>
      response.url().endsWith("/resume/") &&
      response.request().method() === "POST",
  );
  await page
    .getByRole("dialog")
    .getByRole("button", { name: "Submit response", exact: true })
    .click();
  expect((await resumed).status()).toBe(202);
  await expect(page.getByText(/Your response was queued/)).toBeVisible();
});

test("mobile navigation fits a narrow viewport and closes after selection", async ({
  page,
}, testInfo) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await signIn(page);
  await page
    .getByRole("button", { name: "Open navigation", exact: true })
    .click();
  await page.getByRole("link", { name: "Agents", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: "Agents", exact: true }).first(),
  ).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Open navigation", exact: true }),
  ).toBeVisible();
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth + 1,
    ),
  ).toBe(true);
  await page
    .getByRole("button", { name: "Open navigation", exact: true })
    .click();
  await page.keyboard.press("Escape");
  await expect(
    page.getByRole("button", { name: "Open navigation", exact: true }),
  ).toBeVisible();
  await page.screenshot({
    path: testInfo.outputPath("console-mobile.png"),
    fullPage: true,
    animations: "disabled",
  });
});

test("desktop dashboard renders the reference structure with real workspace data", async ({
  page,
}, testInfo) => {
  await page.setViewportSize({ width: 1920, height: 1200 });
  await signIn(page);
  await expect(page.getByText(/run activity/i).first()).toBeVisible();
  await expect(page.getByText(/token usage by agent/i).first()).toBeVisible();
  await expect(page.getByText(/recent runs/i).first()).toBeVisible();
  await expect(page.getByText(/workflow preview/i).first()).toBeVisible();
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth + 1,
    ),
  ).toBe(true);
  await page.screenshot({
    path: testInfo.outputPath("console-desktop.png"),
    fullPage: true,
    animations: "disabled",
  });
});
