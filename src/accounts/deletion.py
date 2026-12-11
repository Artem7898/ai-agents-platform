"""Explicit local erasure with a durable identity tombstone and scope report."""

from typing import cast

from asgiref.sync import async_to_sync
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import CharField, Exists, F, OuterRef, Q, Value
from django.db.models.functions import Cast, Concat
from django.utils import timezone

from src.agents.models import Agent
from src.core.privacy import eligible_run_content, erase_locked_run_content
from src.helpdesk.models import HelpdeskSource
from src.runs.models import OutboxMessage, WorkflowRun
from src.runs.services import _append_status
from src.runtimes.connection_secrets import delete_connection_secret
from src.runtimes.models import LLMRuntime, ProviderConnection, ProviderOAuthAttempt
from src.runtimes.oauth_cleanup import cleanup_oauth_attempts
from src.runtimes.secret_contracts import RuntimeConfigurationError
from src.saas.models import Workspace
from src.side_effects.models import ExternalOperation
from src.usage.models import LLMInvocation
from src.workflows.models import Workflow

from .models import AccountDeletionRequest, AccountToken, Identity, LocalNotification
from .revocation import suspend_account

_EXTERNAL_ACTIONS = (
    "provider_authorizations_and_retained_data",
    "helpdesk_search_indexes_and_telemetry",
    "exports_logs_and_backup_copies",
)
_RETAINED = (
    "opaque_account_and_scope_ids",
    "billing_and_usage_ledgers",
    "operation_receipts_and_deduplication_keys",
    "other_owners_and_actor_provenance",
    "restricted_admin_and_security_logs",
)


@transaction.atomic
def request_account_deletion(actor, password):
    if (
        not actor.is_authenticated
        or not isinstance(password, str)
        or not 1 <= len(password) <= 1024
    ):
        raise PermissionDenied
    account = get_user_model().objects.select_for_update().get(pk=actor.pk)
    if not account.check_password(password):
        raise PermissionDenied
    existing = AccountDeletionRequest.objects.filter(account=account).first()
    if existing is not None:
        return existing
    if not account.is_active:
        raise PermissionDenied
    deletion = AccountDeletionRequest.objects.create(account=account)
    suspend_account(account.pk)
    return deletion


def _require_processor(operator):
    if operator is None:
        raise PermissionDenied
    current = get_user_model().objects.filter(pk=operator.pk, is_active=True, is_staff=True).first()
    if current is None or not cast(User, current).has_perm("accounts.process_account_deletion"):
        raise PermissionDenied


def _owned_runs(account_id):
    return WorkflowRun.objects.filter(workflow__owner_id=account_id).filter(
        Q(billing_owner_id=account_id) | Q(billing_owner_id__isnull=True)
    )


def _account_tokens(account_id):
    identities = Identity.objects.filter(user_id=account_id)
    verified_addresses = identities.filter(verified_at__isnull=False).values("normalized_email")
    return AccountToken.objects.filter(
        Q(identity__in=identities)
        | Q(invited_by_id=account_id)
        | Q(purpose=AccountToken.Purpose.INVITE, normalized_email__in=verified_addresses)
    )


@transaction.atomic
def _erase_profile(deletion, operator):
    account = cast(User, get_user_model().objects.select_for_update().get(pk=deletion.account_id))
    deletion = AccountDeletionRequest.objects.select_for_update().get(pk=deletion.pk)
    if deletion.profile_erased_at is not None:
        return
    if account.is_active:
        raise ValueError("The account must remain suspended before applying deletion")
    tokens = _account_tokens(account.pk)
    LocalNotification.objects.filter(token__in=tokens).delete()
    tokens.delete()
    Identity.objects.filter(user=account).delete()
    account.username = f"deleted-{deletion.pk.hex}"
    account.email = account.first_name = account.last_name = ""
    account.last_login = None
    account.is_staff = account.is_superuser = False
    account.set_unusable_password()
    account.groups.clear()
    account.user_permissions.clear()
    account.save(
        update_fields=[
            "username",
            "email",
            "first_name",
            "last_name",
            "last_login",
            "is_staff",
            "is_superuser",
            "password",
        ]
    )
    workspace = Workspace.objects.select_for_update().filter(owner=account).first()
    if workspace is not None:
        workspace.name = "Deleted account workspace"
        workspace.active = False
        workspace.closed_at = workspace.closed_at or timezone.now()
        workspace.save(update_fields=["name", "active", "closed_at"])
    deletion.profile_erased_at = timezone.now()
    deletion.processed_by = operator
    deletion.save(update_fields=["profile_erased_at", "processed_by"])


