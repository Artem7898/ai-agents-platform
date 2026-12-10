"""Accepted-run admission is serialized per owner, independently of LLM quotas."""

import json
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ObjectDoesNotExist
from django.db import transaction
from django.db.models import Q
from django.utils import timezone


class ExecutionLimitExceeded(ValueError):
    def __init__(self, code: str, *, status: int = 429, retry_after: int = 60):
        self.code = code
        self.status = status
        self.retry_after = retry_after
        super().__init__(code)


def validate_command_size(value) -> None:
    try:
        raw = json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
    except (TypeError, ValueError, RecursionError, UnicodeError):
        raise ValueError("Command must be a bounded JSON object") from None
    if len(raw.encode("utf-8")) > settings.EXECUTION_MAX_BODY_BYTES:
        raise ExecutionLimitExceeded("command_body_too_large", status=413)


def admit_create(owner_id) -> None:
    """Call inside the same transaction that inserts the run and outbox command.

    The owner row serializes different workflows for the same tenant, including
    concurrent web and worker processes. Counts cover accepted runs; gateway
    controls are still needed for unauthenticated request floods.
    """
    from src.runs.models import WorkflowRun

    if owner_id is None:
        # Owner-less legacy definitions are available only to privileged hosts.
        return
    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError("Execution admission requires an atomic transaction")
    owner = get_user_model().objects.select_for_update().get(pk=owner_id)
    if not owner.is_active:
        raise ObjectDoesNotExist("Workflow or run not found")
    scoped = WorkflowRun.objects.filter(
        Q(billing_owner_id=owner_id) | Q(billing_owner_id__isnull=True, workflow__owner_id=owner_id)
    )
    if scoped.filter(created_at__gt=timezone.now() - timedelta(seconds=60)).count() >= (
        settings.EXECUTION_RATE_LIMIT
    ):
        raise ExecutionLimitExceeded("execution_rate_exceeded")
    if scoped.filter(
        status__in=["pending", "running", "waiting_human", "waiting_access"]
    ).count() >= (settings.EXECUTION_MAX_PENDING_RUNS):
        raise ExecutionLimitExceeded("execution_backlog_exceeded")
