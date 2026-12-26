"""Provider diagnostics use bounded server-side requests and conservative metadata."""

import gzip
import json

import httpx
import pytest
from django.core.exceptions import ValidationError
from pydantic import SecretStr

from src.runtimes import providers
from src.runtimes.providers import (
    ProviderRequestError,
    build_provider_headers,
    discover_models,
    get_provider,
    list_provider_definitions,
    probe_connection,
    validate_provider_endpoint,
)
from src.runtimes.secret_contracts import RuntimeConfigurationError

BASE = "https://api.openai.com/v1"
KEY = "private-fixture-credential-123456789"


def completion(content="OK", **changes):
    return {
        "choices": [
            {"finish_reason": "stop", "message": {"role": "assistant", "content": content}}
        ],
        "usage": {"prompt_tokens": 4, "completion_tokens": 1, "total_tokens": 5},
        **changes,
    }


@pytest.fixture(autouse=True)
def approved(settings):
    settings.LLM_ALLOWED_BASE_URLS = [BASE]


def test_registry_covers_requested_providers_and_only_supported_account_auth():
    records = list_provider_definitions()
    by_id = {record["id"]: record for record in records}
    assert set(by_id) == {
        "openai",
        "openrouter",
        "llm_api",
        "llm_gateway",
        "litellm",
        "portkey",
        "helicone",
        "orq",
        "together",
        "fireworks",
        "groq",
        "deepinfra",
        "novita",
        "anthropic",
        "mistral",
        "cohere",
        "xai",
        "deepseek",
        "alibaba",
        "perplexity",
        "huggingface",
        "ollama",
    }
    assert [p["id"] for p in records if "account" in p["auth_methods"]] == [
        "openrouter",
        "huggingface",
    ]
    assert by_id["openai"]["endpoint_allowed"] is True
    assert by_id["openrouter"]["endpoint_allowed"] is False
    assert by_id["litellm"]["requires_custom_endpoint"] is True
    assert KEY not in json.dumps(records)


def test_official_gateway_bases_and_auxiliary_headers_match_their_own_contracts(settings):
    assert get_provider("helicone").default_base_url == "https://ai-gateway.helicone.ai"
    assert get_provider("orq").default_base_url == "https://my.orq.ai/v2/router"
    assert get_provider("cohere").default_base_url == "https://api.cohere.ai/compatibility/v1"
    header = build_provider_headers(
        "portkey", SecretStr(KEY), {"x-portkey-virtual-key": SecretStr("virtual-fixture")}
    )
    assert header["x-portkey-api-key"] == KEY
    assert header["x-portkey-virtual-key"] == "virtual-fixture"
    assert "Authorization" not in header
    assert build_provider_headers("openai", SecretStr(KEY))["Authorization"] == "Bearer " + KEY


@pytest.mark.parametrize(
    "headers",
    [{"Authorization": "injected"}, {"Host": "internal"}, {"x-portkey-virtual-key": "injected"}],
)
def test_arbitrary_headers_cannot_override_provider_auth_or_routing(headers):
    with pytest.raises(RuntimeConfigurationError, match="not permitted"):
        build_provider_headers("openai", KEY, headers)


def test_provider_identity_is_bound_even_when_other_endpoint_is_operator_approved(settings):
    settings.LLM_ALLOWED_BASE_URLS = [BASE, "https://api.groq.com/openai/v1"]
    with pytest.raises(ValidationError, match="selected provider"):
        validate_provider_endpoint("openai", "https://api.groq.com/openai/v1")
    assert (
        validate_provider_endpoint("llm_gateway", "https://api.groq.com/openai/v1")
        == "https://api.groq.com/openai/v1"
    )
    with pytest.raises(ValidationError, match="allowlist"):
        validate_provider_endpoint("llm_gateway", "https://unapproved.example/v1")


def test_alibaba_region_alternate_still_requires_operator_approval(settings):
    regional = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    with pytest.raises(ValidationError):
        validate_provider_endpoint("alibaba", regional)
    settings.LLM_ALLOWED_BASE_URLS = [regional]
    assert validate_provider_endpoint("alibaba", regional) == regional


