"""Session-bound browser exercise. The only command input is a fixed action name."""

from hashlib import sha256

from django.conf import settings
from django.contrib.auth import login, logout
from django.core.cache import cache
from django.core.exceptions import ObjectDoesNotExist
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods

from src.core.build_info import build_info
from src.side_effects.models import OperationTransition, TransitionReason
from src.side_effects.services import SideEffectError, StateConflict

from . import scenario
from .copy import page_copy

_LOCALE_COOKIE = "agentops_sandbox_locale"
_WORKFLOW = "sandbox_workflow"


def _limited(request, action):
    # The deployment runs one web process with its own in-memory cache.
    address = sha256(request.META.get("REMOTE_ADDR", "").encode()).hexdigest()
    key = f"sandbox:{action}:{address}"
    if cache.add(key, 1, 60):
        return False
    try:
        return cache.incr(key) > (30 if action == "register" else 120)
    except ValueError:  # Key expired between add and increment.
        return False


def _command(request, action):
    if action == "register" and not request.user.is_authenticated:
        owner, workflow_id = scenario.register_tester()
        login(request, owner)
        request.session[_WORKFLOW] = str(workflow_id)
        return
    if not request.user.is_authenticated or _WORKFLOW not in request.session:
        raise StateConflict()
    workflow_id = request.session[_WORKFLOW]
    if action == "reset":
        logout(request)
        return
    if action == "run":
        scenario.run_workflow(request.user, workflow_id)
        return
    run, operation = scenario.snapshot(request.user, workflow_id)
    if run is None or run.status != "completed" or operation is None:
        raise StateConflict()
    if action == "fault":
        scenario.interrupt_dispatch(operation)
    elif action == "retry":
        scenario.check_retry(request.user, operation)
    else:
        raise StateConflict()


@never_cache
@require_http_methods(["GET", "POST"])
@csrf_protect
def sandbox(request):
    if not getattr(settings, "BROWSER_SANDBOX", False):
        raise Http404
    locale = request.GET.get("lang", request.COOKIES.get(_LOCALE_COOKIE, "en"))
    if locale not in {"en", "es", "ru"}:
        locale = "en"
    error, status = None, 200
    if request.method == "POST":
        action = request.POST.get("action")
        if (
            request.content_type != "application/x-www-form-urlencoded"
            or set(request.POST) - {"action", "csrfmiddlewaretoken"}
            or len(request.POST.getlist("action")) != 1
            or action not in {"register", "run", "fault", "retry", "reset"}
        ):
            return HttpResponseBadRequest()
        if _limited(request, action):
            error, status = "throttle", 429
        else:
            try:
                _command(request, action)
                return redirect("sandbox")
            except (StateConflict, ObjectDoesNotExist):
                error, status = "conflict", 409
            except SideEffectError:
                error, status = "unavailable", 503

    run, operation = None, None
    if request.user.is_authenticated and _WORKFLOW in request.session:
        run, operation = scenario.snapshot(request.user, request.session[_WORKFLOW])
    history = (
        list(
            OperationTransition.objects.filter(
                operation=operation, state_version__lte=operation.state_version
            )
        )
        if operation
        else []
    )
    response = render(
        request,
        "sandbox/index.html",
        {
            "locale": locale,
            "copy": page_copy(locale),
            "build": build_info(),
            "run": run,
            "operation": operation,
            "transitions": history,
            "retry_blocked": bool(
                history and history[-1].reason_code == TransitionReason.RETRY_DENIED
            ),
            "error": error,
        },
        status=status,
    )
    response["Content-Language"] = locale
    response["Content-Security-Policy"] = (
        "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
        "base-uri 'none'; frame-ancestors 'none'"
    )
    if "lang" in request.GET:
        response.set_cookie(
            _LOCALE_COOKIE,
            locale,
            path="/sandbox/",
            max_age=31536000,
            secure=request.is_secure(),
            httponly=True,
            samesite="Strict",
        )
    return response
