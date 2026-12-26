"""Adversarial content stays outside production metadata and traces."""

import json
import logging
import math
import sys
import uuid

import pytest
import structlog

from src.core.logging import MetadataLogFormatter, configure_logging, sanitize_metadata
from src.core.privacy import minimize_model_parameters, minimize_ticket_input

MARKER = "PRIVATE_TICKET_MARKER_72e095"


def test_structured_metadata_excludes_body_headers_error_and_traceback_locals(capsys):
    previous = structlog.get_config()
    try:
        configure_logging()
        run_id = str(uuid.uuid4())
        try:
            local_secret = MARKER
            raise ValueError(local_secret)
        except ValueError:
            structlog.get_logger().bind(run_id=run_id).exception(
                "workflow_execution_failed",
                error=MARKER,
                payload={"text": MARKER},
                authorization="Bearer " + MARKER,
                input_data=MARKER,
                request=MARKER,
                stack_info=True,
                alias=MARKER,
            )
        output = capsys.readouterr().out
        assert MARKER not in output
        value = json.loads(output)
        assert value["run_id"] == run_id
        assert value["event"] == "workflow_execution_failed"
        assert value["error_present"] is True
        assert set(value) <= {"run_id", "event", "level", "timestamp", "error_present"}
    finally:
        structlog.configure(**previous)


def test_stdlib_formatter_never_renders_message_arguments_or_exception():
    class Untrusted:
        def __str__(self):
            raise AssertionError("Untrusted message must never be formatted")

    try:
        raise ValueError(MARKER)
    except ValueError:
        record = logging.LogRecord(
            "httpx", logging.ERROR, __file__, 1, Untrusted(), (MARKER,), sys.exc_info()
        )
    record.run_id = str(uuid.uuid4())
    output = MetadataLogFormatter().format(record)
    assert MARKER not in output
    assert json.loads(output)["error_present"] is True
    assert json.loads(output)["run_id"] == record.run_id


@pytest.mark.parametrize(
    "event",
    [MARKER, [MARKER], {"event": MARKER}, None],
    ids=["free_text", "list", "mapping", "none"],
)
def test_unknown_or_untrusted_event_is_not_a_free_text_channel(event):
    output = sanitize_metadata(None, "info", {"event": event, "ticket": MARKER})
    assert output == {"event": "application_event"}


def test_unbounded_nonfinite_or_unknown_metadata_is_omitted():
    value = sanitize_metadata(
        None,
        "info",
        {
            "event": "outbox_batch_processed",
            "count": 10**1000,
            "attempt": math.nan,
            "duration_ms": math.inf,
            "owner_id": -1,
            "status": MARKER,
            "error_type": MARKER,
            "run_id": MARKER,
            "trace_id": MARKER,
            "data": MARKER,
            "timestamp": "123456789012",
        },
    )
    assert value == {"event": "outbox_batch_processed"}


def test_configured_production_handler_uses_metadata_formatter(settings):
    assert settings.LOGGING["handlers"]["console"]["formatter"] == "metadata"
    assert settings.LOGGING["formatters"]["metadata"]["()"].endswith("MetadataLogFormatter")
    assert settings.LOGGING["loggers"]["django"]["propagate"] is False


def test_ticket_minimization_strips_unapproved_fields_and_masks_contacts():
    value = minimize_ticket_input(
        {
            "ticket_id": "ES-001",
            "subject": "Acceso de persona@example.test",
            "text": "Mi correo es persona@example.test y mi teléfono +34 612 345 678.",
            "authorization": MARKER,
            "customer_name": MARKER,
            "billing_account": MARKER,
        }
    )
    assert value["ticket_id"] == "ES-001"
    assert set(value) == {"ticket_id", "subject", "text"}
    assert "persona@example.test" not in str(value)
    assert "612" not in value["text"]
    assert MARKER not in str(value)
    assert "[email]" in value["text"] and "[phone]" in value["text"]


