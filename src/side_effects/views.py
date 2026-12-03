"""A standalone review surface; the existing React console stays unchanged."""

from uuid import UUID

from django.conf import settings
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods
from pydantic import ValidationError
from rest_framework.exceptions import NotFound, PermissionDenied

from .api import (
    REVIEW_PERMISSION,
    CommandError,
    DecisionCommand,
    metrics_for,
    operation_detail,
    operation_row,
    operations_for,
    queue_review,
)


@never_cache
@csrf_protect
@require_http_methods(["GET", "POST"])
def review_console(request):
    if not getattr(settings, "SIDE_EFFECTS_ENABLED", False):
        raise Http404
    if not request.user.is_authenticated or not request.user.is_active:
        response = render(request, "side_effects/review.html", {"signed_out": True}, status=401)
        return _headers(response)
    selected = None
    error = None
    status = 200
    if request.method == "POST":
        try:
            if (
                request.content_type
                not in {"application/x-www-form-urlencoded", "multipart/form-data"}
                or int(request.META.get("CONTENT_LENGTH", "0") or "0") > 8192
            ):
                raise ValueError
            selected = UUID(request.POST.get("operation_id", ""))
            version = request.POST.get("expected_state_version", "")
            if not version.isascii() or not version.isdigit() or len(version) > 10:
                raise ValueError
            command = DecisionCommand.model_validate(
                {
                    "decision": request.POST.get("decision"),
                    "reason": request.POST.get("reason"),
                    "expected_state_version": int(version),
                }
            )
            decision, _ = queue_review(request.user, selected, command)
            if decision.result != "denied":
                return _headers(
                    HttpResponseRedirect(f"/console/side-effects/?operation_id={selected}&queued=1")
                )
            error, status = "Решение отклонено текущей политикой или состоянием операции.", 409
        except (ValidationError, ValueError):
            error, status = "Проверьте команду и версию состояния.", 422
        except PermissionDenied:
            error, status = "Для проверки требуется отдельное разрешение оператора.", 403
        except (NotFound, Http404):
            raise Http404 from None
        except CommandError as exc:
            status = exc.status_code
            error = (
                "Состояние изменилось. Просмотрите свежие доказательства и примите новое решение."
                if status == 409
                else "Команда не принята."
            )
    elif request.GET.get("operation_id"):
        try:
            selected = UUID(request.GET["operation_id"])
        except ValueError:
            raise Http404 from None
    query = operations_for(request.user)
    rows = [operation_row(row) for row in query.order_by("-created_at", "-pk")[:100]]
    operation = None
    if selected:
        operation = operation_detail(get_object_or_404(query, pk=selected))
    elif rows:
        operation = operation_detail(query.get(pk=rows[0]["id"]))
    can_review = request.user.has_perm(REVIEW_PERMISSION)
    reviewable = operation and operation["state"] in {
        "outcome_unknown",
        "review_required",
        "not_accepted_proven",
        "retry_authorized",
        "held",
    }
    response = render(
        request,
        "side_effects/review.html",
        {
            "rows": rows,
            "operation": operation,
            "metrics": metrics_for(request.user),
            "can_review": can_review,
            "reviewable": reviewable,
            "error": error,
            "queued": request.GET.get("queued") == "1",
            "list_truncated": query.count() > 100,
        },
        status=status,
    )
    return _headers(response)


def _headers(response):
    response["Content-Security-Policy"] = (
        "default-src 'none'; style-src 'unsafe-inline'; img-src 'self'; "
        "form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
    )
    response["Referrer-Policy"] = "same-origin"
    return response
