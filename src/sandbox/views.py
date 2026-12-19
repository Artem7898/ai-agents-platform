"""Session-bound browser exercise. The only command input is a fixed action name."""

import asyncio
import os
import re
from collections.abc import AsyncIterator, Iterator
from hashlib import sha256
from pathlib import Path
from uuid import UUID

from django.conf import settings
from django.contrib.auth import login, logout
from django.core.cache import cache
from django.core.exceptions import ObjectDoesNotExist
from django.http import Http404, HttpResponse, HttpResponseBadRequest, StreamingHttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods, require_safe

from src.core.build_info import build_info
from src.side_effects.models import OperationTransition, TransitionReason
from src.side_effects.services import SideEffectError, StateConflict

from . import scenario, solana_copy
from .copy import page_copy

_LOCALE_COOKIE = "agentops_sandbox_locale"
_WORKFLOW = "sandbox_workflow"
_SOLANA_LEDGER = "sandbox_solana_ledger"
_SOLANA_REPLAY = "sandbox_solana_replayed"
_PLATFORM_DEMO = Path(__file__).resolve().parents[1] / "console/templates/sandbox/platform.html"
_WALKTHROUGH = {
    "walkthrough.mp4": "video/mp4",
    "walkthrough.en.vtt": "text/vtt; charset=utf-8",
    "walkthrough.es.vtt": "text/vtt; charset=utf-8",
    "walkthrough.ru.vtt": "text/vtt; charset=utf-8",
}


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
    locale = _locale(request)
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
            "solana_enabled": getattr(settings, "SANDBOX_SOLANA", False),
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
    return _page_headers(request, response, locale)


def _locale(request):
    locale = request.GET.get("lang", request.COOKIES.get(_LOCALE_COOKIE, "en"))
    return locale if locale in {"en", "es", "ru"} else "en"


def _page_headers(request, response, locale):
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


@never_cache
@require_safe
def platform_demo(request):
    if not getattr(settings, "BROWSER_SANDBOX", False):
        raise Http404
    response = HttpResponse(_PLATFORM_DEMO.read_bytes(), content_type="text/html; charset=utf-8")
    # Preserve the offline document byte for byte. A bare checkout may have
    # uncommitted edits, so only advertise the launcher's explicit release SHA.
    build = build_info()
    if not os.environ.get("APP_RELEASE_SHA"):
        build["git_sha"] = None
    metadata = [
        f'{field};desc="{value}"'
        for field, value in build.items()
        if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9.+:_-]{1,128}", value)
    ]
    # Only the operator can confirm that this exact revision is publicly reachable.
    if build["git_sha"] and os.environ.get("SANDBOX_PUBLIC_REVISION") == "1":
        metadata.append(f'published_sha;desc="{build["git_sha"]}"')
    if metadata:
        response["Server-Timing"] = ", ".join(metadata)
    response["Referrer-Policy"] = "no-referrer"
    response["Content-Security-Policy"] = (
        "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; "
        "media-src 'self'; connect-src 'none'; frame-src 'none'; form-action 'none'; base-uri 'none'; "
        "frame-ancestors 'none'"
    )
    return response


def _media_range(value: str, size: int) -> tuple[int, int] | None:
    """A single bounded, open-ended or suffix byte range, with an exclusive end."""
    match = re.fullmatch(r"bytes=([0-9]{0,19})-([0-9]{0,19})", value.strip(), re.I)
    if not match or not any(match.groups()):
        return None
    first, last = match.groups()
    if first:
        start = int(first)
        stop = min(int(last) + 1, size) if last else size
    else:
        start, stop = max(size - int(last), 0), size
    return (start, stop) if start < stop else None


def _media_chunks(path: Path, start: int, stop: int) -> Iterator[bytes]:
    with path.open("rb") as stream:
        stream.seek(start)
        while start < stop:
            chunk = stream.read(min(stop - start, 64 * 1024))
            if not chunk:
                break
            start += len(chunk)
            yield chunk


async def _async_chunks(chunks: Iterator[bytes]) -> AsyncIterator[bytes]:
    # Django buffers a synchronous iterator in full when serving through ASGI.
    while chunk := await asyncio.to_thread(next, chunks, b""):
        yield chunk


