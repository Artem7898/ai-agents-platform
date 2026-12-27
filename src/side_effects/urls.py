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
        "<uuid:operation_id>/revocations/",
        api.OperationRevocationView.as_view(),
        name="external-operation-revocations",
    ),
    path(
        "<uuid:operation_id>/decisions/",
        api.OperationDecisionView.as_view(),
        name="external-operation-decisions",
    ),
    path(
        "<uuid:operation_id>/transitions/",
        api.OperationTimelineView.as_view(),
        name="external-operation-transitions",
    ),
    path(
        "<uuid:operation_id>/timeline/<str:kind>/",
        api.OperationTimelineView.as_view(),
        name="external-operation-timeline",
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
        "<uuid:operation_id>/revocations/",
        api.SessionOperationRevocationView.as_view(),
        name="console-external-operation-revocations",
    ),
    path(
        "<uuid:operation_id>/decisions/",
        api.SessionOperationDecisionView.as_view(),
        name="console-external-operation-decisions",
    ),
    path(
        "<uuid:operation_id>/transitions/",
        api.SessionOperationTimelineView.as_view(),
        name="console-external-operation-transitions",
    ),
    path(
        "<uuid:operation_id>/timeline/<str:kind>/",
        api.SessionOperationTimelineView.as_view(),
        name="console-external-operation-timeline",
    ),
]

urlpatterns = api_urlpatterns
