"""A standalone review surface with explicit snapshots and verified feedback."""

from urllib.parse import urlencode
from uuid import UUID

from django.conf import settings
from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.http import Http404, HttpResponseBadRequest, HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.utils.cache import patch_vary_headers
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods
from pydantic import ValidationError
from rest_framework.exceptions import APIException, NotFound, PermissionDenied

from .api import (
    REVIEW_PERMISSION,
    CommandError,
    DecisionCommand,
    RevocationCommand,
    metrics_for,
    operation_detail,
    operation_row,
    queue_review,
    require_personal_workspace,
    review_operations_for,
    revoke_review,
)
from .models import ApprovalRevocation, HumanDecision
from .review_copy import (
    DEFAULT_LOCALE,
    LANGUAGE_OPTIONS,
    LOCALE_COOKIE,
    is_supported_locale,
    operation_label,
    page_copy,
)


def _decision_notice(request, operation, copy):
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
        return copy["decision_held"]
    if decision.result == "queued" and operation.pending_decision_id == decision.pk:
        return copy["decision_queued"]
    outcome = HumanDecision.objects.filter(request_id=decision.pk).first()
    result = outcome.result if outcome else decision.result
    if result == "denied":
        return copy["decision_denied"]
    if result == "superseded":
        return copy["decision_superseded"]
    if result == "stale":
        return copy["decision_stale"]
    return copy["decision_saved"]


def _is_bounded_form(request):
    if request.content_type not in {"application/x-www-form-urlencoded", "multipart/form-data"}:
        return False
    try:
        return 0 <= int(request.META.get("CONTENT_LENGTH", "0") or "0") <= 8192
    except ValueError:
        return False


def _locale_query(operation_id, decision_id):
    """Keep only the identifiers understood by the review page."""
    try:
        query = {"operation_id": str(UUID(operation_id or ""))}
    except ValueError:
        return {}
    try:
        query["decision_id"] = str(UUID(decision_id or ""))
    except ValueError:
        pass
    return query


def _change_locale(request, locale, copy):
    requested = request.POST.get("locale", "")
    if not is_supported_locale(requested):
        return _headers(
            HttpResponseBadRequest(copy["invalid_locale"], content_type="text/plain"), locale
        )
    target = reverse("external-operation-review-console")
    query = _locale_query(request.POST.get("operation_id"), request.POST.get("decision_id"))
    response = HttpResponseRedirect(f"{target}?{urlencode(query)}" if query else target)
    response.set_cookie(
        LOCALE_COOKIE,
        requested,
        max_age=31_536_000,
        path="/console",
        secure=request.is_secure(),
        samesite="Lax",
    )
    return _headers(response, requested)


def _localized_row(locale, row):
    row["state_label"] = operation_label(locale, row["state_label"])
    row["next_step"] = operation_label(locale, row["next_step"])
    return row


def _revoke_form(request, selected):
    fields = {"csrfmiddlewaretoken", "ui_action", "operation_id", "approval_id", "reason_code"}
    if (
        request.FILES
        or set(request.POST) - fields
        or any(len(request.POST.getlist(key)) != 1 for key in request.POST)
    ):
        raise ValueError
    command = RevocationCommand.model_validate(
        {
            "approval_id": request.POST.get("approval_id"),
            "reason_code": request.POST.get("reason_code"),
        }
    )
    revoke_review(request.user, selected, command)


def _revocation_notice(operation, copy):
    # Provider outcome and local withdrawal may arrive in either order.
    if not operation or not operation["has_revocations"]:
        return None
    if operation["provider_outcome"] == "accepted":
        return copy["notice_accepted"]
    event = operation["revocation"]
    if not event:
        return copy["notice_previous"]
    if event["local_effect"] == "blocked_before_dispatch":
        if operation["provider_outcome"] == "unknown":
            return copy["notice_blocked"] + " " + copy["notice_prior_unknown"]
        if operation["provider_outcome"] == "not_accepted_proven":
            return copy["notice_blocked"] + " " + copy["notice_rejected"]
        return copy["notice_blocked"]
    if operation["provider_outcome"] == "not_accepted_proven":
        return copy["notice_rejected"]
    return copy["notice_unknown"]