def test_registry_exposes_alibaba_cn_when_only_its_alternate_region_is_approved(settings):
    regional = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    settings.LLM_ALLOWED_BASE_URLS = [regional, "https://operator-private.example/v1"]
    records = {provider["id"]: provider for provider in list_provider_definitions()}
    assert records["alibaba"]["approved_base_urls"] == [regional]
    assert records["alibaba"]["endpoint_allowed"] is False
    assert records["openai"]["approved_base_urls"] == []
    assert "https://operator-private.example/v1" not in json.dumps(records)


@pytest.mark.parametrize(
    "value",
    [
        "1e999999999",
        "1e-999999999",
        "1e-999999",
        "1e-1000000000",
        "0." + "1" * 1000,
        "9" * 65,
        "Infinity",
        "NaN",
        True,
    ],
)
def test_untrusted_price_arithmetic_cannot_overflow_or_expand_an_unbounded_string(value):
    assert providers._price(value, per_token=True) is None
    assert providers._price("0e-999999999", per_token=True) == "0"


@pytest.mark.asyncio
async def test_endpoint_denial_never_sends_a_key(respx_mock):
    with pytest.raises(ProviderRequestError) as caught:
        await discover_models("openrouter", "https://openrouter.ai/api/v1", KEY)
    assert caught.value.code == "endpoint_not_allowed"
    assert not respx_mock.calls


@pytest.mark.asyncio
async def test_generic_catalog_keeps_unknown_features_and_prices_unknown(respx_mock):
    route = respx_mock.get(BASE + "/models").mock(
        return_value=httpx.Response(
            200,
            json={
                "data": [
                    {"id": "chat-one", "context_window": 128000},
                    {"id": "chat-two", "tools": True, "pricing": {"input": 0.1, "output": 0.2}},
                    {"id": "chat-two"},
                ]
            },
        )
    )
    models = await discover_models("openai", BASE, SecretStr(KEY))
    assert len(models) == 2
    first, second = models
    assert first["context_length"] == 128000
    assert first["tools"] is None and first["vision"] is None
    assert first["structured_outputs"] is None
    assert first["input_price_per_million"] is None
    assert second["input_price_per_million"] is None  # Unspecified unit is not guessed.
    assert second["tools"] is True
    assert first["metadata_source"] == "provider_catalog" and first["updated_at"]
    request = route.calls[0].request
    assert request.headers["Authorization"] == "Bearer " + KEY
    assert request.headers["Accept-Encoding"] == "identity"


@pytest.mark.asyncio
async def test_openrouter_metadata_converts_actual_per_token_prices_with_decimal(
    settings, respx_mock
):
    base = "https://openrouter.ai/api/v1"
    settings.LLM_ALLOWED_BASE_URLS = [base]
    respx_mock.get(base + "/models").mock(
        return_value=httpx.Response(
            200,
            json={
                "data": [
                    {
                        "id": "vendor/model",
                        "name": "A model",
                        "context_length": 64000,
                        "pricing": {"prompt": "0.000000125", "completion": "0.0000005"},
                        "supported_parameters": ["tools", "structured_outputs"],
                        "architecture": {"input_modalities": ["text", "image"]},
                    },
                    {"id": "free", "pricing": {"prompt": "0", "completion": "0"}},
                    {
                        "id": "bad-prices",
                        "context_length": True,
                        "pricing": {"prompt": "NaN", "completion": "-0.01"},
                    },
                ]
            },
        )
    )
    models = await discover_models("openrouter", base, KEY)
    assert models[0]["input_price_per_million"] == "0.125000000"
    assert models[0]["output_price_per_million"] == "0.5000000"
    assert models[0]["tools"] is True and models[0]["vision"] is True
    assert models[0]["structured_outputs"] is True
    assert models[1]["input_price_per_million"] == "0"
    assert models[2]["input_price_per_million"] is None
    assert models[2]["output_price_per_million"] is None
    assert models[2]["context_length"] is None


