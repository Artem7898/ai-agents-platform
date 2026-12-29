"""Explicit minimization and scoped retention, independent of content diagnostics.

This does not pretend to erase independent providers, search caches, exported
files or backups. Keep their retention/deletion inventories in the runbook.
"""

import json
import re
from datetime import timedelta
from typing import Any

from django.conf import settings
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

_TERMINAL = frozenset({"completed", "failed", "cancelled"})
_EMAIL = re.compile(
    r"(?<![\w.+-])[\w.+-]{1,128}@[\w-]{1,63}(?:\.[\w-]{1,63}){1,8}(?![\w-])",
    re.UNICODE,
)
_PHONE = re.compile(r"(?<!\w)\+?\d(?:[ .()-]{0,3}\d){7,14}(?!\w)")
_TICKET_ID = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")
_PHONE_FIELDS = frozenset(
    {"phone", "phonenumber", "mobile", "mobilenumber", "telephone", "telephonenumber", "tel"}
)


def mask_contacts(text: str) -> str:
    """Mask recognizable email addresses and phone-like numbers, without a lookup table."""
    return _PHONE.sub("[phone]", _EMAIL.sub("[email]", text))


def _mask_json_contacts(value: Any, field: str = "") -> Any:
    if isinstance(value, str):
        return mask_contacts(value)
    if isinstance(value, list):
        return [_mask_json_contacts(item, field) for item in value]
    if isinstance(value, dict):
        masked: dict[str, Any] = {}
        aliases: dict[str, int] = {}
        for key, content in value.items():
            safe_key = mask_contacts(key)
            if safe_key != key:
                # Preserve distinct entries when several contact-valued keys mask alike.
                suffix = aliases.get(safe_key, 0) + 1
                replacement = safe_key if suffix == 1 else f"{safe_key}#{suffix}"
                while replacement in value or replacement in masked:
                    suffix += 1
                    replacement = f"{safe_key}#{suffix}"
                aliases[safe_key] = suffix
                safe_key = replacement
            masked[safe_key] = _mask_json_contacts(content, key)
        return masked
    if type(value) is int and field.lower().replace("-", "").replace("_", "") in _PHONE_FIELDS:
        return "[phone]" if _PHONE.fullmatch(str(value)) else value
    return value


def _mask_model_text(text: str) -> str:
    if text.lstrip().startswith(("{", "[", '"')):
        try:
            decoded = json.loads(text)
        except json.JSONDecodeError:
            pass
        else:
            masked = _mask_json_contacts(decoded)
            if masked != decoded:
                return json.dumps(masked, ensure_ascii=False)
            return text
    return mask_contacts(text)


def minimize_model_parameters(
    parameters: dict[str, Any], *, required: bool = False
) -> dict[str, Any]:
    """Mask provider-bound conversation data without changing checkpoints or model contracts."""
    if not required and not (
        settings.configured and getattr(settings, "LLM_MASK_CONTACTS_FOR_ALL_CALLS", False)
    ):
        return parameters
    messages = []
    try:
        for original in parameters["messages"]:
            message = dict(original)
            if message.get("content") is not None:
                message["content"] = _mask_model_text(message["content"])
            if message.get("tool_calls"):
                message["tool_calls"] = [
                    {
                        **call,
                        "function": {
                            **call["function"],
                            "arguments": _mask_model_text(call["function"]["arguments"]),
                        },
                    }
                    for call in message["tool_calls"]
                ]
            messages.append(message)
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError):
        raise ValueError("Model request cannot be safely prepared") from None
    return {**parameters, "messages": messages}


