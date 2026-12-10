"""A standalone review surface with explicit snapshots and verified feedback."""

from uuid import UUID

from django.conf import settings
from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods
from pydantic import ValidationError
from rest_framework.exceptions import APIException, NotFound, PermissionDenied

from .api import (
    REVIEW_PERMISSION,
    CommandError,
    DecisionCommand,
    metrics_for,
    operation_detail,
    operation_row,
    operations_for,
    queue_review,
    require_personal_workspace,
)
from .models import HumanDecision


def _decision_notice(request, operation):
    """A URL flag is not evidence that an action was recorded or queued."""
    raw = request.GET.get("decision_id")
    if not raw or operation is None:
        return None
    try:
        decision_id = UUID(raw)
    except ValueError:
        return None
    decision = HumanDecision.objects.filter(
        pk=decision_id,
        operation_id=operation.pk,
        reviewer_id=request.user.pk,
        request__isnull=True,
    ).first()
    if decision is None:
        return None
    if decision.result == "held":
        return (
            "Удержание сохранено. Новые попытки платформы остановлены, пока операция удерживается. "
            "Внешний результат может оставаться неизвестным."
        )
    if decision.result == "queued" and operation.pending_decision_id == decision.pk:
        return (
            "Решение записано и ожидает проверки worker. "
            "Нажатие кнопки само по себе не отправляет письмо."
        )
    outcome = HumanDecision.objects.filter(request_id=decision.pk).first()
    result = outcome.result if outcome else decision.result
    if result == "denied":
        return "Решение обработано: повтор не разрешён текущей политикой или полномочиями."
    if result == "superseded":
        return "Решение заменено новыми доказательствами или более поздним решением."
    if result == "stale":
        return "Решение не применено: его версия состояния устарела."
    return "Решение сохранено. Проверьте актуальное состояние операции ниже."


@never_cache
@csrf_protect
@require_http_methods(["GET", "POST"])
def review_console(request):
    if not getattr(settings, "SIDE_EFFECTS_ENABLED", False):
        raise Http404
    if not request.user.is_authenticated or not request.user.is_active:
        response = render(request, "side_effects/review.html", {"signed_out": True}, status=401)
        return _headers(response)
    try:
        require_personal_workspace(request)
    except (APIException, ValueError):
        raise DjangoPermissionDenied(
            "External-operation review supports only your own workspace"
        ) from None
    selected = None
    error = None
    status = 200
    form_reason = ""
    form_decision = ""
    if request.method == "POST":
        try:
            if (
                request.content_type
                not in {"application/x-www-form-urlencoded", "multipart/form-data"}
                or int(request.META.get("CONTENT_LENGTH", "0") or "0") > 8192
            ):
                raise ValueError
            form_reason = request.POST.get("reason", "")[:512]
            form_decision = request.POST.get("decision", "")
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
                    HttpResponseRedirect(
                        f"/console/side-effects/?operation_id={selected}&decision_id={decision.pk}"
                    )
                )
            error, status = "Решение отклонено текущей политикой или состоянием операции.", 409
        except (ValidationError, ValueError):
            error, status = (
                "Проверьте команду и версию состояния. Введённый текст сохранён в форме.",
                422,
            )
        except PermissionDenied:
            error, status = (
                "Для решений требуется роль проверяющего. Обратитесь к администратору.",
                403,
            )
        except (NotFound, Http404):
            raise Http404 from None
        except CommandError as exc:
            status = exc.status_code
            error = (
                "Состояние изменилось. Ниже показаны свежие данные. "
                "Проверьте их и явно выберите действие ещё раз; введённый текст сохранён."
                if status == 409
                else "Команда не принята. Введённый текст сохранён в форме."
            )
    elif request.GET.get("operation_id"):
        try:
            selected = UUID(request.GET["operation_id"])
        except ValueError:
            raise Http404 from None
    query = operations_for(request.user)
    rows = [operation_row(row) for row in query.order_by("-created_at", "-pk")[:100]]
    model = None
    operation = None
    if selected:
        model = get_object_or_404(query, pk=selected)
    elif rows:
        model = query.get(pk=rows[0]["id"])
    if model is not None:
        operation = operation_detail(model)
    can_review = request.user.has_perm(REVIEW_PERMISSION)
    options = operation["review_options"] if operation else []
    # A stale submission never silently changes the requested action. Keep its
    # name visible and ask for a fresh explicit choice against the new version.
    previous_decision = next((o["label"] for o in options if o["value"] == form_decision), None)
    if request.method == "GET":
        form_decision = next((o["value"] for o in options if o["enabled"]), "")
    elif status == 409 or not any(o["value"] == form_decision and o["enabled"] for o in options):
        form_decision = ""
    for option in options:
        option["selected"] = option["value"] == form_decision
    rendered_at = timezone.now().isoformat()
    response = render(
        request,
        "side_effects/review.html",
        {
            "rows": rows,
            "operation": operation,
            "metrics": metrics_for(request.user),
            "can_review": can_review,
            "reviewable": any(option["enabled"] for option in options),
            "error": error,
            "notice": _decision_notice(request, model) if request.method == "GET" else None,
            "list_truncated": query.count() > 100,
            "rendered_at": rendered_at,
            "refresh_url": f"?operation_id={model.pk}" if model else "/console/side-effects/",
            "form_reason": form_reason,
            "form_decision": form_decision,
            "previous_decision": previous_decision,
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