@never_cache
@csrf_protect
@require_http_methods(["GET", "POST"])
def review_console(request):
    if not getattr(settings, "SIDE_EFFECTS_ENABLED", False):
        raise Http404
    locale = request.COOKIES.get(LOCALE_COOKIE, DEFAULT_LOCALE)
    if not is_supported_locale(locale):
        locale = DEFAULT_LOCALE
    copy = page_copy(locale)
    bounded_post = request.method == "POST" and _is_bounded_form(request)
    if bounded_post and request.POST.get("ui_action") == "locale":
        return _change_locale(request, locale, copy)
    context = {
        "copy": copy,
        "languages": LANGUAGE_OPTIONS,
        "locale": locale,
        "locale_query": _locale_query(
            request.GET.get("operation_id"), request.GET.get("decision_id")
        ),
    }
    if not request.user.is_authenticated or not request.user.is_active:
        response = render(
            request, "side_effects/review.html", {**context, "signed_out": True}, status=401
        )
        return _headers(response, locale)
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
    revoking = bounded_post and request.POST.get("ui_action") == "revoke"
    if request.method == "POST":
        try:
            if not bounded_post:
                raise ValueError
            selected = UUID(request.POST.get("operation_id", ""))
            if revoking:
                _revoke_form(request, selected)
                return _headers(
                    HttpResponseRedirect(f"/console/side-effects/?operation_id={selected}"),
                    locale,
                )
            form_reason = request.POST.get("reason", "")[:512]
            form_decision = request.POST.get("decision", "")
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
                    ),
                    locale,
                )
            error, status = copy["error_denied"], 409
        except (ValidationError, ValueError):
            error, status = copy["error_revocation" if revoking else "error_invalid"], 422
        except PermissionDenied:
            error, status = copy["error_permission"], 403
        except (NotFound, Http404):
            raise Http404 from None
        except CommandError as exc:
            status = exc.status_code
            error = copy["error_stale" if status == 409 else "error_rejected"]
            if revoking:
                error = copy["error_revocation"]
    elif request.GET.get("operation_id"):
        try:
            selected = UUID(request.GET["operation_id"])
        except ValueError:
            raise Http404 from None
    can_review = request.user.has_perm(REVIEW_PERMISSION)
    query = review_operations_for(request.user)
    rows = [
        _localized_row(locale, operation_row(row, can_review=can_review))
        for row in query.order_by("-created_at", "-pk")[:100]
    ]
    model = None
    operation = None
    if selected:
        model = get_object_or_404(query, pk=selected)
    elif rows:
        model = query.get(pk=rows[0]["id"])
    if model is not None:
        operation = _localized_row(locale, operation_detail(model, can_review=can_review))
        for event in operation["revocations"]:
            event["reason_label"] = copy[event["reason_code"]]
            event["effect_label"] = copy[event["local_effect"]]
        for event in operation["transitions"]:
            event["reason_label"] = operation_label(locale, event["reason_label"])
        for option in operation["review_options"]:
            option["label"] = operation_label(locale, option["label"])
            option["explanation"] = operation_label(locale, option["explanation"])
    if request.method == "POST" and selected:
        context["locale_query"] = {"operation_id": str(selected)}
    options = operation["review_options"] if operation else []
    # A stale submission never silently changes the requested action. Keep its
    # name visible and ask for a fresh explicit choice against the new version.
    previous_decision = next((o["label"] for o in options if o["value"] == form_decision), None)
    if request.method == "GET":
        # A first dispatch needs an explicit choice, including after a prior withdrawal.
        form_decision = next(
            (o["value"] for o in options if o["enabled"] and o["value"] != "approve"), ""
        )
    elif status == 409 or not any(o["value"] == form_decision and o["enabled"] for o in options):
        form_decision = ""
    for option in options:
        option["selected"] = option["value"] == form_decision
    rendered_at = timezone.now().isoformat()
    response = render(
        request,
        "side_effects/review.html",
        {
            **context,
            "rows": rows,
            "operation": operation,
            "metrics": metrics_for(request.user),
            "can_review": can_review,
            "revocation_notice": _revocation_notice(operation, copy),
            "revocation_reasons": [(key, copy[key]) for key in ApprovalRevocation.Reason.values],
            "revocation_conflict": revoking and status == 409,
            "reviewable": any(option["enabled"] for option in options),
            "error": error,
            "notice": _decision_notice(request, model, copy) if request.method == "GET" else None,
            "list_truncated": query.count() > 100,
            "rendered_at": rendered_at,
            "refresh_url": f"?operation_id={model.pk}" if model else "/console/side-effects/",
            "form_reason": form_reason,
            "form_decision": form_decision,
            "previous_decision": previous_decision,
        },
        status=status,
    )
    return _headers(response, locale)


def _headers(response, locale):
    response["Content-Security-Policy"] = (
        "default-src 'none'; style-src 'unsafe-inline'; img-src 'self'; "
        "form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
    )
    response["Content-Language"] = locale
    response["Referrer-Policy"] = "same-origin"
    patch_vary_headers(response, ("Cookie",))
    return response
