"""Content-free application diagnostics shared by web and worker.

Run inputs, checkpoints and owner-authorized event views have a different purpose
from production diagnostics. They must never be copied into this metadata channel.
"""

import json
import logging
import math
import re
import uuid
from typing import Any

import structlog
from opentelemetry import trace
from structlog.types import EventDict

_EVENT_CODES = frozenset(
    {
        "application_event",
        "runtime_log",
        "workflow_execution_failed",
        "outbox_worker_started",
        "outbox_cancelled",
        "outbox_capacity_deferred",
        "outbox_retry_scheduled",
        "outbox_heartbeat_retry",
        "external_operation_busy",
        "llm_reservation_recovered",
        "llm_reservation_recovery_failed",
        "llm_reservation_recovery_batch",
        "llm_reservation_recovery_batch_failed",
        "outbox_worker_stopped",
        "outbox_batch_processed",
        "outbox_heartbeat_failed",
        "outbox_task_failed",
        "outbox_lease_lost",
        "external_operation_heartbeat_failed",
        "external_provider_observation_failed",
        "llm_secret_refreshed",
        "llm_secret_rotated",
        "llm_secret_refresh_failed",
        "llm_secret_resolution_timeout",
        "retention_content_erased",
    }
)
_UUID_FIELDS = frozenset(
    {
        "workspace_id",
        "invocation_id",
        "run_id",
        "workflow_id",
        "operation_id",
        "message_id",
        "decision_id",
        "request_id",
    }
)
_NUMBER_FIELDS = frozenset(
    {
        "delay_seconds",
        "scanned",
        "would_release",
        "would_mark_unknown",
        "released",
        "marked_unknown",
        "skipped_active",
        "skipped_unverifiable",
        "skipped_changed",
        "errors",
        "owner_id",
        "organization_id",
        "count",
        "attempt",
        "attempts",
        "state_version",
        "duration_ms",
    }
)
_ENUM_FIELDS = {
    "action": {"released", "marked_unknown"},
    "level": {"debug", "info", "warning", "error", "critical", "exception"},
    "backend": {"env", "vault", "aws", "gcp"},
    "outcome": {"success", "timeout", "unavailable", "denied", "unknown", "failed"},
    "status": {
        "pending",
        "running",
        "waiting_human",
        "waiting_access",
        "completed",
        "failed",
        "cancelled",
        "intent_recorded",
        "claimed",
        "dispatching",
        "accepted",
        "outcome_unknown",
        "reconciling",
        "not_accepted_proven",
        "retry_authorized",
        "review_required",
        "held",
    },
}


def add_otel_context(_logger, _method_name, event_dict):
    """Inject only the opaque trace/span identifiers, never span attributes."""
    span = trace.get_current_span()
    if span.is_recording():
        context = span.get_span_context()
        event_dict["trace_id"] = format(context.trace_id, "032x")
        event_dict["span_id"] = format(context.span_id, "016x")
    return event_dict


def sanitize_metadata(_logger: Any, _method_name: str, event_dict: EventDict) -> EventDict:
    """A positive allow-list: unknown values and exception bodies are discarded.

    Removing only keys called ``password`` is insufficient: an HTTP exception,
    validation error or arbitrary log message can contain the whole request.
    This channel accepts registered event codes, opaque IDs and bounded counters.
    """
    event = event_dict.get("event")
    result: dict[str, Any] = {
        "event": event if isinstance(event, str) and event in _EVENT_CODES else "application_event"
    }
    for key, value in event_dict.items():
        if key in _UUID_FIELDS and isinstance(value, (str, uuid.UUID)):
            try:
                result[key] = str(uuid.UUID(str(value)))
            except (ValueError, AttributeError):
                pass
        elif key in _NUMBER_FIELDS and type(value) in (int, float):
            if 0 <= value <= 2**63 - 1 and math.isfinite(value):
                result[key] = value
        elif key in _ENUM_FIELDS and isinstance(value, str) and value in _ENUM_FIELDS[key]:
            result[key] = value
        elif key in {"trace_id", "span_id"} and isinstance(value, str):
            width = 32 if key == "trace_id" else 16
            if re.fullmatch(r"[0-9a-f]{" + str(width) + "}", value):
                result[key] = value
        elif key == "timestamp" and isinstance(value, str):
            if re.fullmatch(
                r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}"
                r"(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})",
                value,
            ):
                result[key] = value
        elif key == "error_type" and isinstance(value, str):
            # Class names, not messages or repr(exception). Limit to known bases.
            if value in {
                "ValueError",
                "TypeError",
                "RuntimeError",
                "TimeoutError",
                "OSError",
                "ConnectionError",
                "HTTPError",
                "HTTPStatusError",
                "OperationalError",
                "IntegrityError",
                "ExecutionLeaseLost",
                "CancellationRequested",
            }:
                result[key] = value
    exception = event_dict.get("exc_info")
    if isinstance(exception, tuple) and exception and isinstance(exception[0], type):
        result["error_present"] = True
    elif exception is True:
        result["error_present"] = True
    return result


class MetadataLogFormatter(logging.Formatter):
    """Never calls getMessage(), exception formatting or local-variable rendering."""

    def format(self, record: logging.LogRecord) -> str:
        fields = {
            "event": "runtime_log",
            "level": record.levelname.lower(),
            "exc_info": record.exc_info,
        }
        for name in _UUID_FIELDS | _NUMBER_FIELDS | _ENUM_FIELDS.keys():
            if hasattr(record, name):
                fields[name] = getattr(record, name)
        result = sanitize_metadata(None, "log", fields)
        return json.dumps(result, ensure_ascii=True, allow_nan=False, separators=(",", ":"))


def configure_logging() -> None:
    """Explicit configuration; importing this module has no global side effects."""
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            add_otel_context,
            sanitize_metadata,
            structlog.processors.JSONRenderer(),
        ],
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )
