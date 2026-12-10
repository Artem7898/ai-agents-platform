from django.urls import path

from .api import TrialResumeView, TrialStartView, TrialStatusView

urlpatterns = [
    path("", TrialStatusView.as_view(), name="trial-status"),
    path("start/", TrialStartView.as_view(), name="trial-start"),
    path("runs/<uuid:run_id>/resume/", TrialResumeView.as_view(), name="trial-resume"),
]
