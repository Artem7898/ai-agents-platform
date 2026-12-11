import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type FormEvent,
} from "react";
import { Link } from "react-router-dom";
import {
  ArrowUpRight,
  CheckCircle2,
  ExternalLink,
  KeyRound,
  Network,
  Plus,
  RefreshCw,
  Route,
  ShieldCheck,
  Unplug,
} from "lucide-react";
import {
  Badge,
  Button,
  Card,
  EmptyState,
  ErrorNotice,
  Field,
  Modal,
  PageHeader,
  Spinner,
} from "../components/ui";
import { api } from "../lib/api";
import { useI18n } from "../lib/i18n";
import { useWorkspace } from "../lib/workspace";
import {
  authorizationUrl,
  connectionsPath,
  getProviderConnections,
  getProviderRegistry,
  providerErrorMessage,
  type FallbackTarget,
  type ProviderConnection,
  type ProviderDefinition,
  type ProviderModel,
  type ProviderRegistry,
} from "../lib/providers";
import "./connections.css";

const emptyRegistry: ProviderRegistry = {
  providers: [],
  enabled: false,
  secret_store_configured: false,
  account_auth_enabled: {},
};

function checkedAt(
  value: string | null,
  { t, locale }: ReturnType<typeof useI18n>,
) {
  if (!value) return t("Not checked yet");
  const date = new Date(value);
  return Number.isNaN(date.getTime())
    ? t("Check time unavailable")
    : `${date.toLocaleString(locale === "en" ? "en-GB" : locale, { timeZone: "UTC" })} UTC`;
}

function approvedEndpoints(provider: ProviderDefinition) {
  return (
    provider.approved_base_urls ??
    (provider.endpoint_allowed && provider.default_base_url
      ? [provider.default_base_url]
      : [])
  );
}

function preferredEndpoint(provider: ProviderDefinition | undefined) {
  return provider
    ? (approvedEndpoints(provider)[0] ?? provider.default_base_url ?? "")
    : "";
}

function capability(value: boolean | null | undefined) {
  return value === true ? "Yes" : value === false ? "No" : "Unknown";
}

function price(
  value: string | null | undefined,
  currency: string,
  { t, locale }: ReturnType<typeof useI18n>,
) {
  if (value === null || value === undefined || value === "")
    return t("Unknown");
  const amount = Number(value);
  if (!Number.isFinite(amount) || amount < 0) return t("Unknown");
  return `${currency || "USD"} ${amount.toLocaleString(locale, { maximumFractionDigits: 6 })}`;
}

function statusLabel(connection: ProviderConnection) {
  if (connection.status === "revoked") return "Revoked";
  if (connection.requires_reauthorization) return "Authorization expired";
  if (connection.status === "error") return "Check failed";
  if (connection.status === "connected")
    return connection.enabled ? "Verified" : "Paused";
  return "Needs verification";
}

function ConnectionStatus({ connection }: { connection: ProviderConnection }) {
  const { t } = useI18n();
  return (
    <Badge
      status={
        connection.status === "revoked"
          ? "cancelled"
          : connection.requires_reauthorization
            ? "failed"
            : connection.status === "connected" && connection.enabled
              ? "ready"
              : connection.status === "error"
                ? "failed"
                : "pending"
      }
    >
      {t(statusLabel(connection))}
    </Badge>
  );
}

function SecretFields({
  provider,
  apiKey,
  setApiKey,
  headers,
  setHeaders,
}: {
  provider: ProviderDefinition;
  apiKey: string;
  setApiKey: (value: string) => void;
  headers: Record<string, string>;
  setHeaders: (value: Record<string, string>) => void;
}) {
  const { t } = useI18n();
  return (
    <>
      <Field
        label={t("API key")}
        hint={t(
          "Stored by the server's secret store. It will not be shown again.",
        )}
      >
        <input
          type="password"
          autoComplete="off"
          spellCheck={false}
          autoCapitalize="none"
          value={apiKey}
          maxLength={16384}
          onChange={(event) => setApiKey(event.target.value)}
          required
        />
      </Field>
      {(provider.secret_headers ?? []).map((header) => (
        <Field
          key={header}
          label={header}
          hint={t("Additional gateway credential; stored with the API key.")}
        >
          <input
            type="password"
            autoComplete="off"
            spellCheck={false}
            autoCapitalize="none"
            value={headers[header] ?? ""}
            maxLength={16384}
            onChange={(event) =>
              setHeaders({ ...headers, [header]: event.target.value })
            }
          />
        </Field>
      ))}
    </>
  );
}

