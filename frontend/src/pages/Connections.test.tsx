import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, ApiError, type ApiOptions } from "../lib/api";
import { I18nProvider, useI18n } from "../lib/i18n";
import {
  authorizationUrl,
  type ProviderConnection,
  type ProviderDefinition,
  type ProviderRegistry,
} from "../lib/providers";
import { ProviderConnectionsSummary } from "../components/ProviderConnectionsSummary";
import Connections from "./Connections";

vi.mock("../lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../lib/api")>()),
  api: vi.fn(),
}));

const openai: ProviderDefinition = {
  id: "openai",
  name: "OpenAI",
  default_base_url: "https://api.openai.com/v1",
  profile: "openai",
  auth_methods: ["byok"],
  docs_url: "https://platform.openai.com/docs",
  requires_custom_endpoint: false,
  secret_headers: [],
  token_limit_parameter: "max_completion_tokens",
  endpoint_allowed: true,
};
const openrouter: ProviderDefinition = {
  ...openai,
  id: "openrouter",
  name: "OpenRouter",
  auth_methods: ["byok", "account"],
  default_base_url: "https://openrouter.ai/api/v1",
};
const huggingface: ProviderDefinition = {
  ...openai,
  id: "huggingface",
  name: "Hugging Face",
  auth_methods: ["byok", "account"],
  default_base_url: "https://router.huggingface.co/v1",
};
const registry: ProviderRegistry = {
  providers: [openai, openrouter],
  enabled: true,
  secret_store_configured: true,
  account_auth_enabled: { openrouter: false },
};
const primary: ProviderConnection = {
  id: "connection-a",
  runtime_id: "runtime-a",
  name: "Primary team model",
  provider_id: "openai",
  auth_mode: "byok",
  status: "connected",
  enabled: true,
  base_url: "https://api.openai.com/v1",
  allowed_models: ["model-main"],
  capabilities: { tools: false, structured_outputs: false },
  models: [
    {
      id: "model-main",
      name: "Main model",
      context_length: 128000,
      input_price_per_million: "1.5",
      output_price_per_million: "6",
      currency: "USD",
      tools: true,
      vision: null,
      structured_outputs: null,
      metadata_source: "Provider catalog",
      updated_at: "2026-12-10T10:00:00Z",
    },
  ],
  catalog_updated_at: "2026-12-10T10:00:00Z",
  last_checked_at: "2026-12-10T10:00:00Z",
  last_error_code: "",
  last_error_message: "",
  credential_hint: "sha256:fingerprint",
  fallback_targets: [],
  created_at: "2026-12-10T10:00:00Z",
  updated_at: "2026-12-10T10:00:00Z",
};
const reserve: ProviderConnection = {
  ...primary,
  id: "connection-b",
  runtime_id: "runtime-b",
  name: "Backup provider",
  provider_id: "openrouter",
  allowed_models: ["model-backup"],
  models: [],
};

const mockedApi = vi.mocked(api);
let container: HTMLDivElement;
let root: Root;

function respond(
  handler?: (path: string, options: ApiOptions) => Promise<unknown>,
  connections = [primary, reserve],
  definitions = registry,
) {
  mockedApi.mockImplementation((path, options) => {
    if (path === "provider-connections/providers/")
      return Promise.resolve(definitions) as never;
    if (path.startsWith("provider-connections/?"))
      return Promise.resolve({
        count: connections.length,
        next: null,
        previous: null,
        results: connections,
      }) as never;
    if (handler) return handler(path, options ?? {}) as never;
    throw new Error(`Unexpected request ${path}`);
  });
}

async function renderPage(summary = false) {
  await act(async () => {
    root.render(
      <MemoryRouter>
        {summary ? <ProviderConnectionsSummary /> : <Connections />}
      </MemoryRouter>,
    );
  });
}

function button(label: string): HTMLButtonElement {
  const found = Array.from(container.querySelectorAll("button")).find(
    (element) => element.textContent?.trim() === label,
  );
  expect(found, `Expected button ${label}`).toBeDefined();
  return found!;
}

