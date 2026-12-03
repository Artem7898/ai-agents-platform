"""Explicit token/session adapters; mounted by the project URL configuration."""

from django.urls import path

from . import api

api_urlpatterns = [
    path("", api.OperationListView.as_view(), name="external-operation-list"),
    path("metrics/", api.OperationMetricsView.as_view(), name="external-operation-metrics"),
    path(
        "<uuid:operation_id>/", api.OperationDetailView.as_view(), name="external-operation-detail"
    ),
    path(
        "<uuid:operation_id>/decisions/",
        api.OperationDecisionView.as_view(),
        name="external-operation-decisions",
    ),
]

session_api_urlpatterns = [
    path("", api.SessionOperationListView.as_view(), name="console-external-operation-list"),
    path(
        "metrics/",
        api.SessionOperationMetricsView.as_view(),
        name="console-external-operation-metrics",
    ),
    path(
        "<uuid:operation_id>/",
        api.SessionOperationDetailView.as_view(),
        name="console-external-operation-detail",
    ),
    path(
        "<uuid:operation_id>/decisions/",
        api.SessionOperationDecisionView.as_view(),
        name="console-external-operation-decisions",
    ),
]

urlpatterns = api_urlpatterns
