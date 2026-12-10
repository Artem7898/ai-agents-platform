"""Explicit operator recovery of abandoned credential-control operations.

Age is only a guard, never proof that an old process stopped. The operator must
stop/replace the owning credential writers (web or prior recovery processes)
before applying recovery. No key is tested
or enabled here; later owner-authorized verification is still required.
"""

from datetime import timedelta
from uuid import uuid4

from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from .connection_secrets import delete_connection_secret
from .models import LLMRuntime, ProviderConnection
from .secret_contracts import RuntimeConfigurationError

MINIMUM_OPERATION_AGE_SECONDS = 300


def recover_connection_operation(
    connection_id,
    operator,
    *,
    apply=False,
    confirm_process_stopped=False,
    operation_id=None,
    delete_key=False,
):
    if not get_user_model().objects.filter(pk=operator.pk, is_active=True, is_staff=True).exists():
        raise ValueError("Select an existing active staff operator")
    with transaction.atomic():
        current = ProviderConnection.objects.select_for_update().filter(pk=connection_id).first()
        if current is None:
            raise ValueError("Provider connection not found")
        runtime = LLMRuntime.objects.select_for_update().get(pk=current.runtime_id)
        if runtime.owner_id != current.owner_id:
            raise ValueError("Connection ownership does not match its runtime")
        now = timezone.now()
        eligible = bool(
            current.operation_id
            and current.updated_at <= now - timedelta(seconds=MINIMUM_OPERATION_AGE_SECONDS)
        )
        result = {
            "dry_run": not apply,
            "connection_id": str(current.pk),
            "operation_id": str(current.operation_id) if current.operation_id else None,
            "eligible": eligible,
            "minimum_age_seconds": MINIMUM_OPERATION_AGE_SECONDS,
            "runtime_enabled": runtime.enabled,
            "requires_verification": True,
            "operator_id": str(operator.pk),
        }
        if not apply:
            return result
        if not confirm_process_stopped:
            raise ValueError(
                "Stop/replace the owning credential writers and pass --confirm-process-stopped"
            )
        if not eligible:
            raise ValueError(
                "Only an operation abandoned for at least five minutes can be recovered"
            )
        if operation_id is None or str(operation_id) != str(current.operation_id):
            raise ValueError("Pass the operation ID from a fresh recovery dry run")
        # A known safe disable does not depend on the endpoint still being on the
        # allowlist. Increment both fences so old HTTP completions/probes cannot
        # authorize a connection after the recovery transaction.
        LLMRuntime.objects.filter(pk=runtime.pk).update(enabled=False, revision=F("revision") + 1)
        erase = bool(delete_key or current.status == "revoked")
        recovery_fence = uuid4() if erase else None
        current.operation_id = recovery_fence
        current.credential_revision += 1
        current.verified_models = {}
        current.credential_hint = ""
        current.status = "revoked" if erase else "unchecked"
        current.last_error_code = "recovery_requires_verification"
        current.last_error_message = (
            "The interrupted update was recovered; verify or authorize the connection again."
        )
        current.save(
            update_fields=[
                "operation_id",
                "credential_revision",
                "verified_models",
                "credential_hint",
                "status",
                "last_error_code",
                "last_error_message",
                "updated_at",
            ]
        )
        result.update(
            {
                "runtime_enabled": False,
                "recovered": True,
                "credential_revision": current.credential_revision,
                "status": current.status,
                "secret_cleanup_pending": False,
            }
        )
    if erase:
        cleanup_confirmed = False
        try:
            async_to_sync(delete_connection_secret)(current.pk)
            cleanup_confirmed = True
        except RuntimeConfigurationError:
            result["secret_cleanup_pending"] = True
        finally:
            pending = ProviderConnection.objects.filter(pk=current.pk, operation_id=recovery_fence)
            if cleanup_confirmed:
                pending.update(operation_id=None, credential_hint="", updated_at=timezone.now())
            else:
                pending.update(
                    last_error_code="secret_cleanup_pending",
                    last_error_message="Secret erasure is unconfirmed; keep credential writers stopped and reconcile it.",
                    updated_at=timezone.now(),
                )
                result["secret_cleanup_pending"] = True
                result["pending_operation_id"] = str(recovery_fence)
    return result