function field<T extends HTMLInputElement | HTMLSelectElement>(
  label: string,
): T {
  const found = Array.from(container.querySelectorAll("label")).find(
    (candidate) => candidate.textContent?.trim() === label,
  );
  expect(found, `Expected field ${label}`).toBeDefined();
  const element = Array.from(
    container.querySelectorAll<T>("input,select"),
  ).find((candidate) => candidate.id === found!.htmlFor);
  expect(element).toBeDefined();
  return element!;
}

async function change(
  element: HTMLInputElement | HTMLSelectElement,
  value: string,
) {
  await act(async () => {
    const prototype =
      element instanceof HTMLSelectElement
        ? HTMLSelectElement.prototype
        : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(prototype, "value")!.set!.call(
      element,
      value,
    );
    element.dispatchEvent(
      new Event(element instanceof HTMLSelectElement ? "change" : "input", {
        bubbles: true,
      }),
    );
  });
}

async function click(label: string) {
  await act(async () => button(label).click());
}

function LocaleButtons() {
  const { setLocale } = useI18n();
  return (
    <>
      <button onClick={() => setLocale("es")}>Español</button>
      <button onClick={() => setLocale("ru")}>Русский</button>
    </>
  );
}

function writes() {
  return mockedApi.mock.calls.filter(
    ([, options]) => options?.method === "POST" || options?.method === "PATCH",
  );
}

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  mockedApi.mockReset();
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
  window.history.replaceState({}, "", "/");
});

afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
  window.localStorage.removeItem("agentops.locale");
  document.cookie = "agentops_locale=; Path=/console; Max-Age=0";
  document.documentElement.lang = "en";
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("Provider connections", () => {
  it("shows provider metadata with unknown capabilities rather than invented prices or support", async () => {
    respond();
    await renderPage();
    expect(container.textContent).toContain("USD 1.5");
    expect(container.textContent).toContain("128,000");
    expect(container.textContent).toContain("Unknown");
    expect(container.textContent).toContain("Provider catalog");
    expect(container.textContent).toContain("Tool calling not verified");
    expect(container.textContent).not.toContain("USD 0");
    expect(writes()).toHaveLength(0);
  });

  it("updates connection labels and saved error copy without reloading or translating provider data", async () => {
    respond(undefined, [
      {
        ...primary,
        status: "error",
        enabled: false,
        last_error_code: "invalid_key",
      },
    ]);
    await act(async () => {
      root.render(
        <MemoryRouter>
          <I18nProvider initialLocale="en">
            <LocaleButtons />
            <Connections />
          </I18nProvider>
        </MemoryRouter>,
      );
    });
    expect(container.textContent).toContain(
      "The provider did not accept this key",
    );
    const loadedRequests = mockedApi.mock.calls.length;
    await click("Español");
    expect(container.textContent).toContain("Conexiones de modelos");
    expect(container.textContent).toContain("El proveedor rechazó la clave");
    expect(
      container.querySelector('button[aria-label="Actualizar conexiones"]'),
    ).not.toBeNull();
    expect(container.textContent).toContain("USD 1,5");
    await click("Русский");
    expect(container.textContent).toContain("Подключения моделей");
    expect(container.textContent).toContain("Поставщик отклонил ключ");
    expect(container.textContent).toContain("Primary team model");
    expect(container.textContent).toContain("OpenAI");
    expect(container.textContent).toContain("model-main");
    expect(mockedApi.mock.calls).toHaveLength(loadedRequests);
  });

  it("clears a rejected key and never displays a reflected secret or persists it in browser storage", async () => {
    const secret = "sk-client-key-do-not-display";
    const storage = vi.spyOn(Storage.prototype, "setItem");
    respond(async () => {
      throw new ApiError(400, `Invalid ${secret}`, { message: secret });
    });
    await renderPage();
    await click("Connect provider");
    await change(field<HTMLInputElement>("API key"), secret);
    expect(field<HTMLInputElement>("API key").type).toBe("password");
    await change(field<HTMLInputElement>("Connection name"), "Work account");
    await click("Save connection");
    expect(writes()[0][1]?.body).toMatchObject({
      api_key: secret,
      provider_id: "openai",
      name: "Work account",
    });
    expect(field<HTMLInputElement>("API key").value).toBe("");
    expect(container.textContent).not.toContain(secret);
    expect(container.innerHTML).not.toContain(secret);
    expect(container.textContent).toContain("Check the connection settings");
    expect(storage).not.toHaveBeenCalled();
  });

  it("creates a connection without presenting it as verified", async () => {
    respond(async () => ({
      ...primary,
      id: "new-connection",
      name: "New provider",
      status: "unchecked",
      enabled: false,
      allowed_models: [],
      models: [],
    }));
    await renderPage();
    await click("Connect provider");
    await change(field<HTMLInputElement>("API key"), "sk-test-new-key");
    await click("Save connection");
    expect(container.querySelector('[role="dialog"]')).toBeNull();
    expect(container.textContent).toContain("Needs verification");
    expect(button("Verify key & model").disabled).toBe(true);
    expect(container.textContent).not.toContain("sk-test-new-key");
  });

  it("connects an approved Ollama service without asking for or sending an API key", async () => {
    const ollama: ProviderDefinition = {
      ...openai,
      id: "ollama",
      name: "Ollama",
      profile: "ollama",
      default_base_url: "http://localhost:11434/v1",
      approved_base_urls: ["http://localhost:11434/v1"],
      requires_custom_endpoint: true,
      auth_methods: [],
    };
    respond(
      async () => ({
        ...primary,
        id: "local-connection",
        name: "Ollama",
        provider_id: "ollama",
        status: "unchecked",
        enabled: false,
        base_url: ollama.default_base_url,
        allowed_models: [],
        models: [],
      }),
      [primary],
      { ...registry, providers: [openai, ollama] },
    );
    await renderPage();
    await click("Connect provider");
    await change(field<HTMLSelectElement>("Provider"), "ollama");
    expect(container.querySelector('input[type="password"]')).toBeNull();
    expect(container.textContent).toContain(
      "This local service does not require an API key",
    );
    expect(field<HTMLInputElement>("Local service base URL").value).toBe(
      "http://localhost:11434/v1",
    );
    await click("Save connection");
    expect(writes()[0][1]?.body).toEqual({
      name: "Ollama",
      provider_id: "ollama",
      base_url: "http://localhost:11434/v1",
    });
    expect(container.textContent).toContain("Local service · No API key");
    expect(
      Array.from(container.querySelectorAll("button")).some(
        (item) => item.textContent?.trim() === "Replace key",
      ),
    ).toBe(false);
  });

  it("selects an approved Alibaba region and sends the chosen endpoint instead of a blocked default", async () => {
    const mainland = "https://dashscope.aliyuncs.com/compatible-mode/v1";
    const international =
      "https://dashscope-intl.aliyuncs.com/compatible-mode/v1";
    const alibaba: ProviderDefinition = {
      ...openai,
      id: "alibaba",
      name: "Alibaba Cloud",
      default_base_url: international,
      alternate_base_urls: [mainland],
      approved_base_urls: [mainland],
      endpoint_allowed: false,
    };
    respond(
      async () => ({
        ...primary,
        id: "alibaba-connection",
        provider_id: "alibaba",
        base_url: mainland,
      }),
      [primary],
      { ...registry, providers: [openai, alibaba] },
    );
    await renderPage();
    await click("Connect provider");
    await change(field<HTMLSelectElement>("Provider"), "alibaba");
    const endpoint = field<HTMLSelectElement>("Provider endpoint");
    expect(endpoint.value).toBe(mainland);
    expect(
      Array.from(endpoint.options).find(
        (option) => option.value === international,
      )?.disabled,
    ).toBe(true);
    expect(button("Save connection").disabled).toBe(false);
    await change(field<HTMLInputElement>("API key"), "test-alibaba-key");
    await click("Save connection");
    expect(writes()[0][1]?.body).toMatchObject({
      provider_id: "alibaba",
      base_url: mainland,
      api_key: "test-alibaba-key",
    });
  });

  it("only offers account authorization when supported and configured by the server", async () => {
    respond();
    await renderPage();
    await click("Connect provider");
    expect(
      Array.from(container.querySelectorAll("button")).some(
        (item) => item.textContent === "Provider account",
      ),
    ).toBe(false);
    await change(field<HTMLSelectElement>("Provider"), "openrouter");
    expect(button("Provider account").disabled).toBe(true);
    expect(container.textContent).toContain(
      "Account authorization is not configured",
    );
    expect(writes()).toHaveLength(0);
  });

  it("verifies the exact selected model and explicit capability options through the backend", async () => {
    respond(async () => ({
      ...primary,
      capabilities: { tools: true, structured_outputs: true },
    }));
    await renderPage();
    const labels = Array.from(container.querySelectorAll("label"));
    const tool = labels
      .find((item) => item.textContent?.includes("Verify tool calling"))!
      .querySelector<HTMLInputElement>("input")!;
    const json = labels
      .find((item) => item.textContent?.includes("Verify structured JSON"))!
      .querySelector<HTMLInputElement>("input")!;
    await act(async () => {
      tool.click();
      json.click();
    });
    await click("Verify key & model");
    expect(writes()).toHaveLength(1);
    expect(writes()[0][0]).toBe("provider-connections/connection-a/test/");
    expect(writes()[0][1]?.body).toEqual({
      model: "model-main",
      capabilities: { tools: true, structured_outputs: true },
    });
    expect(container.textContent).toContain("Connection verified");
    expect(container.textContent).toContain("Your provider may charge");
  });

  it("starts configured account authorization without sending an API key and rejects a foreign destination", async () => {
    respond(
      async () => ({ authorization_url: "https://attacker.invalid/auth" }),
      [primary],
      {
        ...registry,
        account_auth_enabled: { openrouter: true },
      },
    );
    await renderPage();
    await click("Connect provider");
    await change(field<HTMLSelectElement>("Provider"), "openrouter");
    await click("Provider account");
    expect(container.querySelector('input[type="password"]')).toBeNull();
    await click("Continue to OpenRouter");
    expect(writes()[0][0]).toBe("provider-connections/oauth/openrouter/start/");
    expect(writes()[0][1]?.body).toEqual({ name: "OpenRouter" });
    expect(container.textContent).toContain("Check the connection settings");
    expect(container.textContent).not.toContain("attacker.invalid");
  });

  it("pauses the selected connection through an explicit backend update", async () => {
    respond(async () => ({ ...primary, enabled: false }));
    await renderPage();
    await click("Pause connection");
    expect(writes()[0][0]).toBe("provider-connections/connection-a/");
    expect(writes()[0][1]).toMatchObject({
      method: "PATCH",
      body: { enabled: false },
    });
    expect(container.textContent).toContain("Connection paused");
    expect(button("Enable connection").disabled).toBe(false);
  });

  it("shows account expiry and reauthorizes the same Hugging Face connection without exposing a token", async () => {
    const expired = {
      ...primary,
      provider_id: "huggingface",
      auth_mode: "account" as const,
      enabled: false,
      requires_reauthorization: true,
      credential_expires_at: "2026-12-09T10:00:00Z",
    };
    respond(
      async () => ({
        authorization_url: "https://attacker.invalid/oauth/authorize",
      }),
      [expired],
      {
        ...registry,
        providers: [openai, openrouter, huggingface],
        account_auth_enabled: { huggingface: true },
      },
    );
    await renderPage();
    expect(container.textContent).toContain("Authorization expired");
    expect(container.textContent).toContain("09/12/2026");
    expect(button("Verify key & model").disabled).toBe(true);
    expect(button("Refresh models").disabled).toBe(true);
    expect(container.textContent).not.toContain("Replace key");
    await click("Authorize again");
    expect(writes()[0][0]).toBe(
      "provider-connections/oauth/huggingface/start/",
    );
    expect(writes()[0][1]?.body).toEqual({
      connection_id: primary.id,
      name: primary.name,
    });
    expect(container.textContent).not.toContain("attacker.invalid");
  });

  it("requires explicit data-transfer consent before saving a fallback", async () => {
    respond(async (_path, options) => ({
      ...primary,
      ...(options.body as object),
      updated_at: "2026-12-10T11:00:00Z",
    }));
    await renderPage();
    await change(
      field<HTMLSelectElement>("Fallback 1 connection"),
      "runtime-b",
    );
    expect(field<HTMLSelectElement>("Fallback 1 model").value).toBe(
      "model-backup",
    );
    expect(button("Save fallback route").disabled).toBe(true);
    const consent = Array.from(container.querySelectorAll("label"))
      .find((item) =>
        item.textContent?.includes("I authorize sending workflow input"),
      )!
      .querySelector<HTMLInputElement>("input")!;
    await act(async () => consent.click());
    await click("Save fallback route");
    expect(writes()[0][1]?.body).toEqual({
      fallback_targets: [
        { runtime_id: "runtime-b", model_name: "model-backup" },
      ],
      fallback_consent: true,
    });
    expect(container.textContent).toContain("Route saved");
  });

  it("reflects a failed verification instead of leaving a stale verified connection", async () => {
    let current = primary;
    mockedApi.mockImplementation((path, options) => {
      if (path.endsWith("providers/"))
        return Promise.resolve(registry) as never;
      if (!options?.method)
        return Promise.resolve({
          count: 1,
          next: null,
          results: [current],
        }) as never;
      current = {
        ...primary,
        status: "error",
        enabled: false,
        last_error_code: "invalid_key",
      };
      return Promise.reject(
        new ApiError(400, "invalid_key", { code: "invalid_key" }),
      ) as never;
    });
    await renderPage();
    await click("Verify key & model");
    expect(container.textContent).toContain(
      "The provider did not accept this key",
    );
    expect(container.textContent).toContain("Check failed");
  });

  it("leaves existing functionality accessible when provider connections are disabled", async () => {
    respond(undefined, [], {
      ...registry,
      enabled: false,
      secret_store_configured: false,
    });
    await renderPage();
    expect(container.textContent).toContain(
      "Provider connections are not enabled",
    );
    expect(container.querySelector('a[href="/settings"]')).not.toBeNull();
    expect(button("Connect provider").disabled).toBe(true);
    expect(
      mockedApi.mock.calls.some(([path]) =>
        path.startsWith("provider-connections/?"),
      ),
    ).toBe(false);
  });

  it("reports server-backed connection counts on the dashboard without claiming live provider uptime", async () => {
    respond();
    await renderPage(true);
    expect(container.textContent).toContain("Verified & enabled");
    expect(container.textContent).toContain("not continuous availability");
    expect(container.querySelector('a[href="/connections"]')).not.toBeNull();
  });
});

describe("Provider account destinations", () => {
  it("only allows the official OpenRouter authorization endpoint", () => {
    expect(
      authorizationUrl("https://openrouter.ai/auth?code_challenge=example"),
    ).toContain("openrouter.ai/auth");
    for (const destination of [
      "https://openrouter.ai.evil.test/auth",
      "http://openrouter.ai/auth",
      "https://user:pass@openrouter.ai/auth",
      "https://openrouter.ai/other",
      "javascript:alert(1)",
    ])
      expect(() => authorizationUrl(destination)).toThrow();
  });
  it("accepts the official Hugging Face OAuth endpoint only for that provider", () => {
    const url =
      "https://huggingface.co/oauth/authorize?response_type=code&code_challenge=example";
    expect(authorizationUrl(url, "huggingface")).toContain(
      "huggingface.co/oauth/authorize",
    );
    expect(() => authorizationUrl(url, "openrouter")).toThrow();
    expect(() =>
      authorizationUrl(
        "https://huggingface.co.evil.test/oauth/authorize",
        "huggingface",
      ),
    ).toThrow();
    expect(() => authorizationUrl(url, "unknown")).toThrow();
  });
});