function ConnectDialog({
  registry,
  onClose,
  onSaved,
}: {
  registry: ProviderRegistry;
  onClose: () => void;
  onSaved: (connection: ProviderConnection) => void;
}) {
  const { t } = useI18n();
  const initialProvider =
    registry.providers.find((item) => approvedEndpoints(item).length > 0) ??
    registry.providers[0];
  const [providerId, setProviderId] = useState(initialProvider?.id ?? "");
  const [name, setName] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [headers, setHeaders] = useState<Record<string, string>>({});
  const [baseUrl, setBaseUrl] = useState(preferredEndpoint(initialProvider));
  const [model, setModel] = useState("");
  const [mode, setMode] = useState<"byok" | "account">("byok");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const request = useRef<AbortController | null>(null);
  const provider = registry.providers.find((item) => item.id === providerId);
  useEffect(() => () => request.current?.abort(), []);
  const supportedAccount = Boolean(provider?.auth_methods.includes("account"));
  const accountEnabled = registry.account_auth_enabled[providerId] === true;
  const localService = provider?.profile === "ollama";
  const alternateEndpoints = provider?.alternate_base_urls ?? [];
  const endpointAllowed = Boolean(
    provider?.requires_custom_endpoint ||
    (provider && approvedEndpoints(provider).includes(baseUrl)),
  );

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!provider || busy || !endpointAllowed) return;
    setBusy(true);
    setError("");
    const controller = new AbortController();
    request.current = controller;
    try {
      if (mode === "account") {
        const result = await api<{ authorization_url: string }>(
          `${connectionsPath}oauth/${provider.id}/start/`,
          {
            method: "POST",
            body: { name: name.trim() || provider.name },
            signal: controller.signal,
          },
        );
        if (controller.signal.aborted) return;
        window.location.assign(
          authorizationUrl(result.authorization_url, provider.id),
        );
      } else {
        const connection = await api<ProviderConnection>(connectionsPath, {
          method: "POST",
          body: {
            name: name.trim() || provider.name,
            provider_id: provider.id,
            ...(!localService ? { api_key: apiKey } : {}),
            ...(provider.requires_custom_endpoint ||
            alternateEndpoints.length > 0
              ? { base_url: baseUrl.trim() }
              : {}),
            ...(model.trim() ? { model: model.trim() } : {}),
            ...(Object.values(headers).some(Boolean)
              ? { secret_headers: headers }
              : {}),
          },
          signal: controller.signal,
        });
        if (controller.signal.aborted) return;
        onSaved(connection);
      }
    } catch (error) {
      if (!controller.signal.aborted) setError(providerErrorMessage(error));
    } finally {
      // Retain neither successful nor rejected credentials in the form.
      setApiKey("");
      setHeaders({});
      if (!controller.signal.aborted) setBusy(false);
    }
  };

  return (
    <Modal title={t("Connect a model provider")} onClose={onClose}>
      <form className="connection-form" onSubmit={submit}>
        <p className="muted">
          {t(
            "Connect an approved local service, use your own API key or authorize a supported provider account.",
          )}
        </p>
        <ErrorNotice message={t(error)} />
        <Field label={t("Provider")}>
          <select
            value={providerId}
            onChange={(event) => {
              setProviderId(event.target.value);
              setMode("byok");
              setApiKey("");
              setHeaders({});
              setBaseUrl(
                preferredEndpoint(
                  registry.providers.find(
                    (item) => item.id === event.target.value,
                  ),
                ),
              );
              setModel("");
              setError("");
            }}
            disabled={busy}
          >
            {registry.providers.map((item) => (
              <option key={item.id} value={item.id}>
                {item.name}
              </option>
            ))}
          </select>
        </Field>
        <Field
          label={t("Connection name")}
          hint={t(
            "Choose a name that helps you find this connection when configuring an agent.",
          )}
        >
          <input
            value={name}
            onChange={(event) => setName(event.target.value)}
            maxLength={128}
            placeholder={provider?.name ?? t("My provider")}
          />
        </Field>
        {supportedAccount && (
          <div
            className="connection-mode"
            role="group"
            aria-label={t("Connection method")}
          >
            <Button
              aria-pressed={mode === "byok"}
              onClick={() => setMode("byok")}
            >
              {t("API key")}
            </Button>
            <Button
              aria-pressed={mode === "account"}
              disabled={!accountEnabled}
              onClick={() => {
                setMode("account");
                setApiKey("");
                setHeaders({});
              }}
            >
              {t("Provider account")}
            </Button>
          </div>
        )}
        {supportedAccount && !accountEnabled && (
          <p className="field-hint">
            {t(
              "Account authorization is not configured on this server. You can use an API key.",
            )}
          </p>
        )}
        {!endpointAllowed && (
          <ErrorNotice
            message={t(
              "Your administrator needs to approve this provider endpoint before it can be connected.",
            )}
          />
        )}
        {provider?.requires_custom_endpoint && (
          <Field
            label={
              localService ? t("Local service base URL") : t("Gateway base URL")
            }
            hint={
              localService
                ? t(
                    "Use an administrator-approved Ollama endpoint reachable by the server. Localhost refers to the server running the backend.",
                  )
                : t(
                    "Use an HTTPS endpoint approved by your platform administrator.",
                  )
            }
          >
            <input
              type="url"
              required
              value={baseUrl}
              onChange={(event) => setBaseUrl(event.target.value)}
              maxLength={2048}
              placeholder={
                localService
                  ? "http://localhost:11434/v1"
                  : "https://gateway.example.com/v1"
              }
            />
          </Field>
        )}
        {provider &&
          !provider.requires_custom_endpoint &&
          alternateEndpoints.length > 0 && (
            <Field
              label={t("Provider endpoint")}
              hint={t(
                "Choose the region that matches your provider account. Only administrator-approved endpoints can be used.",
              )}
            >
              <select
                value={baseUrl}
                onChange={(event) => setBaseUrl(event.target.value)}
              >
                {[provider.default_base_url, ...alternateEndpoints]
                  .filter((value): value is string => Boolean(value))
                  .map((value) => (
                    <option
                      key={value}
                      value={value}
                      disabled={!approvedEndpoints(provider).includes(value)}
                    >
                      {approvedEndpoints(provider).includes(value)
                        ? value
                        : t("{endpoint} (approval required)", {
                            endpoint: value,
                          })}
                    </option>
                  ))}
              </select>
            </Field>
          )}
        {provider &&
          !provider.requires_custom_endpoint &&
          !alternateEndpoints.length && (
            <Field label={t("Provider endpoint")}>
              <input value={provider.default_base_url ?? ""} readOnly />
            </Field>
          )}
        {provider && mode === "byok" && (
          <>
            {localService ? (
              <p className="connection-note">
                {t(
                  "This local service does not require an API key. Requests are sent through your backend.",
                )}
              </p>
            ) : (
              <SecretFields
                provider={provider}
                apiKey={apiKey}
                setApiKey={setApiKey}
                headers={headers}
                setHeaders={setHeaders}
              />
            )}
            <Field
              label={t("Initial model ID")}
              hint={t(
                "Optional. You can load the catalog and choose a model after saving.",
              )}
            >
              <input
                value={model}
                onChange={(event) => setModel(event.target.value)}
                maxLength={128}
                spellCheck={false}
              />
            </Field>
          </>
        )}
        {mode === "account" && (
          <p className="connection-note">
            {t(
              "Continue to {provider} to approve access. You will return here to verify a model.",
              { provider: provider?.name ?? "" },
            )}
          </p>
        )}
        {provider && (
          <a
            className="subtle-link"
            href={provider.docs_url}
            target="_blank"
            rel="noreferrer"
          >
            {t("Provider documentation")} <ExternalLink size={13} />
          </a>
        )}
        <div className="modal-actions">
          <Button onClick={onClose}>{t("Cancel")}</Button>
          <Button
            type="submit"
            variant="primary"
            disabled={
              busy ||
              !provider ||
              !endpointAllowed ||
              (mode === "account" && !accountEnabled)
            }
          >
            {busy && <Spinner />}
            {mode === "account"
              ? t("Continue to {provider}", { provider: provider?.name ?? "" })
              : t("Save connection")}
          </Button>
        </div>
      </form>
    </Modal>
  );
}

function RotateDialog({
  connection,
  provider,
  onClose,
  onSaved,
}: {
  connection: ProviderConnection;
  provider: ProviderDefinition;
  onClose: () => void;
  onSaved: (connection: ProviderConnection) => void;
}) {
  const { t } = useI18n();
  const [apiKey, setApiKey] = useState("");
  const [headers, setHeaders] = useState<Record<string, string>>({});
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    setError("");
    const controller = new AbortController();
    request.current = controller;
    try {
      const result = await api<ProviderConnection>(
        `${connectionsPath}${connection.id}/rotate-key/`,
        {
          method: "POST",
          body: { api_key: apiKey, secret_headers: headers },
          signal: controller.signal,
        },
      );
      if (controller.signal.aborted) return;
      onSaved(result);
      onClose();
    } catch (error) {
      if (!controller.signal.aborted) setError(providerErrorMessage(error));
    } finally {
      setApiKey("");
      setHeaders({});
      if (!controller.signal.aborted) setBusy(false);
    }
  };
  return (
    <Modal
      title={t("Replace key · {name}", { name: connection.name })}
      onClose={onClose}
    >
      <form className="connection-form" onSubmit={submit}>
        <p className="muted">
          {t(
            "Save a new key, then verify the connection before using it again. Revoke the old key at the provider when rotation is complete.",
          )}
        </p>
        <ErrorNotice message={t(error)} />
        <SecretFields
          provider={provider}
          apiKey={apiKey}
          setApiKey={setApiKey}
          headers={headers}
          setHeaders={setHeaders}
        />
        <div className="modal-actions">
          <Button onClick={onClose}>{t("Cancel")}</Button>
          <Button type="submit" variant="primary" disabled={busy}>
            {busy && <Spinner />}
            {t("Replace key")}
          </Button>
        </div>
      </form>
    </Modal>
  );
}