def minimize_ticket_input(payload: dict) -> dict[str, str]:
    """V2 input only: preserve stable identity, bound text, omit all other fields.

    Regex masking is a small baseline, not a complete DLP implementation: names,
    free-form addresses and customer-specific identifiers still require policy.
    """
    if not isinstance(payload, dict):
        raise ValueError("Ticket input must be an object")
    ticket_id = payload.get("ticket_id")
    if not isinstance(ticket_id, str) or _TICKET_ID.fullmatch(ticket_id) is None:
        raise ValueError("Ticket identity is invalid")
    result = {"ticket_id": ticket_id}
    for name, limit in (("subject", 500), ("text", 16_000)):
        value = payload.get(name, "")
        if not isinstance(value, str) or len(value) > limit:
            raise ValueError("Ticket text exceeds the supported bounds")
        if any(ord(char) < 32 and char not in "\r\n\t" for char in value):
            raise ValueError("Ticket text contains unsupported control characters")
        result[name] = mask_contacts(value)
    if not result["text"].strip():
        raise ValueError("Ticket text is required")
    return result


def unsettled_llm_reservations():
    """Token settlement alone may leave a separate trial cost hold outstanding."""
    from src.usage.models import LLMInvocation

    return LLMInvocation.objects.filter(
        Q(reservation_active=True) | Q(trial_cost_reservation_active=True)
    )


def _safe_to_erase(run, cutoff) -> bool:
    if (
        run.status not in _TERMINAL
        or run.updated_at >= cutoff
        or run.execution_token is not None
        or run.lease_expires_at is not None
    ):
        return False
    if run.commands.filter(status__in=["pending", "processing"]).exists():
        return False
    if run.external_operations.exclude(
        state="accepted",
        lease_token__isnull=True,
        lease_expires_at__isnull=True,
        pending_decision__isnull=True,
    ).exists():
        return False
    if unsettled_llm_reservations().filter(run_id=run.pk).exists():
        return False
    return True


def erase_locked_run_content(run, *, cutoff, operator):
    """Clear content inside a caller-owned transaction holding the run row lock."""
    from src.core.models import ContentErasure
    from src.runs.models import OutboxMessage, RunEvent, WorkflowRun
    from src.triage.models import TriageHandoff

    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError("Run-content erasure requires a transaction")
    if ContentErasure.objects.filter(run=run).exists() or not _safe_to_erase(run, cutoff):
        return False
    ContentErasure.objects.create(run=run, operator=operator, cutoff=cutoff)
    TriageHandoff.objects.filter(run=run).delete()
    WorkflowRun.objects.filter(pk=run.pk).update(
        input_data={},
        output_data=None,
        events=[],
        checkpoint={},
        workflow_snapshot={},
        agent_snapshots={},
        runtime_snapshots={},
        output_schema_snapshots={},
    )
    RunEvent.objects.filter(run_id=run.pk).update(payload={}, context_snapshot=None)
    # Metadata and globally unique dedupe_key remain untouched.
    OutboxMessage.objects.filter(run_id=run.pk).filter(
        Q(status="completed") | Q(status="failed")
    ).update(payload={}, last_error="")
    return True


def eligible_run_content(runs, cutoff):
    """Return terminal candidates that still require a lock-time recheck."""
    from src.runs.models import OutboxMessage
    from src.side_effects.models import ExternalOperation

    query = runs.filter(
        status__in=_TERMINAL,
        updated_at__lt=cutoff,
        content_erasure__isnull=True,
        execution_token__isnull=True,
        lease_expires_at__isnull=True,
    )
    query = (
        query.exclude(
            Exists(
                OutboxMessage.objects.filter(
                    run_id=OuterRef("pk"), status__in=["pending", "processing"]
                )
            )
        )
        .exclude(
            Exists(
                ExternalOperation.objects.filter(run_id=OuterRef("pk")).exclude(
                    state="accepted",
                    lease_token__isnull=True,
                    lease_expires_at__isnull=True,
                    pending_decision__isnull=True,
                )
            )
        )
        .exclude(Exists(unsettled_llm_reservations().filter(run_id=OuterRef("pk"))))
    )
    return query


