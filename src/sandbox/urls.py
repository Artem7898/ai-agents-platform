"""The lab has no admin, general execution, billing or provider routes."""

from django.urls import path
from django.views.generic import RedirectView

from .views import platform_demo, sandbox, solana, walkthrough

urlpatterns = [
    path("", RedirectView.as_view(url="/sandbox/", permanent=False)),
    path("sandbox/", sandbox, name="sandbox"),
    path("sandbox/solana/", solana, name="sandbox-solana"),
    path("sandbox/platform/", platform_demo, name="sandbox-platform"),
    path("sandbox/platform/<str:filename>", walkthrough, name="sandbox-walkthrough"),
]
