"""Provider transport, typed message mapping and bounded completion handling."""

import copy
import json
import re
from collections.abc import AsyncGenerator, AsyncIterator, Sequence
from contextlib import aclosing, asynccontextmanager, contextmanager
from typing import Any, Generic, TypeVar, cast
from uuid import UUID

import httpx
from openai import AsyncOpenAI, OpenAIError
from openai.types.chat import ChatCompletionToolUnionParam
from opentelemetry import trace
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from src.core.privacy import minimize_model_parameters
from src.runtimes.clients import close_runtime_clients, runtime_client
from src.runtimes.schemas import RuntimeSpec
from src.runtimes.secrets import RuntimeConfigurationError
from src.usage.contracts import InvocationContext
from src.usage.transport import (
    ProviderTransportError,
    metered_completion,
    metered_stream,
    normalized_usage,
)

from .json_schema import strict_json_schema as _strict_json_schema
from .schemas import (
    AgentSpec,
    ChatMessage,
    ContentBlock,
    MessageRole,
    TextBlock,
    ToolCall,
    ToolResultBlock,
    ToolSpec,
    ToolUseBlock,
)
from .validation_feedback import safe_validation_issues

T = TypeVar("T", bound=BaseModel)
_llm_client: AsyncOpenAI | None = None
_tool_arguments = TypeAdapter(dict[str, Any])
_MAX_TOOL_CALLS = 128
_MAX_TOOL_ARGUMENT_BYTES = 256_000
_MAX_RESPONSE_ARGUMENT_BYTES = 1_000_000
_MAX_STRUCTURED_BYTES = 256_000
_CALL_ID = re.compile(r"^[A-Za-z0-9_.:/-]{1,128}$")
_TOOL_NAME = re.compile(r"^[a-z0-9_]{1,128}$")


class LLMResponseError(ValueError):
    """The provider refused, truncated or returned an invalid completion."""