@require_safe
def walkthrough(request, filename):
    if not getattr(settings, "BROWSER_SANDBOX", False) or filename not in _WALKTHROUGH:
        raise Http404
    path = _PLATFORM_DEMO.with_name(filename)
    try:
        size = path.stat().st_size
    except FileNotFoundError as exc:
        raise Http404 from exc
    headers = {
        "Accept-Ranges": "bytes",
        "Cache-Control": "no-store",
        "Content-Type": _WALKTHROUGH[filename],
        "X-Content-Type-Options": "nosniff",
    }
    start, stop, status = 0, size, 200
    # Without a validator we cannot satisfy If-Range. Return a fresh full file.
    if request.method == "GET" and "Range" in request.headers and "If-Range" not in request.headers:
        bounds = _media_range(request.headers["Range"], size)
        if bounds is None:
            headers["Content-Range"] = f"bytes */{size}"
            return HttpResponse(status=416, headers=headers)
        start, stop = bounds
        status = 206
        headers["Content-Range"] = f"bytes {start}-{stop - 1}/{size}"
    headers["Content-Length"] = str(stop - start)
    if request.method == "HEAD":
        return HttpResponse(headers=headers)
    chunks = _media_chunks(path, start, stop)
    return StreamingHttpResponse(
        _async_chunks(chunks) if hasattr(request, "scope") else chunks,
        status=status,
        headers=headers,
    )


def _solana_stage(snapshot, replayed):
    if snapshot is None:
        return "new"
    if not snapshot["authorized"]:
        return "ready"
    if snapshot["accepted_count"] != len(snapshot["transactions"]):
        return "interrupted"
    return "replayed" if replayed else "recovered"


@never_cache
@require_http_methods(["GET", "POST"])
@csrf_protect
def solana(request):
    """Session-only synthetic transfers. The browser never supplies a ledger ID or a payload."""
    if not getattr(settings, "BROWSER_SANDBOX", False) or not getattr(
        settings, "SANDBOX_SOLANA", False
    ):
        raise Http404
    from src.side_effects.providers.solana_postgres import LedgerError, PostgresSolanaAdapter
    from src.side_effects.solana_worker import prepare_demo, process_batch, report

    locale = _locale(request)
    action = None
    permitted = {
        "start": ("new",),
        "interrupt": ("ready",),
        "recover": ("interrupted",),
        "replay": ("recovered", "replayed"),
        "reset": ("ready", "interrupted", "recovered", "replayed"),
    }
    if request.method == "POST":
        action = request.POST.get("action")
        if (
            request.content_type != "application/x-www-form-urlencoded"
            or set(request.POST) - {"action", "csrfmiddlewaretoken"}
            or len(request.POST.getlist("action")) != 1
            or action not in permitted
        ):
            return HttpResponseBadRequest()
    error, status = None, 200
    snapshot, stage = None, "new"
    try:
        identifier = request.session.get(_SOLANA_LEDGER)
        adapter = PostgresSolanaAdapter(UUID(identifier)) if identifier else None
        if adapter:
            snapshot = report(adapter)
        stage = _solana_stage(snapshot, request.session.get(_SOLANA_REPLAY))
        if action:
            if _limited(request, f"solana-{action}"):
                error, status = "throttle", 429
            elif stage not in permitted[action]:
                error, status = "conflict", 409
            else:
                if action == "start":
                    request.session[_SOLANA_LEDGER] = str(prepare_demo().ledger_id)
                elif action == "reset":
                    request.session.pop(_SOLANA_LEDGER, None)
                    request.session.pop(_SOLANA_REPLAY, None)
                elif adapter:
                    if action == "interrupt":
                        adapter.authorize()
                        process_batch(adapter, interrupt_after=4)
                    else:
                        process_batch(adapter)
                        if action == "replay":
                            if report(adapter) != snapshot:
                                raise LedgerError("Replay changed the ledger")
                            request.session[_SOLANA_REPLAY] = True
                return redirect("sandbox-solana")
    except (LedgerError, ObjectDoesNotExist):
        error, status = "unavailable", 503
    response = render(
        request,
        "sandbox/solana.html",
        {
            "locale": locale,
            "copy": solana_copy.page_copy(locale),
            "build": build_info(),
            "stage": stage,
            "report": snapshot,
            "error": error,
        },
        status=status,
    )
    return _page_headers(request, response, locale)
