"""Session/CSRF protected local trial controls; no payment endpoints."""

from django.core.exceptions import ObjectDoesNotExist
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from rest_framework.authentication import SessionAuthentication
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from src.saas.access import require_workspace_role, resolve_workspace

from .contracts import TrialPolicyHold
from .services import resume_access_sync, start_trial, trial_status


class TrialSessionAuthentication(SessionAuthentication):
    def authenticate_header(self, request):
        return "Session"


@method_decorator(never_cache, name="dispatch")
class TrialView(APIView):
    authentication_classes = [TrialSessionAuthentication]
    permission_classes = [IsAuthenticated]


class TrialStatusView(TrialView):
    def get(self, request):
        workspace = resolve_workspace(request)
        if workspace is None:
            return Response({"state": "legacy", "can_start": False, "can_execute": True})
        return Response(trial_status(workspace, request.user))


class TrialStartView(TrialView):
    def post(self, request):
        workspace = resolve_workspace(request)
        if workspace is None:
            return Response({"code": "managed_workspace_required"}, status=409)
        require_workspace_role(workspace, request.user, "workspace_manage")
        try:
            start_trial(workspace, request.user)
        except TrialPolicyHold as error:
            return Response({"code": error.code}, status=409)
        return Response(trial_status(workspace, request.user))


class TrialResumeView(TrialView):
    def post(self, request, run_id):
        from src.runs.models import WorkflowRun

        workspace = resolve_workspace(request)
        if workspace is None:
            return Response({"code": "managed_workspace_required"}, status=409)
        # A selected tenant must never authorize a UUID belonging to another.
        if not WorkflowRun.objects.filter(
            pk=run_id, workflow__owner_id=workspace.owner_id
        ).exists():
            return Response({"code": "run_not_found"}, status=404)
        key = request.headers.get("Idempotency-Key")
        if key is not None and not 1 <= len(key) <= 128:
            return Response({"code": "invalid_idempotency_key"}, status=400)
        try:
            run = resume_access_sync(run_id, request.user, idempotency_key=key)
        except TrialPolicyHold as error:
            return Response({"code": error.code}, status=409)
        except ObjectDoesNotExist:
            return Response({"code": "run_not_found"}, status=404)
        return Response({"run_id": str(run.pk), "status": run.status}, status=202)
