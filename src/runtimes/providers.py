"""Server-owned provider definitions and bounded connection diagnostics.

Catalog metadata is advisory. A model list never grants an execution capability;
optional probes verify only the small, explicitly requested smoke contracts.
Credentials and untrusted provider error bodies are never returned to callers.
"""

import asyncio
import json
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx
from django.core.exceptions import ValidationError
from pydantic import SecretStr

from .policies import validate_runtime_endpoint
from .secret_contracts import RuntimeConfigurationError, validate_secret_value

MAX_MODELS = 1000
MAX_CATALOG_BYTES = 2_000_000
MAX_PROBE_BYTES = 64_000
REQUEST_TIMEOUT_SECONDS = 15.0
DIAGNOSTIC_TIMEOUT_SECONDS = 45.0
_MODEL_ID = re.compile(r"^[A-Za-z0-9@][A-Za-z0-9_.:/@+\-]{0,127}$")


@dataclass(frozen=True)
class ProviderDefinition:
    id: str
    name: str
    default_base_url: str | None
    docs_url: str
    profile: str = "openai_compatible"
    auth_methods: tuple[str, ...] = ("byok",)
    requires_custom_endpoint: bool = False
    secret_headers: tuple[str, ...] = ()
    primary_auth_header: str = "Authorization"
    token_limit_parameter: str = "max_tokens"
    alternate_base_urls: tuple[str, ...] = ()


# These are API bases, not arbitrary browser pages or control-plane endpoints.
# Compatibility does not imply that every model implements tools, vision, or
# the platform's exact structured-output contract.
_PROVIDERS = (
    ProviderDefinition(
        "openai",
        "OpenAI",
        "https://api.openai.com/v1",
        "https://platform.openai.com/docs/api-reference",
        profile="openai",
        token_limit_parameter="max_completion_tokens",
    ),
    ProviderDefinition(
        "openrouter",
        "OpenRouter",
        "https://openrouter.ai/api/v1",
        "https://openrouter.ai/docs",
        auth_methods=("byok", "account"),
    ),
    ProviderDefinition(
        "llm_api",
        "LLM API (OpenAI-compatible)",
        None,
        "https://platform.openai.com/docs/api-reference/chat",
        requires_custom_endpoint=True,
    ),
    ProviderDefinition(
        "llm_gateway",
        "LLM Gateway",
        None,
        "https://platform.openai.com/docs/api-reference/chat",
        requires_custom_endpoint=True,
    ),
    ProviderDefinition(
        "litellm",
        "LiteLLM",
        None,
        "https://docs.litellm.ai/docs/proxy/quick_start",
        requires_custom_endpoint=True,
    ),
    ProviderDefinition(
        "portkey",
        "Portkey",
        "https://api.portkey.ai/v1",
        "https://portkey.ai/docs/api-reference/introduction",
        primary_auth_header="x-portkey-api-key",
        secret_headers=("x-portkey-virtual-key",),
    ),
    ProviderDefinition(
        "helicone",
        "Helicone AI Gateway",
        "https://ai-gateway.helicone.ai",
        "https://docs.helicone.ai/gateway/overview",
    ),
    ProviderDefinition(
        "orq",
        "Orq.ai",
        "https://my.orq.ai/v2/router",
        "https://docs.orq.ai/docs/ai-gateway",
    ),
    ProviderDefinition(
        "together",
        "Together AI",
        "https://api.together.xyz/v1",
        "https://docs.together.ai/docs/openai-api-compatibility",
    ),
    ProviderDefinition(
        "fireworks",
        "Fireworks AI",
        "https://api.fireworks.ai/inference/v1",
        "https://docs.fireworks.ai/api-reference/introduction",
    ),
    ProviderDefinition(
        "groq",
        "Groq",
        "https://api.groq.com/openai/v1",
        "https://console.groq.com/docs/openai",
    ),
    ProviderDefinition(
        "deepinfra",
        "DeepInfra",
        "https://api.deepinfra.com/v1/openai",
        "https://deepinfra.com/docs/openai_api",
    ),
    ProviderDefinition(
        "novita",
        "Novita AI",
        "https://api.novita.ai/v3/openai",
        "https://novita.ai/docs/api-reference/model-apis-introduction",
    ),
    ProviderDefinition(
        "anthropic",
        "Anthropic (OpenAI compatibility)",
        "https://api.anthropic.com/v1",
        "https://docs.anthropic.com/en/api/openai-sdk",
    ),
    ProviderDefinition(
        "mistral",
        "Mistral AI",
        "https://api.mistral.ai/v1",
        "https://docs.mistral.ai/api/",
    ),
    ProviderDefinition(
        "cohere",
        "Cohere (OpenAI compatibility)",
        "https://api.cohere.ai/compatibility/v1",
        "https://docs.cohere.com/docs/compatibility-api",
    ),
    ProviderDefinition(
        "xai",
        "xAI",
        "https://api.x.ai/v1",
        "https://docs.x.ai/docs/api-reference",
    ),
    ProviderDefinition(
        "deepseek",
        "DeepSeek",
        "https://api.deepseek.com/v1",
        "https://api-docs.deepseek.com/",
    ),
    ProviderDefinition(
        "alibaba",
        "Alibaba Cloud Model Studio",
        "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
        "https://www.alibabacloud.com/help/en/model-studio/compatibility-of-openai-with-dashscope",
        alternate_base_urls=("https://dashscope.aliyuncs.com/compatible-mode/v1",),
    ),
    ProviderDefinition(
        "perplexity",
        "Perplexity",
        "https://api.perplexity.ai",
        "https://docs.perplexity.ai/guides/chat-completions-guide",
    ),
    ProviderDefinition(
        "huggingface",
        "Hugging Face Inference Providers",
        "https://router.huggingface.co/v1",
        "https://huggingface.co/docs/inference-providers/index",
        auth_methods=("byok", "account"),
    ),
    ProviderDefinition(
        "ollama",
        "Ollama",
        "http://localhost:11434/v1",
        "https://docs.ollama.com/openai",
        profile="ollama",
        requires_custom_endpoint=True,
        auth_methods=(),
    ),
)
_BY_ID = {provider.id: provider for provider in _PROVIDERS}


