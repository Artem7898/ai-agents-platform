"""The deployment diagnostic observes metadata and never exposes URL secrets."""

import io
import json
from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from src.core.deployment import deployment_report

pytestmark = pytest.mark.django_db


def test_deployment_report_contains_versions_without_connection_credentials(settings, monkeypatch):
    marker = "artificial-private-config-marker"
    monkeypatch.setenv("APP_RELEASE_SHA", marker)
    settings.SECRET_KEY = marker
    settings.CACHES = {
        "default": {"BACKEND": "django.core.cache.backends.redis.RedisCache", "LOCATION": marker}
    }
    report = deployment_report(process_label="web")
    assert report["django_version"].startswith("5.2.")
    assert report["drf_version"].startswith("3.")
    assert report["process_label"] == "web"
    assert report["process_label_source"] == "operator_supplied"
    assert report["configuration"]["shared_redis_cache"] is True
    assert report["release_sha"] is None
    assert marker not in json.dumps(report)
    assert "DATABASE_URL" not in report


def test_deployment_role_health_gate_fails_on_privileged_login():
    output = io.StringIO()
    report = {"database_role": {"safe_runtime_role": False}}
    with patch(
        "src.core.management.commands.deployment_security_report.deployment_report",
        return_value=report,
    ):
        with pytest.raises(CommandError, match="unsuitable"):
            call_command("deployment_security_report", fail_on_unsafe_role=True, stdout=output)
    assert json.loads(output.getvalue()) == report


def test_deployment_report_redacts_driver_failure_details():
    with patch(
        "src.core.management.commands.deployment_security_report.deployment_report",
        side_effect=RuntimeError("postgresql://secret:password@host/private"),
    ):
        with pytest.raises(CommandError) as caught:
            call_command("deployment_security_report")
    assert str(caught.value) == "Deployment inspection failed: RuntimeError"
