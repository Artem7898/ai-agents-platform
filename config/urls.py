"""Administrative, readiness and definition API routes."""

from asgiref.sync import sync_to_async
from django.contrib import admin
from django.db import DatabaseError, connection
from django.http import JsonResponse
from django.urls import include, path
from django.views.generic import RedirectView

from src.console.ui import console
from src.side_effects.urls import session_api_urlpatterns as effects_session_urls
from src.side_effects.views import review_console


def health_check(request):
    return JsonResponse({"status": "ok", "service": "ai-agents-platform"})


def database_ready():
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")
        return cursor.fetchone() == (1,)


async def readiness_check(request):
    try:
        ready = await sync_to_async(database_ready, thread_sensitive=True)()
    except DatabaseError:
        ready = False
    return JsonResponse(
        {"status": "ready" if ready else "unavailable", "database": ready},
        status=200 if ready else 503,
    )


urlpatterns = [
    path("", RedirectView.as_view(url="/console/", permanent=False)),
    path("admin/", admin.site.urls),
    path("health/", health_check, name="health-check"),
    path("ready/", readiness_check, name="readiness-check"),
    path("api/v1/external-operations/", include("src.side_effects.urls")),
    path("api/v1/", include("src.api.drf.urls")),
    path("api/demo/triage/", include("src.triage.urls")),
    path("api/integrations/local-helpdesk/", include("src.helpdesk.urls")),
    path("console/api/external-operations/", include(effects_session_urls)),
    path("console/api/", include("src.console.urls")),
    path("console/side-effects/", review_console, name="external-operation-review-console"),
    path("console/", console, name="console"),
    path("console/<path:path>", console, name="console-page"),
]