def erase_run_content(
    *,
    retention_days: int,
    limit: int = 100,
    apply: bool = False,
    owner_id: int | None = None,
    operator=None,
    now=None,
) -> dict[str, Any]:
    """Review candidates; ``apply=True`` is a distinct explicit operation.

    Locks the run just like execution commands; erases only bounded completed
    records in one run transaction. Operation/receipt identity and deduplication
    keys are retained, so retention cannot manufacture a new external operation.
    """
    from src.core.models import ContentErasure
    from src.runs.models import WorkflowRun

    if type(retention_days) is not int or not 1 <= retention_days <= 36_500:
        raise ValueError("Retention days must be between 1 and 36500")
    if type(limit) is not int or not 1 <= limit <= 1000:
        raise ValueError("Batch limit must be between 1 and 1000")
    if owner_id is not None and (type(owner_id) is not int or owner_id < 1):
        raise ValueError("Owner ID must be a positive integer")
    if apply and (operator is None or not operator.is_active or not operator.is_staff):
        raise ValueError("Applying retention requires an active staff operator")
    cutoff = (now or timezone.now()) - timedelta(days=retention_days)
    owner_scope = Q()
    if owner_id is not None:
        owner_scope = Q(workflow__owner_id=owner_id) & (
            Q(billing_owner_id=owner_id) | Q(billing_owner_id__isnull=True)
        )
    query = eligible_run_content(WorkflowRun.objects.filter(owner_scope), cutoff)
    ids = list(query.order_by("updated_at", "id").values_list("id", flat=True)[:limit])
    eligible: list[str] = []
    erased: list[str] = []
    protected = 0
    for run_id in ids:
        with transaction.atomic():
            run = WorkflowRun.objects.select_for_update().filter(owner_scope, pk=run_id).first()
            if (
                run is None
                or ContentErasure.objects.filter(run=run).exists()
                or not _safe_to_erase(run, cutoff)
            ):
                protected += 1
                continue
            eligible.append(str(run.pk))
            if not apply:
                continue
            erase_locked_run_content(run, cutoff=cutoff, operator=operator)
            erased.append(str(run.pk))
    return {
        "scope": "run_content_only",
        "policy_version": "run-content-v1",
        "mode": "apply" if apply else "dry_run",
        "owner_id": owner_id,
        "operator_id": getattr(operator, "pk", None) if apply else None,
        "cutoff": cutoff.isoformat(),
        "retention_days": retention_days,
        "batch_limit": limit,
        "examined": len(ids),
        "eligible": eligible,
        "erased": erased,
        "protected": protected,
        "retained": ["deduplication_keys", "receipt_ledgers", "accounting", "event_metadata"],
        "outside_scope": ["provider_payloads", "exports", "search_indexes", "caches", "backups"],
    }


def run_diagnostics(run_id, *, event_limit: int = 100) -> dict[str, Any]:
    """Host-admin diagnostic export with metadata only; never use API event bodies."""
    from src.runs.models import RunEvent, WorkflowRun
    from src.runs.schemas import EventType, RunStatus

    if type(event_limit) is not int or not 1 <= event_limit <= 1000:
        raise ValueError("Event limit must be between 1 and 1000")
    run = WorkflowRun.objects.get(pk=run_id)
    known_types = {kind.value for kind in EventType}
    known_statuses = {status.value for status in RunStatus}
    events = list(
        RunEvent.objects.filter(run_id=run.pk)
        .order_by("sequence")
        .values("id", "sequence", "event_type", "created_at")[: event_limit + 1]
    )
    erased = getattr(run, "content_erasure", None)
    return {
        "schema": "run_diagnostics_v1",
        "scope": "metadata_only",
        "run_id": str(run.pk),
        "workflow_id": str(run.workflow_id),
        "owner_id": run.billing_owner_id,
        "status": run.status if run.status in known_statuses else "unknown",
        "created_at": run.created_at.isoformat(),
        "updated_at": run.updated_at.isoformat(),
        "content_erased_at": erased.erased_at.isoformat() if erased else None,
        "events": [
            {
                "id": str(event["id"]),
                "sequence": event["sequence"],
                "event_type": event["event_type"]
                if event["event_type"] in known_types
                else "unknown",
                "created_at": event["created_at"].isoformat(),
            }
            for event in events[:event_limit]
        ],
        "events_truncated": len(events) > event_limit,
    }