@pytest.mark.asyncio
async def test_custom_catalog_does_not_relabel_other_or_unknown_currency_as_usd(respx_mock):
    respx_mock.get(BASE + "/models").mock(
        return_value=httpx.Response(
            200,
            json={
                "data": [
                    {
                        "id": "eur",
                        "pricing": {
                            "unit": "per_million_tokens",
                            "currency": "EUR",
                            "input": 5,
                            "output": 10,
                        },
                    },
                    {
                        "id": "unknown-currency",
                        "pricing": {"unit": "per_million_tokens", "input": 5, "output": 10},
                    },
                    {
                        "id": "usd",
                        "pricing": {
                            "unit": "per_million_tokens",
                            "currency": "USD",
                            "input": 5,
                            "output": 10,
                        },
                    },
                ]
            },
        )
    )
    models = await discover_models("llm_api", BASE, KEY)
    assert models[0]["input_price_per_million"] is None
    assert models[1]["input_price_per_million"] is None
    assert models[2]["input_price_per_million"] == "5"


@pytest.mark.parametrize("body", [b'{"data":[],"data":[]}', b'{"data":[],"value":NaN}'])
@pytest.mark.asyncio
async def test_ambiguous_or_nonfinite_json_is_not_a_valid_catalog(body, respx_mock):
    respx_mock.get(BASE + "/models").mock(return_value=httpx.Response(200, content=body))
    with pytest.raises(ProviderRequestError) as caught:
        await discover_models("openai", BASE, KEY)
    assert caught.value.code == "invalid_response"


@pytest.mark.asyncio
async def test_compressed_diagnostic_response_is_rejected_before_body_iteration(respx_mock):
    respx_mock.get(BASE + "/models").mock(
        return_value=httpx.Response(
            200,
            stream=httpx.ByteStream(gzip.compress(b'{"data":[]}')),
            headers={"content-encoding": "gzip"},
        )
    )
    with pytest.raises(ProviderRequestError) as caught:
        await discover_models("openai", BASE, KEY)
    assert caught.value.code == "invalid_response"


@pytest.mark.asyncio
async def test_catalog_cannot_return_credential_echoes_or_control_characters(respx_mock):
    respx_mock.get(BASE + "/models").mock(
        return_value=httpx.Response(
            200,
            json={
                "data": [
                    {"id": KEY},
                    {"id": "prefix-" + KEY},
                    {"id": "good", "name": "echo " + KEY},
                    {"id": "bad\u202ename"},
                    {"id": "x" * 129},
                    {"id": "new\nline"},
                ]
            },
        )
    )
    models = await discover_models("openai", BASE, KEY)
    assert [m["id"] for m in models] == ["good"]
    assert models[0]["name"] == "good"
    assert KEY not in json.dumps(models)


@pytest.mark.asyncio
async def test_header_secret_echoes_are_filtered_as_well(settings, respx_mock):
    base = "https://api.portkey.ai/v1"
    settings.LLM_ALLOWED_BASE_URLS = [base]
    route = respx_mock.get(base + "/models").mock(
        return_value=httpx.Response(
            200,
            json={
                "data": [
                    {"id": "virtual-fixture-value"},
                    {"id": "@integration/model"},
                ]
            },
        )
    )
    models = await discover_models(
        "portkey", base, KEY, extra_headers={"x-portkey-virtual-key": "virtual-fixture-value"}
    )
    assert [m["id"] for m in models] == ["@integration/model"]
    assert route.calls[0].request.headers["x-portkey-api-key"] == KEY
    assert "Authorization" not in route.calls[0].request.headers


@pytest.mark.parametrize(
    "status,code",
    [
        (401, "invalid_key"),
        (403, "access_denied"),
        (402, "quota_exceeded"),
        (429, "rate_limited"),
        (503, "provider_unavailable"),
        (400, "request_rejected"),
        (404, "not_found"),
    ],
)
@pytest.mark.asyncio
async def test_errors_never_echo_vendor_bodies_or_keys(status, code, respx_mock):
    respx_mock.get(BASE + "/models").mock(
        return_value=httpx.Response(status, json={"error": {"message": KEY, "code": [KEY]}})
    )
    with pytest.raises(ProviderRequestError) as caught:
        await discover_models("openai", BASE, KEY)
    assert caught.value.code == code
    assert KEY not in str(caught.value) and KEY not in repr(caught.value.__dict__)