function ModelCatalog({
  models,
  updatedAt,
}: {
  models: ProviderModel[];
  updatedAt: string | null;
}) {
  const i18n = useI18n();
  const { t, locale } = i18n;
  const [query, setQuery] = useState("");
  const visible = models.filter((model) =>
    `${model.id} ${model.name}`.toLowerCase().includes(query.toLowerCase()),
  );
  return (
    <div className="connection-catalog">
      <div className="connection-section-heading">
        <div>
          <h3>{t("Model catalog")}</h3>
          <p>
            {t("Provider metadata · {updated}", {
              updated: updatedAt ? checkedAt(updatedAt, i18n) : t("Not loaded"),
            })}
          </p>
        </div>
        {models.length > 0 && (
          <input
            aria-label={t("Search model catalog")}
            type="search"
            placeholder={t("Find a model…")}
            value={query}
            onChange={(event) => setQuery(event.target.value)}
          />
        )}
      </div>
      <p className="field-hint">
        {t(
          "Unknown means the provider did not supply that metadata. Prices are provider-reported per 1M tokens; verify billing terms with the provider. Test a model to verify workflow capabilities.",
        )}
      </p>
      {models.length ? (
        <div
          className="table-wrap"
          role="region"
          aria-label={t("Model catalog details")}
          tabIndex={0}
        >
          <table className="data-table connection-model-table">
            <thead>
              <tr>
                <th>{t("Model")}</th>
                <th>{t("Context")}</th>
                <th>{t("Input / 1M")}</th>
                <th>{t("Output / 1M")}</th>
                <th>{t("Tools")}</th>
                <th>{t("Vision")}</th>
                <th>{t("JSON")}</th>
              </tr>
            </thead>
            <tbody>
              {visible.map((model) => (
                <tr key={model.id}>
                  <td>
                    <strong title={model.id}>{model.name || model.id}</strong>
                    <code>{model.id}</code>
                    <small>
                      {!model.metadata_source ||
                      model.metadata_source === "provider_catalog" ||
                      model.metadata_source === "Provider catalog"
                        ? t("Provider catalog")
                        : model.metadata_source}
                      {model.updated_at
                        ? ` · ${checkedAt(model.updated_at, i18n)}`
                        : ""}
                    </small>
                  </td>
                  <td>
                    {model.context_length == null
                      ? t("Unknown")
                      : model.context_length.toLocaleString(locale)}
                  </td>
                  <td>
                    {price(model.input_price_per_million, model.currency, i18n)}
                  </td>
                  <td>
                    {price(
                      model.output_price_per_million,
                      model.currency,
                      i18n,
                    )}
                  </td>
                  <td>{t(capability(model.tools))}</td>
                  <td>{t(capability(model.vision))}</td>
                  <td>{t(capability(model.structured_outputs))}</td>
                </tr>
              ))}
              {!visible.length && (
                <tr>
                  <td colSpan={7}>{t("No models match your search.")}</td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      ) : (
        <EmptyState
          icon={Network}
          title={t("Load available models")}
          description={t(
            "Refresh the catalog to list models available through this connection. Some providers require a model ID from their documentation.",
          )}
        />
      )}
      {models.length > 0 && (
        <p className="connection-table-hint">
          {t("Scroll horizontally to see all model details.")}
        </p>
      )}
    </div>
  );
}

function FallbackSettings({
  connection,
  connections,
  onSaved,
}: {
  connection: ProviderConnection;
  connections: ProviderConnection[];
  onSaved: (connection: ProviderConnection) => void;
}) {
  const { t } = useI18n();
  const [targets, setTargets] = useState<FallbackTarget[]>(
    connection.fallback_targets ?? [],
  );
  const [consent, setConsent] = useState(
    Boolean(connection.fallback_consent || connection.fallback_targets?.length),
  );
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [saved, setSaved] = useState(false);
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), [connection.id]);
  useEffect(() => {
    setTargets(connection.fallback_targets ?? []);
    setConsent(
      Boolean(
        connection.fallback_consent || connection.fallback_targets?.length,
      ),
    );
    setError("");
  }, [connection.id, connection.updated_at]);
  useEffect(() => setSaved(false), [connection.id]);
  const candidates = connections.filter(
    (item) =>
      item.runtime_id !== connection.runtime_id &&
      item.enabled &&
      item.status === "connected",
  );
  const rows = [targets[0], targets[1]];
  const change = (index: number, value: FallbackTarget | undefined) => {
    const next = [...targets];
    if (value) next[index] = value;
    else next.splice(index, 1);
    setTargets(next.filter(Boolean));
    setSaved(false);
  };
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (busy || (targets.length > 0 && !consent)) return;
    setBusy(true);
    setError("");
    setSaved(false);
    const controller = new AbortController();
    request.current = controller;
    try {
      const result = await api<ProviderConnection>(
        `${connectionsPath}${connection.id}/`,
        {
          method: "PATCH",
          body: {
            fallback_targets: targets,
            fallback_consent: targets.length > 0 && consent,
          },
          signal: controller.signal,
        },
      );
      if (controller.signal.aborted) return;
      onSaved(result);
      setSaved(true);
    } catch (error) {
      if (!controller.signal.aborted) setError(providerErrorMessage(error));
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  };
  return (
    <form className="connection-fallback" onSubmit={submit}>
      <div className="connection-section-heading">
        <div>
          <h3>
            <Route size={17} />
            {t("Fallback route")}
          </h3>
          <p>{t("Try up to two verified alternatives, in order.")}</p>
        </div>
        <Badge status={targets.length ? "ready" : "pending"}>
          {t(targets.length ? "Configured" : "Off")}
        </Badge>
      </div>
      <p className="field-hint">
        {t(
          "Fallback is used for eligible provider availability failures. Each additional attempt may be billed. A fallback can send the same input to another provider.",
        )}
      </p>
      <ErrorNotice message={t(error)} />
      {rows.map((target, index) => {
        const selected = connections.find(
          (item) => item.runtime_id === target?.runtime_id,
        );
        const options = candidates.filter(
          (item) =>
            !targets.some(
              (other, otherIndex) =>
                otherIndex !== index && other.runtime_id === item.runtime_id,
            ),
        );
        const selectedIsAvailable =
          !target ||
          options.some((item) => item.runtime_id === target.runtime_id);
        return (
          <div className="connection-route-row" key={index}>
            <span className="connection-route-index">{index + 1}</span>
            <Field
              label={t("Fallback {index} connection", { index: index + 1 })}
            >
              <select
                value={target?.runtime_id ?? ""}
                disabled={busy || (index === 1 && !targets[0])}
                onChange={(event) => {
                  const chosen = candidates.find(
                    (item) => item.runtime_id === event.target.value,
                  );
                  change(
                    index,
                    chosen
                      ? {
                          runtime_id: chosen.runtime_id,
                          model_name: chosen.allowed_models[0] ?? "",
                        }
                      : undefined,
                  );
                }}
              >
                <option value="">{t("No fallback")}</option>
                {!selectedIsAvailable && (
                  <option value={target?.runtime_id}>
                    {t("Unavailable connection")}
                  </option>
                )}
                {options.map((item) => (
                  <option key={item.id} value={item.runtime_id}>
                    {item.name}
                  </option>
                ))}
              </select>
            </Field>
            <Field label={t("Fallback {index} model", { index: index + 1 })}>
              <select
                value={target?.model_name ?? ""}
                disabled={busy || !target}
                required={Boolean(target)}
                onChange={(event) =>
                  target &&
                  change(index, { ...target, model_name: event.target.value })
                }
              >
                <option value="">{t("Select a verified model")}</option>
                {selected?.allowed_models.map((model) => (
                  <option key={model} value={model}>
                    {model}
                  </option>
                ))}
              </select>
            </Field>
          </div>
        );
      })}
      {!candidates.length && (
        <p className="field-hint">
          {t("Connect and verify another provider to configure a fallback.")}
        </p>
      )}
      <label className="connection-consent">
        <input
          type="checkbox"
          checked={consent}
          disabled={busy}
          onChange={(event) => {
            setConsent(event.target.checked);
            setSaved(false);
          }}
        />
        <span>
          {t(
            "I authorize sending workflow input to these fallback providers and understand that additional attempts may incur charges.",
          )}
        </span>
      </label>
      <div className="connection-save-row">
        <Button
          type="submit"
          disabled={busy || (targets.length > 0 && !consent)}
        >
          {busy && <Spinner />}
          {t("Save fallback route")}
        </Button>
        {saved && (
          <span className="connection-success" role="status">
            <CheckCircle2 size={15} />
            {t("Route saved")}
          </span>
        )}
      </div>
    </form>
  );
}

