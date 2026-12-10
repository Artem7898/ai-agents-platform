import { api, ApiError } from "./api";
import type { Paginated } from "./types";

export interface ProviderDefinition {
  id: string;
  name: string;
  default_base_url: string | null;
  alternate_base_urls?: string[];
  approved_base_urls?: string[];
  profile: string;
  auth_methods: string[];
  docs_url: string;
  requires_custom_endpoint: boolean;
  secret_headers: string[];
  token_limit_parameter: string;
  endpoint_allowed: boolean;
}

export interface ProviderRegistry {
  providers: ProviderDefinition[];
  enabled: boolean;
  secret_store_configured: boolean;
  account_auth_enabled: Record<string, boolean>;
  configuration_message?: string;
}

export interface ProviderModel {
  id: string;
  name: string;
  context_length: number | null;
  input_price_per_million: string | null;
  output_price_per_million: string | null;
  currency: string;
  tools: boolean | null;
  vision: boolean | null;
  structured_outputs: boolean | null;
  metadata_source: string;
  updated_at: string;
}

export interface FallbackTarget {
  runtime_id: string;
  model_name: string;
}

export interface ProviderConnection {
  id: string;
  name: string;
  provider_id: string;
  auth_mode: "byok" | "account";
  status: "unchecked" | "connected" | "error" | "revoked";
  enabled: boolean;
  runtime_id: string;
  base_url: string;
  allowed_models: string[];
  capabilities: Record<string, unknown>;
  models: ProviderModel[];
  catalog_updated_at: string | null;
  last_checked_at: string | null;
  last_error_code: string;
  last_error_message: string;
  credential_hint: string;
  credential_expires_at?: string | null;
  requires_reauthorization?: boolean;
  fallback_targets: FallbackTarget[];
  fallback_consent?: boolean;
  created_at: string;
  updated_at: string;
}

export const connectionsPath = "provider-connections/";

export function getProviderRegistry(signal?: AbortSignal) {
  return api<ProviderRegistry>(`${connectionsPath}providers/`, { signal });
}

export function getProviderConnections(signal?: AbortSignal, offset = 0) {
  return api<Paginated<ProviderConnection>>(
    `${connectionsPath}?limit=100&offset=${offset}`,
    { signal },
  );
}

const safeErrors: Record<string, string> = {
  invalid_key:
    "The provider did not accept this key. Check the key and its permissions.",
  access_denied:
    "This provider account does not have permission to use the selected model.",
  not_found:
    "This model or endpoint is not available to the provider account. Check its documentation.",
  authentication_failed:
    "The provider did not accept this key. Check the key and its permissions.",
  invalid_api_key:
    "The provider did not accept this key. Check the key and its permissions.",
  invalid_credentials:
    "The provider did not accept this key. Check the key and its permissions.",
  permission_denied:
    "This provider account does not have permission to use the selected model.",
  forbidden:
    "This provider account does not have permission to use the selected model.",
  rate_limited: "The provider is limiting requests. Wait before testing again.",
  rate_limit: "The provider is limiting requests. Wait before testing again.",
  quota_exceeded:
    "The provider account has no available quota. Check its balance or limits.",
  insufficient_quota:
    "The provider account has no available quota. Check its balance or limits.",
  provider_unavailable:
    "The provider is temporarily unavailable. Try again later.",
  provider_error: "The provider could not complete the check. Try again later.",
  connection_failed:
    "The server could not reach the provider. Check the approved endpoint.",
  network_error:
    "The server could not reach the provider. Check the approved endpoint.",
  timeout: "The provider did not answer in time. Try again later.",
  request_timeout: "The provider did not answer in time. Try again later.",
  model_not_found:
    "This model is not available to the provider account. Choose another model.",
  invalid_model:
    "This model is not available to the provider account. Choose another model.",
  unsupported_capability:
    "This model did not pass the requested capability check. Choose another model or test basic access only.",
  invalid_response:
    "The provider returned an unsupported response. Check the model and endpoint.",
  catalog_unavailable:
    "This provider does not expose a compatible model catalog. Enter an exact model ID and verify it directly.",
  catalog_too_large:
    "The catalog exceeds the safe size limit. Enter an exact model ID and verify it directly.",
  response_too_large:
    "The provider response exceeds the safe size limit. Use a model ID from its documentation.",
  endpoint_not_allowed:
    "This endpoint needs approval from your platform administrator.",
  endpoint_not_permitted:
    "This endpoint needs approval from your platform administrator.",
  secret_store_unavailable:
    "The server could not access its secret store. Contact your administrator.",
  secret_store_not_configured:
    "Your administrator needs to configure a secret store before connecting a provider.",
  connections_disabled: "Provider connections are not enabled on this server.",
  oauth_not_configured:
    "Account authorization is not configured on this server.",
  account_auth_unavailable:
    "Account authorization is not configured on this server.",
  account_auth_failed:
    "Provider account authorization did not complete. Start again or use an API key.",
  account_authorization_expired:
    "Provider authorization has expired. Authorize this connection again, then verify a model.",
  invalid_fallback:
    "Choose a different verified connection and a compatible model for each fallback.",
  fallback_consent_required:
    "Confirm permission to send workflow input to the selected fallback providers.",
  connection_rate_limited:
    "Too many connection requests. Wait before trying again.",
  oauth_state_invalid:
    "The authorization session expired or was already used. Start again.",
};

export function providerErrorMessage(error: unknown): string {
  if (typeof error === "string")
    return (
      safeErrors[error] ??
      "The connection check failed. Review the provider account and try again."
    );
  if (error instanceof ApiError) {
    const data = error.data;
    if (data && typeof data === "object" && "code" in data) {
      const code = String(data.code);
      if (safeErrors[code]) return safeErrors[code];
    }
    if (error.status === 0)
      return "Unable to reach the server. Check your connection and try again.";
    if (error.status === 401 || error.status === 403)
      return "Your session could not authorize this action. Refresh the page and try again.";
    if (error.status === 404)
      return "Provider connections are not available on this server.";
    if (error.status === 429)
      return "Too many connection requests. Wait before trying again.";
  }
  // Never display arbitrary errors here: a vendor or validation body may echo a key.
  return "The request could not be completed. Check the connection settings and try again.";
}

export function authorizationUrl(
  value: string,
  providerId = "openrouter",
): string {
  const url = new URL(value);
  const destinations: Record<string, { hostname: string; pathname: string }> = {
    openrouter: { hostname: "openrouter.ai", pathname: "/auth" },
    huggingface: { hostname: "huggingface.co", pathname: "/oauth/authorize" },
  };
  const destination = destinations[providerId];
  if (
    !destination ||
    url.protocol !== "https:" ||
    url.hostname !== destination.hostname ||
    url.pathname !== destination.pathname ||
    url.username ||
    url.password ||
    url.port ||
    url.hash
  )
    throw new Error("Unsupported authorization destination");
  return url.href;
}