@pytest.mark.parametrize(
    "details",
    [
        {"code": "insufficient_quota"},
        {"code": None, "type": "billing_not_active"},
        {"code": "rate_limit_exceeded", "type": "quota_exceeded"},
        {"code": "billing_hard_limit_reached", "type": "rate_limit_exceeded"},
    ],
)
@pytest.mark.asyncio
async def test_explicit_quota_error_is_distinguished_from_rate_limiting(respx_mock, details):
    respx_mock.get(BASE + "/models").mock(
        return_value=httpx.Response(429, json={"error": {**details, "message": KEY}})
    )
    with pytest.raises(ProviderRequestError) as caught:
        await discover_models("openai", BASE, KEY)
    assert caught.value.code == "quota_exceeded" and not caught.value.retryable


@pytest.mark.asyncio
async def test_redirect_is_not_followed_and_cannot_receive_credentials(respx_mock):
    respx_mock.get(BASE + "/models").mock(
        return_value=httpx.Response(302, headers={"Location": "https://evil.example/keys"})
    )
    target = respx_mock.get("https://evil.example/keys").mock(
        return_value=httpx.Response(200, json={"data": []})
    )
    with pytest.raises(ProviderRequestError) as caught:
        await discover_models("openai", BASE, KEY)
    assert caught.value.code == "redirect_not_allowed" and target.call_count == 0


@pytest.mark.asyncio
async def test_catalog_has_actual_byte_and_model_count_bounds(monkeypatch, respx_mock):
    monkeypatch.setattr(providers, "MAX_CATALOG_BYTES", 32)
    route = respx_mock.get(BASE + "/models").mock(
        return_value=httpx.Response(200, content=b"x" * 33)
    )
    with pytest.raises(ProviderRequestError) as caught:
        await discover_models("openai", BASE, KEY)
    assert caught.value.code == "response_too_large"
    monkeypatch.setattr(providers, "MAX_CATALOG_BYTES", 10000)
    monkeypatch.setattr(providers, "MAX_MODELS", 1)
    route.mock(return_value=httpx.Response(200, json={"data": [{"id": "one"}, {"id": "two"}]}))
    with pytest.raises(ProviderRequestError) as caught:
        await discover_models("openai", BASE, KEY)
    assert caught.value.code == "catalog_too_large"


@pytest.mark.asyncio
async def test_unsupported_model_list_does_not_claim_the_key_is_invalid(respx_mock):
    respx_mock.get(BASE + "/models").mock(return_value=httpx.Response(200, json={"other": []}))
    with pytest.raises(ProviderRequestError) as caught:
        await discover_models("openai", BASE, KEY)
    assert caught.value.code == "catalog_unavailable"
    assert "Enter a model ID" in caught.value.message


@pytest.mark.asyncio
async def test_timeouts_are_safe_retryable_and_do_not_echo_request_headers(respx_mock):
    respx_mock.get(BASE + "/models").mock(side_effect=httpx.ReadTimeout(KEY))
    with pytest.raises(ProviderRequestError) as caught:
        await discover_models("openai", BASE, KEY)
    assert caught.value.code == "timeout" and caught.value.retryable
    assert KEY not in str(caught.value)


@pytest.mark.asyncio
async def test_basic_check_does_not_claim_unprobed_capabilities(respx_mock):
    route = respx_mock.post(BASE + "/chat/completions").mock(
        return_value=httpx.Response(200, json=completion())
    )
    result = await probe_connection("openai", BASE, KEY, "model")
    assert result["ok"] and result["request_count"] == 1 and route.call_count == 1
    assert result["capabilities"]["usage"] is True
    assert result["capabilities"]["tools"] is False
    assert result["capabilities"]["structured_outputs"] is False
    assert result["capabilities"]["streaming"] is False
    assert KEY not in json.dumps(result)
    body = json.loads(route.calls[0].request.content)
    assert body["max_completion_tokens"] == 64
    assert "tools" not in body and "response_format" not in body


