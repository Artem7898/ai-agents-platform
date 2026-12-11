"""A signed-in account can request only its own deletion."""

from django.contrib.auth import logout
from django.core.exceptions import PermissionDenied, RequestDataTooBig
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_POST

from src.console.auth import _body

from .api import _rate_response
from .deletion import request_account_deletion


@never_cache
@require_POST
@csrf_protect
def request_deletion(request):
    if not request.user.is_authenticated or not request.user.is_active:
        return JsonResponse({"code": "authentication_required"}, status=401)
    try:
        body = _body(request, ("confirm", "password"))
        if body.get("confirm") is not True:
            raise ValueError
        limited = _rate_response(request, "deletion-confirmation", request.user.pk)
        if limited is not None:
            return limited
        item = request_account_deletion(request.user, body.get("password"))
    except (ValueError, RequestDataTooBig):
        return JsonResponse({"code": "invalid_account_request"}, status=400)
    except PermissionDenied:
        return JsonResponse({"code": "deletion_request_denied"}, status=403)
    logout(request)
    return JsonResponse({"request_id": str(item.pk), "status": "requested"}, status=202)