def _idle_owned_runs(account_id):
    return (
        _owned_runs(account_id)
        .filter(
            status__in=["pending", "waiting_human", "waiting_access"],
            execution_token__isnull=True,
            lease_expires_at__isnull=True,
        )
        .exclude(
            Exists(
                OutboxMessage.objects.filter(run_id=OuterRef("pk")).filter(
                    Q(status="processing")
                    | Q(execution_token__isnull=False)
                    | Q(lease_expires_at__isnull=False)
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
        .exclude(
            Exists(LLMInvocation.objects.filter(run_id=OuterRef("pk"), reservation_active=True))
        )
    )


def _cancel_idle_runs(account_id, limit):
    # Keep pending command rows and their dedupe keys. The queue's terminal-run
    # branch completes them without dispatch, after which content can be erased.
    runs = _idle_owned_runs(account_id)
    selected = list(runs.order_by("updated_at", "pk").values_list("pk", flat=True)[:limit])
    cancelled = 0
    for run_id in selected:
        with transaction.atomic():
            run = _owned_runs(account_id).select_for_update(of=("self",)).filter(pk=run_id).first()
            if run is None or not runs.filter(pk=run.pk).exists():
                continue
            run.status = "cancelled"
            run.cancel_requested = True
            run.save(update_fields=["status", "cancel_requested", "updated_at"])
            _append_status(run, "cancelled", reason="account_deletion")
            cancelled += 1
    return cancelled


def _erase_run_batch(account_id, cutoff, operator, limit):
    runs = eligible_run_content(_owned_runs(account_id), cutoff)
    selected = list(runs.order_by("updated_at", "pk").values_list("pk", flat=True)[:limit])
    erased = 0
    for run_id in selected:
        with transaction.atomic():
            run = _owned_runs(account_id).select_for_update(of=("self",)).filter(pk=run_id).first()
            if run is not None and erase_locked_run_content(run, cutoff=cutoff, operator=operator):
                erased += 1
    return erased


def _blocking_counts(account_id):
    return {
        "run_content_remaining": _owned_runs(account_id)
        .filter(content_erasure__isnull=True)
        .count(),
        "run_owner_conflicts": (
            WorkflowRun.objects.filter(
                Q(workflow__owner_id=account_id) | Q(billing_owner_id=account_id),
                billing_owner__isnull=False,
            )
            .exclude(workflow__owner_id=account_id, billing_owner_id=account_id)
            .count()
        ),
        "unresolved_external_operations": (
            ExternalOperation.objects.filter(owner_id=account_id).exclude(state="accepted").count()
        ),
        "credential_mutations_pending": ProviderConnection.objects.filter(
            owner_id=account_id, operation_id__isnull=False
        ).count(),
    }


def _external_actions(account_id):
    actions: list[str] = list(_EXTERNAL_ACTIONS)
    if (
        LLMRuntime.objects.filter(owner_id=account_id, secret_ref__isnull=False)
        .exclude(secret_ref__regex=r"^conn\.[0-9a-f]{32}$")
        .exclude(secret_ref="")
        .exists()
        or HelpdeskSource.objects.filter(owner_id=account_id).exists()
    ):
        actions.append("operator_managed_secret_aliases")
    if settings.LLM_CONNECTION_SECRET_BACKEND != "file" and (
        ProviderConnection.objects.filter(owner_id=account_id).exists()
        or ProviderOAuthAttempt.objects.filter(
            owner_id=account_id, verifier_deleted_at__isnull=True
        ).exists()
    ):
        actions.append("external_connection_secret_store")
    return actions


def _scrub_definitions(account_id):
    Agent.objects.filter(owner_id=account_id).update(
        name="Deleted agent", model_name="deleted", system_prompt="", tool_ids=[], status="archived"
    )
    Workflow.objects.filter(owner_id=account_id).update(
        name=Concat(Value("Deleted workflow "), Cast("pk", output_field=CharField())),
        nodes=[
            {
                "id": "deleted",
                "kind": "condition",
                "config": {"condition": {"path": "input.deleted", "op": "exists"}},
            }
        ],
        edges=[],
        limits={},
        output_node_id=None,
    )
    HelpdeskSource.objects.filter(owner_id=account_id).update(enabled=False, writes_enabled=False)
    LLMRuntime.objects.filter(owner_id=account_id).update(
        name="Deleted runtime", enabled=False, fallback_targets=[], revision=F("revision") + 1
    )


@transaction.atomic
def _finish_local_erasure(deletion, operator):
    account = get_user_model().objects.select_for_update().get(pk=deletion.account_id)
    deletion = AccountDeletionRequest.objects.select_for_update().get(pk=deletion.pk)
    if deletion.local_completed_at is not None:
        return {}
    if account.is_active:
        raise ValueError("The account must remain suspended before applying deletion")
    blocking = _blocking_counts(account.pk)
    if any(blocking.values()):
        return blocking
    connections = ProviderConnection.objects.select_for_update().filter(owner=account)
    if settings.LLM_CONNECTION_SECRET_BACKEND == "file":
        cleanup_oauth_attempts(owner_id=account.pk, apply=True)
        oauth_pending = ProviderOAuthAttempt.objects.filter(
            owner=account, verifier_deleted_at__isnull=True
        ).count()
        if oauth_pending:
            return {"oauth_verifiers_pending": oauth_pending}
        for connection in connections:
            try:
                async_to_sync(delete_connection_secret)(connection.pk)
            except RuntimeConfigurationError:
                return {"local_connection_secret_cleanup_pending": 1}
    oauth_attempts = ProviderOAuthAttempt.objects.filter(owner=account)
    oauth_attempts.filter(verifier_deleted_at__isnull=False).delete()
    oauth_attempts.update(name="Deleted authorization")
    connections.update(
        name="Deleted connection",
        status="revoked",
        credential_revision=F("credential_revision") + 1,
        credential_hint="",
        credential_expires_at=None,
        model_catalog=[],
        verified_models={},
        last_error_code="",
        last_error_message="",
    )
    _scrub_definitions(account.pk)
    deletion.local_completed_at = timezone.now()
    deletion.processed_by = operator
    deletion.save(update_fields=["local_completed_at", "processed_by"])
    return {}


def process_account_deletion(request_id, *, operator=None, apply=False, limit=100):
    if type(limit) is not int or not 1 <= limit <= 1000:
        raise ValueError("Use a run batch limit from 1 to 1000")
    deletion = AccountDeletionRequest.objects.select_related("account").get(pk=request_id)
    if deletion.account.is_active:
        raise ValueError("The account must remain suspended before applying deletion")
    cutoff = timezone.now()
    account_id = deletion.account_id
    runs = _owned_runs(account_id)
    eligible_runs = min(eligible_run_content(runs, cutoff).count(), limit)
    profile_pending = deletion.profile_erased_at is None
    erased = cancelled = 0
    blocking = _blocking_counts(account_id)
    if apply:
        _require_processor(operator)
        if deletion.local_completed_at is None:
            _erase_profile(deletion, operator)
            cancelled = _cancel_idle_runs(account_id, limit)
            erased = _erase_run_batch(account_id, timezone.now(), operator, limit)
            blocking = _finish_local_erasure(deletion, operator)
            deletion.refresh_from_db()
    return {
        "request_id": str(deletion.pk),
        "scope": "local_account_content",
        "dry_run": not apply,
        "profile_pending": profile_pending and deletion.profile_erased_at is None,
        "eligible_run_batch": eligible_runs,
        "cancelled_idle_runs": cancelled,
        "erased_runs": erased,
        "local_completed": deletion.local_completed_at is not None,
        "blockers": {name: count for name, count in blocking.items() if count},
        "retained": _RETAINED,
        "external_actions": _external_actions(account_id),
    }
