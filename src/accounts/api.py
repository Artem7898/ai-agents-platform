"""CSRF-protected local onboarding; public responses never contain secrets."""

import hashlib
from functools import wraps

from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured, PermissionDenied, RequestDataTooBig
from django.core.exceptions import ValidationError as DjangoValidationError
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods
from rest_framework.exceptions import ValidationError as ApiValidationError

from src.console.auth import _body
from src.saas.access import require_workspace_role, resolve_workspace
from src.trials.contracts import TrialPolicyHold

from . import services
from .models import AccountToken
from .outbox import require_local_accounts

_WINDOW = 900
_ACCEPTED = {"accepted": True, "delivery": "local_outbox", "verification_source": "local"}


def _increment(key):
    cache.add(key, 0, timeout=_WINDOW)
    try:
        return cache.incr(key)
    except ValueError:
        cache.add(key, 0, timeout=_WINDOW)
        return cache.incr(key)


def _throttled(request, purpose, identity):
    address = str(request.META.get("REMOTE_ADDR", "unknown"))
    prefix = "local-account:" + purpose + ":"
    ip_key = prefix + hashlib.sha256(address.encode()).hexdigest()
    identity_key = prefix + hashlib.sha256(str(identity).casefold().encode()).hexdigest()
    # Fail closed if the configured shared cache is unavailable.
    return _increment(ip_key) > 30 or _increment(identity_key) > 10


def _local_view(*methods, authenticated=False):
    def decorate(view):
        @never_cache
        @require_http_methods(methods)
        @csrf_protect
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            try:
                require_local_accounts()
                if authenticated and (
                    not request.user.is_authenticated or not request.user.is_active
                ):
                    return JsonResponse({"code": "authentication_required"}, status=401)
                return view(request, *args, **kwargs)
            except TrialPolicyHold as error:
                return JsonResponse({"code": error.code}, status=409)
            except PermissionDenied:
                return JsonResponse({"code": "local_account_access_denied"}, status=403)
            except (
                DjangoValidationError,
                ApiValidationError,
                ValueError,
                UnicodeError,
                RecursionError,
                RequestDataTooBig,
            ):
                return JsonResponse({"code": "invalid_account_request"}, status=400)
            except ImproperlyConfigured:
                return JsonResponse({"code": "local_outbox_unavailable"}, status=503)

        return wrapped

    return decorate


def _rate_response(request, purpose, identity):
    try:
        limited = _throttled(request, purpose, identity)
    except Exception:
        return JsonResponse({"code": "local_account_unavailable"}, status=503)
    if limited:
        response = JsonResponse({"code": "local_account_rate_limited"}, status=429)
        response["Retry-After"] = str(_WINDOW)
        return response
    return None


@_local_view("POST")
def register(request):
    values = _body(request, ("username", "email", "password", "workspace_name"))
    limited = _rate_response(request, "register", values.get("email", ""))
    if limited is not None:
        return limited
    services.register(
        username=values.get("username"),
        email=values.get("email"),
        password=values.get("password"),
        workspace_name=values.get("workspace_name"),
    )
    return JsonResponse(_ACCEPTED, status=202)


@_local_view("POST")
def verify(request):
    values = _body(request, ("token",))
    limited = _rate_response(request, "verify", values.get("token", ""))
    if limited is not None:
        return limited
    services.verify(values.get("token"))
    return JsonResponse({"verified": True, "verification_source": "local"})


@_local_view("POST", authenticated=True)
def request_verification(request):
    values = _body(request, ("email",))
    limited = _rate_response(request, "verification-request", request.user.pk)
    if limited is not None:
        return limited
    services.request_verification(request.user, values.get("email"))
    return JsonResponse(_ACCEPTED, status=202)


@_local_view("POST")
def request_reset(request):
    values = _body(request, ("email",))
    limited = _rate_response(request, "reset-request", values.get("email", ""))
    if limited is not None:
        return limited
    services.request_reset(values.get("email"))
    return JsonResponse(_ACCEPTED, status=202)


@_local_view("POST")
def confirm_reset(request):
    values = _body(request, ("token", "password"))
    limited = _rate_response(request, "reset-confirm", values.get("token", ""))
    if limited is not None:
        return limited
    services.confirm_reset(values.get("token"), values.get("password"))
    return JsonResponse({"updated": True})


@_local_view("GET", "POST", authenticated=True)
def invitations(request):
    workspace = resolve_workspace(request)
    if workspace is None:
        raise PermissionDenied
    require_workspace_role(workspace, request.user, "members_manage")
    if request.method == "GET":
        rows = AccountToken.objects.filter(workspace=workspace, purpose="invite").order_by(
            "-created_at"
        )[:100]
        return JsonResponse(
            {
                "results": [
                    {
                        "id": str(row.pk),
                        "email": row.normalized_email,
                        "role": row.role,
                        "created_at": row.created_at.isoformat(),
                        "expires_at": row.expires_at.isoformat(),
                        "consumed": row.consumed_at is not None,
                    }
                    for row in rows
                ]
            }
        )
    values = _body(request, ("email", "role"))
    limited = _rate_response(request, "invite", request.user.pk)
    if limited is not None:
        return limited
    services.invite(
        actor=request.user,
        workspace=workspace,
        email=values.get("email"),
        role=values.get("role"),
    )
    return JsonResponse(_ACCEPTED, status=202)


@_local_view("POST", authenticated=True)
def accept_invitation(request):
    values = _body(request, ("token",))
    limited = _rate_response(request, "invite-accept", request.user.pk)
    if limited is not None:
        return limited
    workspace = services.accept_invitation(actor=request.user, raw=values.get("token"))
    return JsonResponse({"accepted": True, "workspace_id": str(workspace.pk)})