@pytest.mark.asyncio
async def test_optional_probes_verify_exact_json_and_tool_arguments_without_executing_tools(
    respx_mock,
):
    tool = completion(
        None,
        choices=[
            {
                "finish_reason": "tool_calls",
                "message": {
                    "role": "assistant",
                    "tool_calls": [
                        {
                            "id": "probe",
                            "type": "function",
                            "function": {
                                "name": "platform_connection_probe",
                                "arguments": '{"ok":true}',
                            },
                        }
                    ],
                },
            }
        ],
    )
    route = respx_mock.post(BASE + "/chat/completions").mock(
        side_effect=[
            httpx.Response(200, json=completion()),
            httpx.Response(200, json=completion('{"ok":true}')),
            httpx.Response(200, json=tool),
        ]
    )
    result = await probe_connection(
        "openai",
        BASE,
        KEY,
        "model",
        requested_capabilities={"tools": True, "structured_outputs": True},
    )
    assert result["capabilities"]["tools"] and result["capabilities"]["structured_outputs"]
    assert result["capabilities"]["strict_tools"] is False
    assert result["request_count"] == 3 and route.call_count == 3
    assert result["warnings"] == []


@pytest.mark.parametrize(
    "content",
    ['{"ok":"true"}', '{"ok":1}', '{"ok":true,"extra":1}', '{"ok":false,"ok":true}', "not json"],
)
@pytest.mark.asyncio
async def test_invalid_structured_probe_cannot_enable_schema_support(content, respx_mock):
    respx_mock.post(BASE + "/chat/completions").mock(
        side_effect=[
            httpx.Response(200, json=completion()),
            httpx.Response(200, json=completion(content)),
        ]
    )
    result = await probe_connection(
        "openai", BASE, KEY, "model", requested_capabilities={"structured_outputs": True}
    )
    assert result["capabilities"]["structured_outputs"] is False
    assert result["warnings"] == [
        {"capability": "structured_outputs", "code": "probe_not_verified"}
    ]


@pytest.mark.asyncio
async def test_unsupported_optional_feature_keeps_basic_connection_success(respx_mock):
    respx_mock.post(BASE + "/chat/completions").mock(
        side_effect=[
            httpx.Response(200, json=completion()),
            httpx.Response(400, json={"error": {"message": KEY}}),
        ]
    )
    result = await probe_connection(
        "openai", BASE, KEY, "model", requested_capabilities={"tools": True}
    )
    assert result["ok"] and result["capabilities"]["tools"] is False
    assert result["warnings"] == [{"capability": "tools", "code": "request_rejected"}]


@pytest.mark.parametrize(
    "changes",
    [
        {"choices": []},
        {"choices": [{"finish_reason": "length", "message": {"content": "OK"}}]},
        {"choices": [{"message": {"content": "", "refusal": "No"}}]},
    ],
)
@pytest.mark.asyncio
async def test_refusal_truncation_and_empty_response_are_not_a_valid_connection(
    changes, respx_mock
):
    respx_mock.post(BASE + "/chat/completions").mock(
        return_value=httpx.Response(200, json=completion(**changes))
    )
    with pytest.raises(ProviderRequestError) as caught:
        await probe_connection("openai", BASE, KEY, "model")
    assert caught.value.code == "invalid_response"


@pytest.mark.parametrize(
    "requested", [{"vision": True}, {"tools": "true"}, {"structured_outputs": 1}]
)
@pytest.mark.asyncio
async def test_probe_options_are_strict_and_do_not_send_requests(requested, respx_mock):
    with pytest.raises(ProviderRequestError) as caught:
        await probe_connection("openai", BASE, KEY, "model", requested_capabilities=requested)
    assert caught.value.code == "invalid_capabilities"
    assert not respx_mock.calls


@pytest.mark.parametrize("model", ["model with spaces", "<script>", KEY, "@integration/" + KEY])
@pytest.mark.asyncio
async def test_invalid_or_secret_model_ids_never_reach_a_provider_or_response(model, respx_mock):
    with pytest.raises(ProviderRequestError) as caught:
        await probe_connection("openai", BASE, KEY, model)
    assert caught.value.code == "invalid_model"
    assert KEY not in str(caught.value)
    assert not respx_mock.calls