class ProviderRequestError(ValueError):
    """A bounded public error; never retain the provider exception/response."""

    def __init__(
        self, code: str, message: str, *, retryable: bool = False, status_code: int | None = None
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.status_code = status_code


def get_provider(provider_id: str) -> ProviderDefinition:
    try:
        return _BY_ID[provider_id]
    except (KeyError, TypeError):
        raise ValueError("Unknown LLM provider") from None


def validate_provider_endpoint(provider_id: str, base_url: str) -> str:
    """Require both the operator allowlist and the selected provider identity."""
    provider = get_provider(provider_id)
    canonical = validate_runtime_endpoint(base_url, provider.profile)
    if not provider.requires_custom_endpoint:
        approved = (provider.default_base_url, *provider.alternate_base_urls)
        if canonical not in approved:
            raise ValidationError("The endpoint does not belong to the selected provider.")
    return canonical


def list_provider_definitions() -> list[dict[str, Any]]:
    result = []
    for provider in _PROVIDERS:
        item = asdict(provider)
        item["auth_methods"] = list(provider.auth_methods)
        item["secret_headers"] = list(provider.secret_headers)
        item["alternate_base_urls"] = list(provider.alternate_base_urls)
        approved = []
        for endpoint in (provider.default_base_url, *provider.alternate_base_urls):
            if endpoint is None:
                continue
            try:
                canonical = validate_provider_endpoint(provider.id, endpoint)
            except ValidationError:
                continue
            if canonical not in approved:
                approved.append(canonical)
        item["approved_base_urls"] = approved
        item["endpoint_allowed"] = bool(provider.default_base_url in approved)
        result.append(item)
    return result


def _secret_text(value: Any) -> str:
    if isinstance(value, SecretStr):
        value = value.get_secret_value()
    return validate_secret_value(value).get_secret_value()


def build_provider_headers(
    provider_id: str, api_key: str | SecretStr, extra_headers: Mapping[str, Any] | None = None
) -> dict[str, str]:
    """Only explicitly declared auxiliary secrets may accompany the primary key."""
    provider = get_provider(provider_id)
    key = _secret_text(api_key)
    headers = {"Accept": "application/json", "Accept-Encoding": "identity"}
    if provider.profile != "ollama":
        headers[provider.primary_auth_header] = (
            "Bearer " + key if provider.primary_auth_header == "Authorization" else key
        )
    if extra_headers is not None:
        if not isinstance(extra_headers, Mapping):
            raise RuntimeConfigurationError("Provider headers are invalid")
        for name, value in extra_headers.items():
            if name not in provider.secret_headers:
                raise RuntimeConfigurationError("Provider header is not permitted")
            headers[name] = _secret_text(value)
    return headers


def _endpoint(provider_id: str, base_url: str) -> str:
    try:
        return validate_provider_endpoint(provider_id, base_url)
    except (ValidationError, ValueError):
        raise ProviderRequestError(
            "endpoint_not_allowed", "This provider endpoint is not enabled by the server operator."
        ) from None


def _public_http_error(status: int, body: Any) -> ProviderRequestError:
    # Examine only known machine codes. Never return arbitrary text, headers,
    # request IDs, exception strings or a vendor-provided status description.
    error = body.get("error", {}) if isinstance(body, dict) else {}
    code = error.get("code") if isinstance(error, dict) else None
    code = code if isinstance(code, str) else None
    if status == 401:
        return ProviderRequestError(
            "invalid_key", "The API key is invalid, expired, or revoked.", status_code=status
        )
    if status == 403:
        return ProviderRequestError(
            "access_denied",
            "The account or key does not have permission for this request.",
            status_code=status,
        )
    if status == 402 or (
        status == 429
        and code in {"insufficient_quota", "quota_exceeded", "billing_hard_limit_reached"}
    ):
        return ProviderRequestError(
            "quota_exceeded",
            "The provider reports insufficient credit or quota.",
            status_code=status,
        )
    if status == 429:
        return ProviderRequestError(
            "rate_limited",
            "The provider rate limit was reached. Try again later.",
            retryable=True,
            status_code=status,
        )
    if status == 404:
        return ProviderRequestError(
            "not_found", "The requested model or API operation is unavailable.", status_code=status
        )
    if 300 <= status < 400:
        return ProviderRequestError(
            "redirect_not_allowed",
            "The provider returned a redirect; redirects are not followed.",
            status_code=status,
        )
    if status >= 500:
        return ProviderRequestError(
            "provider_unavailable",
            "The provider is temporarily unavailable.",
            retryable=True,
            status_code=status,
        )
    return ProviderRequestError(
        "request_rejected",
        "The provider rejected this request or does not support the requested feature.",
        status_code=status,
    )


async def _request_json(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    headers: dict[str, str],
    body: dict[str, Any] | None = None,
    maximum: int,
) -> dict[str, Any]:
    try:
        async with client.stream(method, url, headers=headers, json=body) as response:
            if response.headers.get("content-encoding", "identity").lower() != "identity":
                raise ProviderRequestError(
                    "invalid_response",
                    "Compressed provider responses are not accepted by this diagnostic.",
                )
            length = response.headers.get("content-length")
            if length is not None:
                try:
                    oversized = int(length) > maximum or int(length) < 0
                except ValueError:
                    oversized = True
                if oversized:
                    raise ProviderRequestError(
                        "response_too_large", "The provider response exceeded the safe size limit."
                    )
            data = bytearray()
            async for part in response.aiter_bytes(chunk_size=65536):
                data.extend(part)
                if len(data) > maximum:
                    raise ProviderRequestError(
                        "response_too_large", "The provider response exceeded the safe size limit."
                    )
            try:
                parsed = json.loads(
                    data, object_pairs_hook=_unique_object, parse_constant=_reject_nonfinite
                )
            except (ValueError, UnicodeError, RecursionError):
                parsed = None
            if response.status_code >= 300:
                raise _public_http_error(response.status_code, parsed)
            if not isinstance(parsed, dict):
                raise ProviderRequestError(
                    "invalid_response", "The provider returned an invalid JSON response."
                )
            return parsed
    except httpx.TimeoutException:
        raise ProviderRequestError(
            "timeout", "The provider did not respond in time.", retryable=True
        ) from None
    except httpx.RequestError:
        raise ProviderRequestError(
            "connection_failed",
            "The server could not connect securely to this provider.",
            retryable=True,
        ) from None


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("Duplicate JSON member")
        value[key] = item
    return value


def _reject_nonfinite(value: str) -> Any:
    raise ValueError("Nonfinite JSON number")


def _safe_text(value: Any, maximum: int, forbidden: tuple[str, ...]) -> str | None:
    if (
        not isinstance(value, str)
        or not value
        or value != value.strip()
        or len(value) > maximum
        or any(not c.isprintable() for c in value)
        or any(secret and secret in value for secret in forbidden)
    ):
        return None
    return value


def _integer(value: Any) -> int | None:
    if type(value) is int and 0 < value <= 100_000_000:
        return value
    return None


def _price(value: Any, *, per_token: bool = False) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    if len(str(value)) > 64:
        return None
    try:
        number = Decimal(str(value))
        if not number.is_finite() or number < 0:
            return None
        if number.is_zero():
            return "0"
        exponent = number.as_tuple().exponent
        if not isinstance(exponent, int) or exponent < -18:
            return None
        if number > (1000 if per_token else 1_000_000_000):
            return None
        number *= 1_000_000 if per_token else 1
        if number > 1_000_000_000:
            return None
        # Predict the fixed-point representation before allocating it. Neither
        # a tiny exponent nor a long coefficient may amplify catalog bytes.
        exponent = number.as_tuple().exponent
        if not isinstance(exponent, int):
            return None
        fractional_digits = max(0, -exponent)
        rendered_length = max(1, number.adjusted() + 1)
        if fractional_digits:
            rendered_length += 1 + fractional_digits
        if rendered_length > 64:
            return None
        rendered = format(number, "f")
        return rendered if len(rendered) <= 64 else None
    except (InvalidOperation, ValueError, OverflowError):
        return None


def _model_metadata(
    provider_id: str, raw: dict[str, Any], updated_at: str, forbidden: tuple[str, ...]
) -> dict[str, Any] | None:
    identifier = _safe_text(raw.get("id"), 128, forbidden)
    if identifier is None or _MODEL_ID.fullmatch(identifier) is None:
        return None
    pricing = raw.get("pricing")
    pricing = pricing if isinstance(pricing, dict) else {}
    architecture = raw.get("architecture")
    architecture = architecture if isinstance(architecture, dict) else {}
    parameters = raw.get("supported_parameters")
    parameters = parameters if isinstance(parameters, list) else None
    modalities = architecture.get("input_modalities")
    modalities = modalities if isinstance(modalities, list) else None
    context = next(
        (
            number
            for key in ("context_length", "context_window", "context_size")
            if (number := _integer(raw.get(key))) is not None
        ),
        None,
    )
    input_price = output_price = None
    if provider_id == "openrouter":
        input_price = _price(pricing.get("prompt"), per_token=True)
        output_price = _price(pricing.get("completion"), per_token=True)
    elif (
        pricing.get("unit") == "per_million_tokens"
        and pricing.get("currency", raw.get("currency")) == "USD"
    ):
        input_price = _price(pricing.get("input"))
        output_price = _price(pricing.get("output"))
    result = {
        "id": identifier,
        "name": _safe_text(raw.get("name"), 256, forbidden) or identifier,
        "context_length": context,
        "input_price_per_million": input_price,
        "output_price_per_million": output_price,
        "currency": "USD",
        "tools": "tools" in parameters if parameters is not None else None,
        "vision": "image" in modalities if modalities is not None else None,
        "structured_outputs": "structured_outputs" in parameters
        if parameters is not None
        else None,
        "metadata_source": "provider_catalog",
        "updated_at": updated_at,
    }
    # Explicit boolean fields are accepted; omitted fields stay unknown.
    for field in ("tools", "vision", "structured_outputs"):
        value = raw.get(field)
        if type(value) is bool:
            result[field] = value
    return result


async def discover_models(
    provider_id: str,
    base_url: str,
    api_key: str | SecretStr,
    *,
    extra_headers: Mapping[str, Any] | None = None,
    before_request: Callable[[], Awaitable[None]] | None = None,
) -> list[dict[str, Any]]:
    base = _endpoint(provider_id, base_url)
    headers = build_provider_headers(provider_id, api_key, extra_headers)
    forbidden = tuple(
        value.removeprefix("Bearer ")
        for name, value in headers.items()
        if name not in {"Accept", "Accept-Encoding"}
    )
    try:
        async with asyncio.timeout(DIAGNOSTIC_TIMEOUT_SECONDS):
            async with httpx.AsyncClient(
                timeout=REQUEST_TIMEOUT_SECONDS, follow_redirects=False
            ) as client:
                if before_request is not None:
                    await before_request()
                payload = await _request_json(
                    client, "GET", base + "/models", headers=headers, maximum=MAX_CATALOG_BYTES
                )
    except TimeoutError:
        raise ProviderRequestError(
            "timeout", "Model discovery exceeded its time limit.", retryable=True
        ) from None
    values = payload.get("data", payload.get("models"))
    if not isinstance(values, list):
        raise ProviderRequestError(
            "catalog_unavailable",
            "This endpoint does not provide a supported model catalog. Enter a model ID and test it directly.",
        )
    if len(values) > MAX_MODELS:
        raise ProviderRequestError(
            "catalog_too_large", "The provider model catalog exceeded the safe item limit."
        )
    updated_at = datetime.now(timezone.utc).isoformat()
    models = []
    seen = set()
    for raw in values:
        if not isinstance(raw, dict):
            continue
        model = _model_metadata(provider_id, raw, updated_at, forbidden)
        if model is not None and model["id"] not in seen:
            seen.add(model["id"])
            models.append(model)
    return models


def _message(payload: dict[str, Any]) -> dict[str, Any] | None:
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        return None
    choice = choices[0]
    if choice.get("finish_reason") in {"length", "content_filter"}:
        return None
    message = choice.get("message")
    if (
        not isinstance(message, dict)
        or message.get("role") != "assistant"
        or message.get("refusal")
    ):
        return None
    return message


def _valid_usage(payload: dict[str, Any]) -> bool:
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        return False
    prompt = usage.get("prompt_tokens")
    completion = usage.get("completion_tokens")
    total = usage.get("total_tokens")
    return (
        type(prompt) is int
        and type(completion) is int
        and type(total) is int
        and 0 <= prompt <= 100_000_000
        and 0 <= completion <= 100_000_000
        and 0 <= total <= 100_000_000
        and prompt + completion == total
    )


async def probe_connection(
    provider_id: str,
    base_url: str,
    api_key: str | SecretStr,
    model: str,
    *,
    extra_headers: Mapping[str, Any] | None = None,
    requested_capabilities: Mapping[str, bool] | None = None,
    before_request: Callable[[], Awaitable[None]] | None = None,
) -> dict[str, Any]:
    """Verify authentication with fictional data; never execute a proposed tool."""
    provider = get_provider(provider_id)
    base = _endpoint(provider_id, base_url)
    if _safe_text(model, 128, ()) is None or _MODEL_ID.fullmatch(model) is None:
        raise ProviderRequestError(
            "invalid_model", "Enter a nonempty model ID of at most 128 characters."
        )
    requested = {} if requested_capabilities is None else requested_capabilities
    if not isinstance(requested, Mapping) or any(
        key not in {"tools", "structured_outputs"} or type(value) is not bool
        for key, value in requested.items()
    ):
        raise ProviderRequestError(
            "invalid_capabilities",
            "Only boolean tools and structured_outputs probes are supported.",
        )
    headers = build_provider_headers(provider_id, api_key, extra_headers)
    secret_values = tuple(
        value.removeprefix("Bearer ")
        for name, value in headers.items()
        if name not in {"Accept", "Accept-Encoding"}
    )
    if _safe_text(model, 128, secret_values) is None:
        raise ProviderRequestError("invalid_model", "The model ID cannot contain a credential.")
    capabilities = {
        "tools": False,
        "structured_outputs": False,
        "streaming": False,
        "usage": False,
        "strict_tools": False,
        "token_limit_parameter": provider.token_limit_parameter,
        "temperature": False,
    }
    warnings = []
    request_count = 0

    async def complete(client, messages, **kwargs):
        nonlocal request_count
        if before_request is not None:
            await before_request()
        request_count += 1
        return await _request_json(
            client,
            "POST",
            base + "/chat/completions",
            headers=headers,
            body={
                "model": model,
                "messages": messages,
                provider.token_limit_parameter: 64,
                "stream": False,
                **kwargs,
            },
            maximum=MAX_PROBE_BYTES,
        )

    try:
        async with asyncio.timeout(DIAGNOSTIC_TIMEOUT_SECONDS):
            async with httpx.AsyncClient(
                timeout=REQUEST_TIMEOUT_SECONDS, follow_redirects=False
            ) as client:
                basic = await complete(
                    client,
                    [
                        {
                            "role": "user",
                            "content": "Reply with the word OK. This is a connection test with no customer data.",
                        }
                    ],
                )
                message = _message(basic)
                if (
                    message is None
                    or not isinstance(message.get("content"), str)
                    or not message["content"].strip()
                ):
                    raise ProviderRequestError(
                        "invalid_response", "The model did not return a usable chat completion."
                    )
                capabilities["usage"] = _valid_usage(basic)
                for capability in ("structured_outputs", "tools"):
                    if not requested.get(capability, False):
                        continue
                    try:
                        if capability == "structured_outputs":
                            payload = await complete(
                                client,
                                [
                                    {
                                        "role": "user",
                                        "content": 'Return exactly the JSON object {"ok":true}.',
                                    }
                                ],
                                response_format={
                                    "type": "json_schema",
                                    "json_schema": {
                                        "name": "platform_connection_probe",
                                        "strict": True,
                                        "schema": {
                                            "type": "object",
                                            "properties": {
                                                "ok": {"type": "boolean", "enum": [True]}
                                            },
                                            "required": ["ok"],
                                            "additionalProperties": False,
                                        },
                                    },
                                },
                            )
                            result = _message(payload)
                            content = result.get("content") if result else None
                            try:
                                value = (
                                    json.loads(
                                        content,
                                        object_pairs_hook=_unique_object,
                                        parse_constant=_reject_nonfinite,
                                    )
                                    if isinstance(content, str)
                                    else None
                                )
                            except (ValueError, RecursionError):
                                value = None
                            capabilities[capability] = (
                                isinstance(value, dict)
                                and set(value) == {"ok"}
                                and value["ok"] is True
                            )
                        else:
                            payload = await complete(
                                client,
                                [
                                    {
                                        "role": "user",
                                        "content": "Call platform_connection_probe with ok=true. This harmless tool is not executed.",
                                    }
                                ],
                                tools=[
                                    {
                                        "type": "function",
                                        "function": {
                                            "name": "platform_connection_probe",
                                            "description": "Connection test; no action is executed.",
                                            "parameters": {
                                                "type": "object",
                                                "properties": {"ok": {"type": "boolean"}},
                                                "required": ["ok"],
                                                "additionalProperties": False,
                                            },
                                        },
                                    }
                                ],
                                tool_choice={
                                    "type": "function",
                                    "function": {"name": "platform_connection_probe"},
                                },
                            )
                            result = _message(payload)
                            calls = result.get("tool_calls") if result else None
                            function = (
                                calls[0].get("function")
                                if isinstance(calls, list)
                                and len(calls) == 1
                                and isinstance(calls[0], dict)
                                else None
                            )
                            try:
                                value = (
                                    json.loads(
                                        function.get("arguments", ""),
                                        object_pairs_hook=_unique_object,
                                        parse_constant=_reject_nonfinite,
                                    )
                                    if isinstance(function, dict)
                                    else None
                                )
                            except (ValueError, TypeError, RecursionError):
                                value = None
                            capabilities[capability] = bool(
                                isinstance(function, dict)
                                and function.get("name") == "platform_connection_probe"
                                and isinstance(value, dict)
                                and set(value) == {"ok"}
                                and value["ok"] is True
                            )
                        if not capabilities[capability]:
                            warnings.append(
                                {"capability": capability, "code": "probe_not_verified"}
                            )
                    except ProviderRequestError as exc:
                        if exc.code in {"invalid_key", "access_denied", "quota_exceeded"}:
                            raise
                        warnings.append({"capability": capability, "code": exc.code})
    except TimeoutError:
        raise ProviderRequestError(
            "timeout", "The connection check exceeded its time limit.", retryable=True
        ) from None
    return {
        "ok": True,
        "model": model,
        "capabilities": capabilities,
        "warnings": warnings,
        "request_count": request_count,
    }
