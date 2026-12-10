"""HMAC authentication for the explicitly local contract, not a vendor protocol."""

import hashlib
import hmac
import json
import re
import time

from asgiref.sync import sync_to_async
from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from django.core.exceptions import ValidationError as DjangoValidationError
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from pydantic import ValidationError

from src.api.limits import ExecutionLimitExceeded
from src.runtimes.secret_contracts import RuntimeConfigurationError
from src.runtimes.secrets import (
    credential_is_current,
    resolve_runtime_credential_async,
)
from src.trials.contracts import TrialPolicyHold

from .models import HelpdeskSource
from .schemas import LocalTicketEventV1
from .services import EventConflict, accept_event


def _unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("Duplicate event field")
        value[key] = item
    return value


@csrf_exempt
@require_POST
async def events(request, source_id):
    if not settings.HELPDESK_LOCAL_ENABLED:
        return JsonResponse({"code": "not_found"}, status=404)
    if request.content_type != "application/json":
        return JsonResponse({"code": "invalid_content_type"}, status=415)
    raw = request.read(settings.EXECUTION_MAX_BODY_BYTES + 1)
    if len(raw) > settings.EXECUTION_MAX_BODY_BYTES:
        return JsonResponse({"code": "command_body_too_large"}, status=413)
    timestamp = request.headers.get("X-Local-Helpdesk-Timestamp", "")
    signature = request.headers.get("X-Local-Helpdesk-Signature", "")
    if (
        re.fullmatch(r"[0-9]{1,12}", timestamp) is None
        or abs(time.time() - int(timestamp)) > settings.HELPDESK_WEBHOOK_MAX_AGE_SECONDS
        or re.fullmatch(r"sha256=[0-9a-f]{64}", signature) is None
    ):
        return JsonResponse({"code": "invalid_signature"}, status=401)
    source = await HelpdeskSource.objects.filter(pk=source_id, enabled=True).afirst()
    if source is None:
        return JsonResponse({"code": "not_found"}, status=404)
    try:
        credential = await resolve_runtime_credential_async("local_helpdesk", source.secret_name)
        key = credential.value.get_secret_value().encode()
        expected = "sha256=" + hmac.new(key, timestamp.encode() + b"." + raw, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(signature, expected) or not credential_is_current(
            credential, "local_helpdesk", source.secret_name
        ):
            return JsonResponse({"code": "invalid_signature"}, status=401)
    except RuntimeConfigurationError:
        return JsonResponse({"code": "source_credentials_unavailable"}, status=503)
    try:
        value = json.loads(raw, object_pairs_hook=_unique_object)
        event = LocalTicketEventV1.model_validate(value)
        receipt, created = await sync_to_async(accept_event, thread_sensitive=True)(
            source_id, event, authenticated_secret_name=source.secret_name
        )
    except ObjectDoesNotExist:
        return JsonResponse({"code": "not_found"}, status=404)
    except ExecutionLimitExceeded as exc:
        return JsonResponse({"code": exc.code}, status=exc.status)
    except TrialPolicyHold as exc:
        return JsonResponse({"code": exc.code}, status=409)
    except EventConflict:
        return JsonResponse({"code": "event_conflict"}, status=409)
    except (ValidationError, DjangoValidationError, ValueError, RecursionError):
        return JsonResponse({"code": "invalid_ticket_event"}, status=422)
    return JsonResponse({
        "event_receipt_id": str(receipt.pk), "run_id": str(receipt.run_id),
        "replayed": not created, "scope": "local_contract_only",
    }, status=201 if created else 200)