export default function Connections() {
  const i18n = useI18n();
  const { t, locale } = i18n;
  const { workspace, can } = useWorkspace();
  const canManage = can("connections_manage");
  const canRevoke = !workspace || workspace.role === "owner";
  const canProbe = canManage && workspace?.enrollment_mode !== "managed";
  const [registry, setRegistry] = useState<ProviderRegistry>(emptyRegistry);
  const [connections, setConnections] = useState<ProviderConnection[]>([]);
  const [count, setCount] = useState(0);
  const [selectedId, setSelectedId] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState("");
  const [notice, setNotice] = useState("");
  const [connect, setConnect] = useState(false);
  const [rotate, setRotate] = useState(false);
  const [revoke, setRevoke] = useState(false);
  const [model, setModel] = useState("");
  const [tools, setTools] = useState(false);
  const [structured, setStructured] = useState(false);
  const request = useRef<AbortController | null>(null);
  const mutation = useRef<AbortController | null>(null);
  const selected = connections.find((item) => item.id === selectedId) ?? null;
  const provider = registry.providers.find(
    (item) => item.id === selected?.provider_id,
  );
  const reload = useCallback(async () => {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setLoading(true);
    setError("");
    try {
      const result = await getProviderRegistry(controller.signal);
      if (controller.signal.aborted) return;
      setRegistry(result);
      if (!result.enabled) {
        setConnections([]);
        setCount(0);
        return;
      }
      const page = await getProviderConnections(controller.signal);
      if (controller.signal.aborted) return;
      setConnections(page.results);
      setCount(page.count);
      setSelectedId((current) => {
        const returned = new URLSearchParams(window.location.search).get(
          "connection",
        );
        if (page.results.some((item) => item.id === current)) return current;
        if (returned && page.results.some((item) => item.id === returned))
          return returned;
        return page.results[0]?.id ?? "";
      });
    } catch (error) {
      if (!controller.signal.aborted) setError(providerErrorMessage(error));
    } finally {
      if (!controller.signal.aborted) setLoading(false);
    }
  }, []);
  useEffect(() => {
    void reload();
    return () => {
      request.current?.abort();
      mutation.current?.abort();
    };
  }, [reload]);
  useEffect(() => {
    setModel(selected?.allowed_models[0] ?? selected?.models[0]?.id ?? "");
    setTools(selected?.capabilities.tools === true);
    setStructured(selected?.capabilities.structured_outputs === true);
    setNotice("");
  }, [selected?.id]);
  const update = (connection: ProviderConnection) => {
    setConnections((previous) =>
      previous.some((item) => item.id === connection.id)
        ? previous.map((item) =>
            item.id === connection.id ? connection : item,
          )
        : [connection, ...previous],
    );
    setSelectedId(connection.id);
  };
  const action = async (name: string, body: Record<string, unknown> = {}) => {
    if (!selected || busy || (name === "revoke" ? !canRevoke : !canManage))
      return;
    const controller = new AbortController();
    mutation.current = controller;
    setBusy(name);
    setError("");
    setNotice("");
    try {
      const connection = await api<ProviderConnection>(
        `${connectionsPath}${selected.id}/${name}/`,
        { method: "POST", body, signal: controller.signal },
      );
      if (controller.signal.aborted) return;
      update(connection);
      if (connection.status === "error")
        setError(providerErrorMessage(connection.last_error_code));
      else
        setNotice(
          name === "test"
            ? "Connection verified. You can select this runtime when configuring an agent."
            : name === "sync-models"
              ? "Model catalog updated."
              : "Connection revoked. New requests cannot use this key.",
        );
      if (name === "revoke") setRevoke(false);
    } catch (error) {
      const message = providerErrorMessage(error);
      // A failed verification disables the runtime on the server. Reflect that
      // state rather than leaving a stale verified badge in the interface.
      if (name === "test" && !controller.signal.aborted) await reload();
      if (!controller.signal.aborted) setError(message);
    } finally {
      if (!controller.signal.aborted) setBusy("");
    }
  };
  const loadMore = async () => {
    if (busy) return;
    setBusy("more");
    const controller = new AbortController();
    mutation.current = controller;
    try {
      const page = await getProviderConnections(
        controller.signal,
        connections.length,
      );
      if (!controller.signal.aborted) {
        setConnections((previous) => [
          ...previous,
          ...page.results.filter(
            (item) => !previous.some((old) => old.id === item.id),
          ),
        ]);
        setCount(page.count);
      }
    } catch (error) {
      if (!controller.signal.aborted) setError(providerErrorMessage(error));
    } finally {
      if (!controller.signal.aborted) setBusy("");
    }
  };
  const toggleEnabled = async () => {
    if (!selected || busy) return;
    const controller = new AbortController();
    mutation.current = controller;
    setBusy("enabled");
    setError("");
    setNotice("");
    try {
      const result = await api<ProviderConnection>(
        `${connectionsPath}${selected.id}/`,
        {
          method: "PATCH",
          body: { enabled: !selected.enabled },
          signal: controller.signal,
        },
      );
      if (!controller.signal.aborted) {
        update(result);
        setNotice(
          result.enabled
            ? "Connection enabled."
            : "Connection paused. New requests cannot use it.",
        );
      }
    } catch (error) {
      if (!controller.signal.aborted) setError(providerErrorMessage(error));
    } finally {
      if (!controller.signal.aborted) setBusy("");
    }
  };
  const reauthorize = async () => {
    if (
      !selected ||
      busy ||
      !registry.account_auth_enabled[selected.provider_id]
    )
      return;
    const controller = new AbortController();
    mutation.current = controller;
    setBusy("authorize");
    setError("");
    try {
      const result = await api<{ authorization_url: string }>(
        `${connectionsPath}oauth/${selected.provider_id}/start/`,
        {
          method: "POST",
          body: { connection_id: selected.id, name: selected.name },
          signal: controller.signal,
        },
      );
      if (!controller.signal.aborted)
        window.location.assign(
          authorizationUrl(result.authorization_url, selected.provider_id),
        );
    } catch (error) {
      if (!controller.signal.aborted) setError(providerErrorMessage(error));
    } finally {
      if (!controller.signal.aborted) setBusy("");
    }
  };
  const configured = registry.enabled && registry.secret_store_configured;
  const query = new URLSearchParams(window.location.search);
  const initialOAuthError = query.get("provider_error") ?? query.get("error");

  return (
    <div className="connections-page">
      <PageHeader
        title={t("Model connections")}
        description={t(
          "Connect providers, verify a model and choose your fallback route.",
        )}
        actions={
          <>
            <Button
              onClick={() => void reload()}
              disabled={loading || Boolean(busy)}
              aria-label={t("Refresh connections")}
            >
              <RefreshCw size={16} />
            </Button>
            <Button
              variant="primary"
              onClick={() => setConnect(true)}
              disabled={!canManage || !configured || !registry.providers.length}
            >
              <Plus size={17} />
              {t("Connect provider")}
            </Button>
          </>
        }
      />
      {workspace && !canManage && (
        <p className="saas-scope-notice">
          {t(
            "Only the owner can change keys, authorizations and model routes.",
          )}
        </p>
      )}
      {workspace?.enrollment_mode === "managed" && (
        <p className="saas-scope-notice">
          {t(
            "Standalone provider checks and model synchronization require authorized metering. Use the local workflow with quotas.",
          )}
        </p>
      )}
      <div className="connection-trust">
        <ShieldCheck size={19} />
        <span>
          {t(
            "Your keys stay on the server. Verify a model before assigning it to an agent.",
          )}
        </span>
        <Link to="/agents">
          {t("Configure agents")} <ArrowUpRight size={14} />
        </Link>
      </div>
      <ErrorNotice
        message={t(
          error ||
            (initialOAuthError ? providerErrorMessage(initialOAuthError) : ""),
        )}
      />
      {notice && (
        <div className="connection-success connection-notice" role="status">
          <CheckCircle2 size={17} />
          {t(notice)}
        </div>
      )}
      {loading && !connections.length ? (
        <div className="dashboard-loading">
          <Spinner />
          <span>{t("Loading model connections…")}</span>
        </div>
      ) : !registry.enabled || !registry.secret_store_configured ? (
        <Card>
          <EmptyState
            icon={ShieldCheck}
            title={
              !registry.enabled
                ? t("Provider connections are not enabled")
                : t("Secret storage needs setup")
            }
            description={t(
              "Ask your platform administrator to enable connections and configure secure secret storage. Existing managed runtimes continue to be available in Settings.",
            )}
            action={
              <Link className="button button-secondary" to="/settings">
                {t("Open settings")}
              </Link>
            }
          />
        </Card>
      ) : (
        <>
          <div className="connection-metrics">
            {[
              ["Connections", count.toLocaleString(locale)],
              [
                "Verified & enabled",
                connections
                  .filter((item) => item.enabled && item.status === "connected")
                  .length.toLocaleString(locale),
              ],
              [
                "Catalog models",
                connections
                  .reduce((sum, item) => sum + item.models.length, 0)
                  .toLocaleString(locale),
              ],
              [
                "Fallback routes",
                connections
                  .filter((item) => item.fallback_targets?.length)
                  .length.toLocaleString(locale),
              ],
            ].map(([label, value]) => (
              <Card key={label}>
                <strong>{value}</strong>
                <span>{t(label)}</span>
              </Card>
            ))}
          </div>
          {count > connections.length && (
            <p className="field-hint">
              {t("Summary reflects {loaded} loaded connections of {count}.", {
                loaded: connections.length.toLocaleString(locale),
                count: count.toLocaleString(locale),
              })}
            </p>
          )}
          {!connections.length ? (
            <Card>
              <EmptyState
                icon={Network}
                title={t("Connect your first model provider")}
                description={t(
                  "Connect an approved local service, bring a provider key or authorize a supported provider account. You can keep different providers for different agents.",
                )}
                action={
                  <Button
                    variant="primary"
                    onClick={() => setConnect(true)}
                    disabled={!canManage}
                  >
                    <Plus size={16} />
                    {t("Add a connection")}
                  </Button>
                }
              />
            </Card>
          ) : (
            <div className="connection-workspace">
              <Card className="connection-list-card">
                <h3>{t("Your connections")}</h3>
                <div
                  className="connection-list"
                  aria-label={t("Provider connections")}
                >
                  {connections.map((item) => (
                    <button
                      key={item.id}
                      disabled={Boolean(busy)}
                      className={`connection-list-item ${item.id === selectedId ? "selected" : ""}`}
                      aria-pressed={item.id === selectedId}
                      onClick={() => {
                        setSelectedId(item.id);
                        setError("");
                      }}
                    >
                      <span className="connection-provider-mark">
                        <Network size={19} />
                      </span>
                      <span>
                        <strong>{item.name}</strong>
                        <small>
                          {registry.providers.find(
                            (entry) => entry.id === item.provider_id,
                          )?.name ?? item.provider_id}
                        </small>
                        <ConnectionStatus connection={item} />
                      </span>
                    </button>
                  ))}
                </div>
                {connections.length < count && (
                  <Button
                    onClick={() => void loadMore()}
                    disabled={Boolean(busy)}
                  >
                    {busy === "more" && <Spinner />}
                    {t("Load more")}
                  </Button>
                )}
              </Card>
              {selected && (
                <Card className="connection-detail-card">
                  <div className="connection-detail-heading">
                    <div>
                      <span className="eyebrow">
                        {provider?.name ?? selected.provider_id}
                      </span>
                      <h2>{selected.name}</h2>
                      <p>
                        {t(
                          selected.auth_mode === "account"
                            ? "Provider account authorization"
                            : provider?.profile === "ollama"
                              ? "Local service · No API key"
                              : "Your API key",
                        )}{" "}
                        ·{" "}
                        {t("Last check: {time}", {
                          time: checkedAt(selected.last_checked_at, i18n),
                        })}
                      </p>
                    </div>
                    <ConnectionStatus connection={selected} />
                  </div>
                  <dl className="connection-facts">
                    <div>
                      <dt>{t("Endpoint")}</dt>
                      <dd>{selected.base_url}</dd>
                    </div>
                    <div>
                      <dt>{t("Credential")}</dt>
                      <dd>
                        {provider?.profile === "ollama"
                          ? t("Not required")
                          : selected.credential_hint || t("Stored securely")}
                      </dd>
                    </div>
                    {selected.auth_mode === "account" && (
                      <div>
                        <dt>{t("Authorization expiry")}</dt>
                        <dd>
                          {selected.credential_expires_at
                            ? checkedAt(selected.credential_expires_at, i18n)
                            : t("No expiry reported")}
                        </dd>
                      </div>
                    )}
                    <div>
                      <dt>{t("Verified capabilities")}</dt>
                      <dd>
                        {t(
                          selected.capabilities.tools === true
                            ? "Tool calling"
                            : "Tool calling not verified",
                        )}{" "}
                        ·{" "}
                        {t(
                          selected.capabilities.structured_outputs === true
                            ? "Structured JSON"
                            : "Structured JSON not verified",
                        )}
                      </dd>
                    </div>
                  </dl>
                  <p className="field-hint connection-capability-note">
                    {t(
                      "Models in this connection share verified runtime features. Use separate connections for different capability requirements. Catalog tools and vision metadata are provider-reported; vision is not verified by this check.",
                    )}
                  </p>
                  {selected.status === "error" && (
                    <ErrorNotice
                      message={t(
                        providerErrorMessage(selected.last_error_code),
                      )}
                    />
                  )}
                  <div className="connection-check">
                    {selected.requires_reauthorization && (
                      <ErrorNotice
                        message={t(
                          "Provider authorization has expired. Authorize this connection again, then verify a model before sending new requests.",
                        )}
                      />
                    )}
                    <Field
                      label={t("Model ID to verify")}
                      hint={t(
                        "Use an exact model ID from the catalog or provider documentation.",
                      )}
                    >
                      <input
                        value={model}
                        onChange={(event) => setModel(event.target.value)}
                        maxLength={128}
                        list="connection-model-options"
                        spellCheck={false}
                        placeholder={t("Select or enter a model ID")}
                      />
                    </Field>
                    <datalist id="connection-model-options">
                      {selected.models.map((item) => (
                        <option key={item.id} value={item.id} />
                      ))}
                    </datalist>
                    <div className="connection-check-options">
                      <label>
                        <input
                          type="checkbox"
                          checked={tools}
                          onChange={(event) => setTools(event.target.checked)}
                        />
                        {t("Verify tool calling")}
                      </label>
                      <label>
                        <input
                          type="checkbox"
                          checked={structured}
                          onChange={(event) =>
                            setStructured(event.target.checked)
                          }
                        />
                        {t("Verify structured JSON")}
                      </label>
                    </div>
                    <p className="field-hint">
                      {t(
                        "Verification sends a small test request, plus optional capability checks. Your provider may charge for these requests.",
                      )}
                    </p>
                    <div className="connection-actions">
                      <Button
                        variant="primary"
                        onClick={() =>
                          void action("test", {
                            model: model.trim(),
                            capabilities: {
                              tools,
                              structured_outputs: structured,
                            },
                          })
                        }
                        disabled={
                          Boolean(busy) ||
                          !canProbe ||
                          !model.trim() ||
                          selected.status === "revoked" ||
                          selected.requires_reauthorization
                        }
                      >
                        {busy === "test" ? (
                          <Spinner />
                        ) : (
                          <CheckCircle2 size={16} />
                        )}
                        {t("Verify key & model")}
                      </Button>
                      <Button
                        onClick={() => void action("sync-models")}
                        disabled={
                          !canProbe ||
                          Boolean(busy) ||
                          selected.status === "revoked" ||
                          selected.requires_reauthorization
                        }
                      >
                        {busy === "sync-models" ? (
                          <Spinner />
                        ) : (
                          <RefreshCw size={15} />
                        )}
                        {t("Refresh models")}
                      </Button>
                      {selected.status === "connected" &&
                        !selected.requires_reauthorization && (
                          <Button
                            onClick={() => void toggleEnabled()}
                            disabled={Boolean(busy) || !canManage}
                          >
                            {busy === "enabled" && <Spinner />}
                            {t(
                              selected.enabled
                                ? "Pause connection"
                                : "Enable connection",
                            )}
                          </Button>
                        )}
                      {provider &&
                        provider.profile !== "ollama" &&
                        selected.auth_mode === "byok" && (
                          <Button
                            onClick={() => setRotate(true)}
                            disabled={Boolean(busy) || !canManage}
                          >
                            <KeyRound size={15} />
                            {t("Replace key")}
                          </Button>
                        )}
                      {selected.auth_mode === "account" && (
                        <Button
                          onClick={() => void reauthorize()}
                          disabled={
                            !canManage ||
                            Boolean(busy) ||
                            !registry.account_auth_enabled[selected.provider_id]
                          }
                        >
                          {busy === "authorize" ? (
                            <Spinner />
                          ) : (
                            <ExternalLink size={15} />
                          )}
                          {t("Authorize again")}
                        </Button>
                      )}
                      <Button
                        variant="danger"
                        onClick={() => setRevoke(true)}
                        disabled={
                          !canRevoke ||
                          Boolean(busy) ||
                          selected.status === "revoked"
                        }
                      >
                        <Unplug size={15} />
                        {t("Revoke")}
                      </Button>
                    </div>
                  </div>
                  <ModelCatalog
                    models={selected.models}
                    updatedAt={selected.catalog_updated_at}
                  />
                  <fieldset
                    disabled={!canManage}
                    className="connection-access-fieldset"
                  >
                    <FallbackSettings
                      connection={selected}
                      connections={connections}
                      onSaved={update}
                    />
                  </fieldset>
                </Card>
              )}
            </div>
          )}
        </>
      )}
      {connect && (
        <ConnectDialog
          registry={registry}
          onClose={() => setConnect(false)}
          onSaved={(connection) => {
            update(connection);
            setCount((old) => old + 1);
            setConnect(false);
          }}
        />
      )}
      {rotate && selected && provider && (
        <RotateDialog
          connection={selected}
          provider={provider}
          onClose={() => setRotate(false)}
          onSaved={update}
        />
      )}
      {revoke && selected && (
        <Modal
          title={t("Revoke {name}?", { name: selected.name })}
          onClose={() => setRevoke(false)}
        >
          <p>
            {t(
              "New requests will no longer use this connection. Requests already sent to the provider cannot be recalled. You can also revoke the key in your provider account.",
            )}
          </p>
          <div className="modal-actions">
            <Button onClick={() => setRevoke(false)}>
              {t("Keep connection")}
            </Button>
            <Button
              variant="danger"
              onClick={() => void action("revoke")}
              disabled={Boolean(busy)}
            >
              {busy === "revoke" && <Spinner />}
              {t("Revoke connection")}
            </Button>
          </div>
        </Modal>
      )}
    </div>
  );
}