class TokenUsage(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    prompt_tokens: int | None = Field(default=None, ge=0)
    completion_tokens: int | None = Field(default=None, ge=0)
    total_tokens: int | None = Field(default=None, ge=0)


class ToolResponseValidationError(LLMResponseError):
    """A repairable argument failure, without the rejected provider content."""

    code = "invalid_tool_arguments"

    def __init__(
        self,
        *,
        usage: TokenUsage,
        accounted_tokens: int | None,
        unknown_calls: int,
    ):
        super().__init__("Provider returned invalid tool arguments")
        self.usage = usage
        self.accounted_tokens = accounted_tokens
        self.unknown_calls = unknown_calls


class LLMResponse(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    content: str | None = None
    tool_calls: list[ToolCall] = Field(default_factory=list)
    usage: TokenUsage = Field(default_factory=TokenUsage)
    accounted_tokens: int | None = Field(default=None, ge=0)
    unknown_calls: int = Field(default=0, ge=0)

    def as_message(self) -> ChatMessage:
        return ChatMessage(
            role=MessageRole.ASSISTANT,
            content=self.content,
            tool_calls=self.tool_calls,
        )


class StructuredOutputValidationError(LLMResponseError):
    """A repairable schema failure with safe feedback and settled accounting."""

    code = "invalid_structured_output"

    def __init__(
        self,
        issues: Sequence[dict[str, Any]],
        *,
        usage: TokenUsage,
        accounted_tokens: int | None,
        unknown_calls: int,
    ):
        super().__init__("Provider returned an invalid structured result")
        self.issues = tuple(issues[:64])
        self.feedback = (
            "Return a JSON object matching the output schema. Validation issues: "
            + json.dumps(self.issues[:8], ensure_ascii=True, separators=(",", ":"))
        )[:2048]
        self.usage = usage
        self.accounted_tokens = accounted_tokens
        self.unknown_calls = unknown_calls


class StructuredLLMResponse(BaseModel, Generic[T]):
    model_config = ConfigDict(frozen=True, extra="forbid")
    result: T
    data: dict[str, Any]
    usage: TokenUsage = Field(default_factory=TokenUsage)
    accounted_tokens: int | None = Field(default=None, ge=0)
    unknown_calls: int = Field(default=0, ge=0)


def get_llm_client() -> AsyncOpenAI:
    global _llm_client
    if _llm_client is None:
        from django.conf import settings

        api_key = getattr(settings, "OPENAI_API_KEY", None) if settings.configured else None
        base_url = getattr(settings, "OPENAI_BASE_URL", None) if settings.configured else None
        _llm_client = AsyncOpenAI(
            api_key=api_key,
            base_url=base_url,
            timeout=60.0,
            max_retries=2,
            http_client=httpx.AsyncClient(
                trust_env=False,
                limits=httpx.Limits(max_connections=50, max_keepalive_connections=20),
                timeout=60.0,
            ),
        )
    return _llm_client


async def close_llm_client() -> None:
    """Called by ASGI lifespan and worker shutdown on their owning event loop."""
    global _llm_client
    try:
        if _llm_client is not None:
            client, _llm_client = _llm_client, None
            await client.close()
    finally:
        await close_runtime_clients()


def _validate_runtime(agent: AgentSpec, runtime: RuntimeSpec | None) -> None:
    if runtime is None:
        if agent.runtime_id is not None:
            raise RuntimeConfigurationError("Agent requires its assigned runtime")
        return
    if agent.runtime_id is None or str(agent.runtime_id) != str(runtime.id):
        raise RuntimeConfigurationError("Agent runtime does not match its assigned runtime")
    if not runtime.enabled:
        raise RuntimeConfigurationError("Runtime is disabled")
    if agent.model_name not in runtime.allowed_models:
        raise RuntimeConfigurationError("Model is not allowed by the assigned runtime")


@asynccontextmanager
async def _provider_client(agent: AgentSpec, runtime: RuntimeSpec | None):
    _validate_runtime(agent, runtime)
    if runtime is None:
        yield get_llm_client()
        return
    try:
        async with runtime_client(runtime) as client:
            yield client
    except OpenAIError as exc:
        # Vendor bodies/headers may echo credentials. Persist only a safe status.
        status = getattr(exc, "status_code", None)
        suffix = f" (HTTP {status})" if type(status) is int else ""
        raise LLMResponseError(f"Runtime provider request failed{suffix}") from None
    except ValidationError:
        raise LLMResponseError("Runtime provider returned invalid typed data") from None


def _completion_parameters(
    agent: AgentSpec, runtime: RuntimeSpec | None, max_output_tokens: int
) -> dict[str, Any]:
    _validate_runtime(agent, runtime)
    parameters: dict[str, Any] = {"model": agent.model_name}
    token_parameter = (
        runtime.capabilities.token_limit_parameter if runtime else "max_completion_tokens"
    )
    parameters[token_parameter] = max_output_tokens
    if runtime is None or runtime.capabilities.temperature:
        parameters["temperature"] = agent.temperature
    return parameters


def _require_capability(runtime: RuntimeSpec | None, name: str) -> None:
    if runtime is not None and not getattr(runtime.capabilities, name):
        raise RuntimeConfigurationError(f"Runtime does not support {name}")


@contextmanager
def safe_nova_span(name: str, **attributes: str | int | float | bool):
    """Use inside the awaited operation, never as a sync coroutine decorator."""
    with trace.get_tracer(__name__).start_as_current_span(
        name, record_exception=False, set_status_on_exception=False
    ) as span:
        for key, value in attributes.items():
            span.set_attribute(key, value)
        try:
            yield span
        except Exception:
            span.set_attribute("operation.failed", True)
            span.set_status(trace.Status(trace.StatusCode.ERROR))
            raise


def _map_tools_to_openai_spec(
    tools: Sequence[ToolSpec], *, strict: bool = True
) -> list[ChatCompletionToolUnionParam]:
    mapped = []
    for tool in tools:
        function: dict[str, Any] = {
            "name": tool.name,
            "description": tool.description,
            "parameters": (
                _strict_json_schema(tool.parameters_schema)
                if strict
                else copy.deepcopy(tool.parameters_schema)
            ),
        }
        if strict:
            function["strict"] = True
        mapped.append(
            {
                "type": "function",
                "function": function,
            }
        )
    return cast(list[ChatCompletionToolUnionParam], mapped)


def _map_history_to_openai_messages(
    history: Sequence[ChatMessage | ContentBlock],
) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []
    for block in history:
        if isinstance(block, ChatMessage):
            message = block
        elif isinstance(block, TextBlock):
            message = ChatMessage(role=block.role, content=block.text)
        elif isinstance(block, ToolUseBlock):
            message = ChatMessage(
                role=MessageRole.ASSISTANT,
                tool_calls=[
                    ToolCall(id=block.tool_use_id, name=block.name, arguments=block.arguments)
                ],
            )
        elif isinstance(block, ToolResultBlock):
            message = ChatMessage(
                role=MessageRole.TOOL,
                tool_call_id=block.tool_use_id,
                content=block.content,
            )
        else:
            raise TypeError("History entries must be ChatMessage or typed content blocks")
        mapped: dict[str, Any] = {"role": message.role.value, "content": message.content}
        if message.tool_calls:
            mapped["tool_calls"] = [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {
                        "name": call.name,
                        "arguments": json.dumps(call.arguments, allow_nan=False),
                    },
                }
                for call in message.tool_calls
            ]
        if message.tool_call_id is not None:
            mapped["tool_call_id"] = message.tool_call_id
        messages.append(mapped)
    return messages


def _build_messages(
    agent_spec: AgentSpec,
    prompt: str,
    history: Sequence[ChatMessage | ContentBlock] | None,
) -> list[dict[str, Any]]:
    if history is not None and len(history) > 200:
        raise ValueError("Conversation exceeds 200 messages")
    mapped = _map_history_to_openai_messages(history or [])
    if mapped and mapped[0]["role"] == "system":
        if mapped[0]["content"] != agent_spec.system_prompt:
            raise ValueError("History cannot override the agent system prompt")
        mapped = mapped[1:]
    if any(message["role"] == "system" for message in mapped):
        raise ValueError("System messages are only allowed at the start")
    messages = [{"role": "system", "content": agent_spec.system_prompt}, *mapped]
    if prompt or not mapped:
        messages.append({"role": "user", "content": prompt})
    if len(json.dumps(messages, ensure_ascii=False).encode()) > 1_000_000:
        raise ValueError("Conversation exceeds the request size limit")
    return messages


def _check_output_limit(max_output_tokens: int) -> None:
    if type(max_output_tokens) is not int or not 1 <= max_output_tokens <= 32_768:
        raise ValueError("max_output_tokens must be between 1 and 32768")


def _completion_message(response: Any) -> Any:
    if not response.choices:
        raise LLMResponseError("Provider returned no completion choices")
    choice = response.choices[0]
    if choice.finish_reason not in ("stop", "tool_calls"):
        raise LLMResponseError("Provider completion did not finish successfully")
    message = choice.message
    if getattr(message, "refusal", None):
        raise LLMResponseError("Provider refused the request")
    if message.content is not None and not isinstance(message.content, str):
        raise LLMResponseError("Provider returned invalid completion content")
    return message


def _usage(response: Any) -> TokenUsage:
    return TokenUsage(**(normalized_usage(response) or {}))


def _tool_calls(
    message: Any,
    *,
    allowed_names: set[str] | None,
    usage: TokenUsage,
    accounted_tokens: int | None,
    unknown_calls: int,
) -> list[ToolCall]:
    raw_calls = [] if message.tool_calls is None else message.tool_calls
    if not isinstance(raw_calls, list):
        raise LLMResponseError("Provider returned an invalid tool call list")
    if len(raw_calls) > _MAX_TOOL_CALLS:
        raise LLMResponseError("Provider returned too many tool calls")
    seen: set[str] = set()
    total_bytes = 0
    # Check the entire envelope first. A malformed argument cannot make a
    # forbidden metadata shape look repairable or hide a duplicate call ID.
    for call in raw_calls:
        call_id = getattr(call, "id", None)
        function = getattr(call, "function", None)
        name = getattr(function, "name", None)
        if (
            getattr(call, "type", None) != "function"
            or not isinstance(call_id, str)
            or _CALL_ID.fullmatch(call_id) is None
            or not isinstance(name, str)
            or _TOOL_NAME.fullmatch(name) is None
        ):
            raise LLMResponseError("Provider returned invalid tool call metadata")
        if call_id in seen:
            raise LLMResponseError("Provider returned duplicate tool call identifiers")
        if allowed_names is not None and name not in allowed_names:
            raise LLMResponseError("Provider requested a tool that is not allowed")
        seen.add(call_id)
        raw = getattr(function, "arguments", None)
        if isinstance(raw, str):
            try:
                size = len(raw.encode("utf-8"))
            except UnicodeEncodeError:
                raise LLMResponseError("Provider returned invalid tool call encoding") from None
            total_bytes += size
            if size > _MAX_TOOL_ARGUMENT_BYTES or total_bytes > _MAX_RESPONSE_ARGUMENT_BYTES:
                raise LLMResponseError("Provider tool arguments exceed the response size limit")
    calls = []
    for call in raw_calls:
        try:
            arguments = _tool_arguments.validate_json(call.function.arguments, strict=True)
            # The JSON decoder can represent non-finite numbers inside Any.
            # Reject them before they can enter checkpoints or tool adapters.
            json.dumps(arguments, allow_nan=False)
        except (ValidationError, TypeError, ValueError, RecursionError):
            raise ToolResponseValidationError(
                usage=usage,
                accounted_tokens=accounted_tokens,
                unknown_calls=unknown_calls,
            ) from None
        calls.append(ToolCall(id=call.id, name=call.function.name, arguments=arguments))
    return calls


async def _create_completion(
    client: AsyncOpenAI,
    parameters: dict[str, Any],
    runtime: RuntimeSpec | None,
    invocation_context: InvocationContext | None,
    max_output_tokens: int,
    operation: str,
    agent_spec: AgentSpec | None = None,
) -> tuple[Any, int | None, int]:
    if invocation_context is None:
        return await client.chat.completions.create(**minimize_model_parameters(parameters)), None, 0
    accounted = unknown = 0
    destinations: list[tuple[str | None, RuntimeSpec | None]] = [(None, runtime)]
    # Once tools have contributed to this conversation, keep it on the original
    # destination. A provider outage must never restart a partially acted-on turn.
    if runtime is not None and agent_spec is not None and _route_is_safe(parameters):
        destinations.extend(
            (target.model_name, target.runtime) for target in runtime.fallback_specs
        )
    for index, (model, destination) in enumerate(destinations):
        request = (
            _routed_parameters(parameters, agent_spec, destination, model, max_output_tokens)
            if model is not None and agent_spec is not None and destination is not None
            else parameters
        )
        try:
            if index == 0:
                result = await metered_completion(
                    client,
                    request,
                    invocation_context,
                    runtime_id=UUID(destination.id) if destination else None,
                    provider=(destination.provider_id or destination.profile)
                    if destination
                    else "openai",
                    max_output_tokens=max_output_tokens,
                    operation=operation,
                )
            else:
                assert destination is not None
                async with runtime_client(destination) as backup:
                    result = await metered_completion(
                        backup,
                        request,
                        invocation_context,
                        runtime_id=UUID(destination.id),
                        provider=destination.provider_id or destination.profile,
                        max_output_tokens=max_output_tokens,
                        operation=operation,
                    )
        except ProviderTransportError as exc:
            accounted += exc.accounted_tokens
            unknown += exc.unknown_calls
            if index + 1 < len(destinations) and _can_fail_over(exc):
                continue
            raise ProviderTransportError(
                exc.code, accounted, unknown, response_started=exc.response_started
            ) from None
        return result.response, accounted + result.accounted_tokens, unknown + result.unknown_calls
    raise AssertionError("Unreachable fallback route")


def _route_is_safe(parameters: dict[str, Any]) -> bool:
    return not any(
        message.get("role") == "tool" or message.get("tool_calls")
        for message in parameters.get("messages", [])
    )


def _can_fail_over(error: ProviderTransportError) -> bool:
    if error.response_started:
        return False
    return error.code in {"connection_error", "timeout", "http_429"} or (
        error.code.startswith("http_")
        and error.code[5:].isdigit()
        and 500 <= int(error.code[5:]) <= 599
    )


def _routed_parameters(
    parameters: dict[str, Any],
    agent: AgentSpec,
    runtime: RuntimeSpec,
    model_name: str,
    max_output_tokens: int,
) -> dict[str, Any]:
    routed_agent = agent.model_copy(
        update={"runtime_id": UUID(runtime.id), "model_name": model_name}
    )
    result = {
        key: value
        for key, value in parameters.items()
        if key
        not in {"model", "temperature", "max_tokens", "max_completion_tokens", "stream_options"}
    }
    result.update(_completion_parameters(routed_agent, runtime, max_output_tokens))
    if result.get("stream") and runtime.capabilities.usage:
        result["stream_options"] = {"include_usage": True}
    return result


@asynccontextmanager
async def _route_client(primary: AsyncOpenAI, runtime: RuntimeSpec | None, index: int):
    if index == 0:
        yield primary
    else:
        assert runtime is not None
        async with runtime_client(runtime) as backup:
            yield backup


async def _routed_metered_stream(
    client: AsyncOpenAI,
    parameters: dict[str, Any],
    runtime: RuntimeSpec | None,
    context: InvocationContext,
    agent: AgentSpec,
    max_output_tokens: int,
) -> AsyncGenerator[Any, None]:
    destinations: list[tuple[str | None, RuntimeSpec | None]] = [(None, runtime)]
    if runtime is not None and _route_is_safe(parameters):
        destinations.extend(
            (target.model_name, target.runtime) for target in runtime.fallback_specs
        )
    accounted = unknown = 0
    for index, (model, destination) in enumerate(destinations):
        request = (
            _routed_parameters(parameters, agent, destination, model, max_output_tokens)
            if model is not None and destination is not None
            else parameters
        )
        saw_chunk = False
        try:
            async with _route_client(client, destination, index) as selected:
                chunks = metered_stream(
                    selected,
                    request,
                    context,
                    runtime_id=UUID(destination.id) if destination else None,
                    provider=(destination.provider_id or destination.profile)
                    if destination
                    else "openai",
                    max_output_tokens=max_output_tokens,
                )
                async with aclosing(chunks):
                    async for chunk in chunks:
                        saw_chunk = True
                        yield chunk
        except ProviderTransportError as exc:
            accounted += exc.accounted_tokens
            unknown += exc.unknown_calls
            if not saw_chunk and index + 1 < len(destinations) and _can_fail_over(exc):
                continue
            raise ProviderTransportError(
                exc.code, accounted, unknown, response_started=saw_chunk or exc.response_started
            ) from None
        return


class LLMService:
    """Direct calls remain unmetered; platform workflow execution supplies context."""

    async def generate_with_tools(
        self,
        agent_spec: AgentSpec,
        prompt: str = "",
        tools: list[ToolSpec] | None = None,
        context_history: list[ChatMessage | ContentBlock] | None = None,
        *,
        max_output_tokens: int = 1024,
        runtime: RuntimeSpec | None = None,
        invocation_context: InvocationContext | None = None,
    ) -> LLMResponse:
        _check_output_limit(max_output_tokens)
        messages = _build_messages(agent_spec, prompt, context_history)
        parameters = _completion_parameters(agent_spec, runtime, max_output_tokens)
        parameters["messages"] = messages
        if tools or any(
            message.get("tool_calls") or message["role"] == "tool" for message in messages
        ):
            _require_capability(runtime, "tools")
        if tools:
            parameters["tools"] = _map_tools_to_openai_spec(
                tools, strict=runtime is None or runtime.capabilities.strict_tools
            )
        with safe_nova_span("llm.generate_with_tools", model=agent_spec.model_name):
            async with _provider_client(agent_spec, runtime) as client:
                response, accounted, unknown = await _create_completion(
                    client,
                    parameters,
                    runtime,
                    invocation_context,
                    max_output_tokens,
                    "tools",
                    agent_spec,
                )
                message = _completion_message(response)
                usage = _usage(response)
                calls = _tool_calls(
                    message,
                    allowed_names={tool.name for tool in tools} if tools is not None else None,
                    usage=usage,
                    accounted_tokens=accounted,
                    unknown_calls=unknown,
                )
                if message.content is None and not calls:
                    raise LLMResponseError("Provider returned an empty completion")
                return LLMResponse(
                    content=message.content,
                    tool_calls=calls,
                    usage=usage,
                    accounted_tokens=accounted,
                    unknown_calls=unknown,
                )

    async def generate_structured(
        self,
        agent_spec: AgentSpec,
        prompt: str,
        target_schema: type[T],
        context_history: list[ChatMessage | ContentBlock] | None = None,
        *,
        max_output_tokens: int = 1024,
        runtime: RuntimeSpec | None = None,
        invocation_context: InvocationContext | None = None,
    ) -> T:
        response = await self.generate_structured_response(
            agent_spec,
            prompt,
            target_schema,
            context_history,
            max_output_tokens=max_output_tokens,
            runtime=runtime,
            invocation_context=invocation_context,
        )
        return response.result

    async def generate_structured_response(
        self,
        agent_spec: AgentSpec,
        prompt: str,
        target_schema: type[T],
        context_history: list[ChatMessage | ContentBlock] | None = None,
        *,
        max_output_tokens: int = 1024,
        runtime: RuntimeSpec | None = None,
        invocation_context: InvocationContext | None = None,
    ) -> StructuredLLMResponse[T]:
        _check_output_limit(max_output_tokens)
        messages = _build_messages(agent_spec, prompt, context_history)
        parameters = _completion_parameters(agent_spec, runtime, max_output_tokens)
        _require_capability(runtime, "structured_outputs")
        parameters["messages"] = messages
        domain_schema = target_schema.model_json_schema()
        schema = _strict_json_schema(domain_schema)
        if schema.get("type") != "object":
            raise ValueError("Structured output schemas must have an object root")
        parameters["response_format"] = {
            "type": "json_schema",
            "json_schema": {
                "name": target_schema.__name__,
                "strict": True,
                "schema": schema,
            },
        }
        with safe_nova_span("llm.generate_structured", model=agent_spec.model_name):
            async with _provider_client(agent_spec, runtime) as client:
                response, accounted, unknown = await _create_completion(
                    client,
                    parameters,
                    runtime,
                    invocation_context,
                    max_output_tokens,
                    "structured",
                    agent_spec,
                )
                message = _completion_message(response)
                raw_calls = getattr(message, "tool_calls", None)
                if raw_calls is not None and raw_calls != []:
                    raise LLMResponseError("Structured completions cannot request tools")
                if response.choices[0].finish_reason != "stop":
                    raise LLMResponseError("Structured completion did not finish successfully")
                content = message.content
                if content is None:
                    raise LLMResponseError("Provider returned no structured content")
                try:
                    content_size = len(content.encode("utf-8"))
                except UnicodeEncodeError:
                    raise LLMResponseError(
                        "Provider returned invalid structured encoding"
                    ) from None
                if content_size > _MAX_STRUCTURED_BYTES:
                    raise LLMResponseError("Structured result exceeds the response size limit")
                usage = _usage(response)
                try:
                    # Pydantic's JSON serializer can turn NaN inside Any into
                    # null. Check the wire object before that normalization.
                    wire_data = _tool_arguments.validate_json(content, strict=True)
                    try:
                        json.dumps(wire_data, allow_nan=False)
                    except (TypeError, ValueError, RecursionError):
                        raise StructuredOutputValidationError(
                            [{"code": "invalid_json_result", "path": []}],
                            usage=usage,
                            accounted_tokens=accounted,
                            unknown_calls=unknown,
                        ) from None
                    result = target_schema.model_validate_json(content, strict=True, extra="forbid")
                except ValidationError as exc:
                    raise StructuredOutputValidationError(
                        safe_validation_issues(exc, domain_schema),
                        usage=usage,
                        accounted_tokens=accounted,
                        unknown_calls=unknown,
                    ) from None
                except StructuredOutputValidationError:
                    raise
                except Exception:
                    raise LLMResponseError(
                        "Structured output validation failed internally"
                    ) from None
                try:
                    data = result.model_dump(mode="json", by_alias=True)
                except Exception:
                    # A custom serializer is trusted application code; its
                    # failure is terminal and must not echo provider values.
                    raise LLMResponseError("Structured result could not be serialized") from None
                if not isinstance(data, dict):
                    raise LLMResponseError("Structured result must serialize to a JSON object")
                try:
                    encoded = json.dumps(data, allow_nan=False, ensure_ascii=False).encode("utf-8")
                except (TypeError, ValueError, RecursionError, UnicodeError):
                    raise LLMResponseError(
                        "Structured result violates its serialization contract"
                    ) from None
                if len(encoded) > _MAX_STRUCTURED_BYTES:
                    raise LLMResponseError("Structured result exceeds the response size limit")
                try:
                    roundtrip = target_schema.model_validate_json(
                        encoded, strict=True, extra="forbid"
                    )
                    roundtrip_data = roundtrip.model_dump(mode="json", by_alias=True)
                    if roundtrip_data != data:
                        raise ValueError("Unstable structured serialization")
                except Exception:
                    # Registered schemas must have stable, pure validation and
                    # serialization. A serializer cannot change the contract.
                    raise LLMResponseError(
                        "Structured result violates its serialization contract"
                    ) from None
                return StructuredLLMResponse(
                    result=result,
                    data=data,
                    usage=usage,
                    accounted_tokens=accounted,
                    unknown_calls=unknown,
                )

    async def stream_raw(
        self,
        agent_spec: AgentSpec,
        prompt: str,
        context_history: list[ChatMessage | ContentBlock] | None = None,
        *,
        max_output_tokens: int = 1024,
        runtime: RuntimeSpec | None = None,
        invocation_context: InvocationContext | None = None,
    ) -> AsyncIterator[str]:
        _check_output_limit(max_output_tokens)
        messages = _build_messages(agent_spec, prompt, context_history)
        parameters = _completion_parameters(agent_spec, runtime, max_output_tokens)
        _require_capability(runtime, "streaming")
        parameters.update(messages=messages, stream=True)
        if (runtime is not None and runtime.capabilities.usage) or (
            runtime is None and invocation_context is not None
        ):
            parameters["stream_options"] = {"include_usage": True}
        with safe_nova_span("llm.stream_raw", model=agent_spec.model_name):
            async with _provider_client(agent_spec, runtime) as client:
                if invocation_context is not None:
                    chunks = _routed_metered_stream(
                        client,
                        parameters,
                        runtime,
                        invocation_context,
                        agent_spec,
                        max_output_tokens,
                    )
                    async with aclosing(chunks):
                        async for chunk in chunks:
                            text = _stream_content(chunk)
                            if text:
                                yield text
                    return
                stream = await client.chat.completions.create(**minimize_model_parameters(parameters))
                try:
                    async for chunk in stream:
                        text = _stream_content(chunk)
                        if text:
                            yield text
                finally:
                    await stream.close()


def _stream_content(chunk: Any) -> str | None:
    if not chunk.choices:
        return None
    choice = chunk.choices[0]
    if choice.finish_reason in ("length", "content_filter"):
        raise LLMResponseError(f"Stream did not finish: {choice.finish_reason}")
    return choice.delta.content