def test_model_minimization_handles_serialized_tool_inputs_and_outputs_without_mutation():
    arguments = {"lookup": ["josé@example.test", {"phone": 2025550147}], "limit": 25}
    result = {
        "josé@example.test": "+44 7700 900077",
        "other@example.test": "Useful context",
        "[email]": "Unrelated value",
    }
    parameters = {
        "model": "fixed-model",
        "messages": [
            {"role": "system", "content": "Redact owner@example.test"},
            {"role": "user", "content": "My number is +34 612 345 678"},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [{
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "lookup", "arguments": json.dumps(arguments)},
                }],
            },
            {"role": "tool", "content": json.dumps(result), "tool_call_id": "call_1"},
        ],
        "response_format": {"type": "json_schema", "json_schema": {"name": "registered"}},
    }
    original = json.dumps(parameters)

    outbound = minimize_model_parameters(parameters, required=True)

    assert json.dumps(parameters) == original
    assert outbound["model"] == "fixed-model"
    assert outbound["response_format"] == parameters["response_format"]
    system, user, assistant, tool = outbound["messages"]
    assert system["content"] == "Redact [email]"
    assert user["content"] == "My number is [phone]"
    call = assistant["tool_calls"][0]
    assert call["id"] == tool["tool_call_id"] == "call_1"
    assert call["function"]["name"] == "lookup"
    assert json.loads(call["function"]["arguments"]) == {
        "lookup": ["[email]", {"phone": "[phone]"}],
        "limit": 25,
    }
    assert json.loads(tool["content"]) == {
        "[email]#2": "[phone]",
        "[email]#3": "Useful context",
        "[email]": "Unrelated value",
    }


@pytest.mark.parametrize(
    "payload",
    [
        [],
        {},
        {"ticket_id": "../bad", "text": "Hello"},
        {"ticket_id": "ES-001", "text": " "},
        {"ticket_id": "ES-001", "text": "x" * 16_001},
        {"ticket_id": "ES-001", "text": "Hello", "subject": "x" * 501},
        {"ticket_id": "ES-001", "text": "Hello\x00world"},
        {"ticket_id": "ES-001", "text": {"text": MARKER}},
    ],
)
def test_ticket_minimization_rejects_invalid_or_unbounded_inputs(payload):
    with pytest.raises(ValueError) as error:
        minimize_ticket_input(payload)
    assert MARKER not in str(error.value)


def test_llm_failure_does_not_export_exception_message_or_stacktrace(monkeypatch):
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from src.agents import llm_service

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer("privacy-test")
    monkeypatch.setattr(llm_service.trace, "get_tracer", lambda *args, **kwargs: tracer)
    with pytest.raises(ValueError):
        with llm_service.safe_nova_span("llm.generate_structured", model="qwen2.5:3b"):
            raise ValueError(MARKER)
    spans = exporter.get_finished_spans()
    assert len(spans) == 1
    assert MARKER not in spans[0].to_json()
    assert not spans[0].events
    assert dict(spans[0].attributes) == {"model": "qwen2.5:3b", "operation.failed": True}
    assert spans[0].status.status_code.name == "ERROR"
    assert spans[0].status.description is None
    provider.shutdown()


@pytest.mark.parametrize(
    "event",
    [
        "outbox_cancelled",
        "outbox_capacity_deferred",
        "outbox_retry_scheduled",
        "outbox_heartbeat_retry",
        "outbox_lease_lost",
        "external_operation_busy",
        "llm_reservation_recovered",
        "llm_reservation_recovery_failed",
        "llm_reservation_recovery_batch",
        "llm_reservation_recovery_batch_failed",
    ],
)
def test_worker_recovery_metadata_keeps_counters_and_rejects_content(event):
    fields = {
        "event": event,
        "invocation_id": str(uuid.uuid4()),
        "action": "marked_unknown",
        "attempts": 3,
        "marked_unknown": 2,
        "errors": 0,
    }
    value = sanitize_metadata(
        None,
        "info",
        {
            **fields,
            "error": MARKER,
            "execution_token": str(uuid.uuid4()),
            "workspace_id": MARKER,
            "released": -1,
        },
    )
    assert value == fields
