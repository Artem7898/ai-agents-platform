"""Validate the production Compose policy without connecting to external services."""

import json
import os
import subprocess
import sys

import pytest


def import_settings(**overrides):
    environment = {
        **os.environ,
        "APP_IMAGE_REF": f"registry.example.test/agents@sha256:{'a' * 64}",
        "SECRET_KEY": "synthetic-compose-policy-test-only-not-a-deployment-credential",
        "DATABASE_URL": "postgresql://app:synthetic@db.example.test/agents?sslmode=verify-full",
        "REDIS_URL": "rediss://app:synthetic@cache.example.test/0",
        "ALLOWED_HOSTS": '["agents.example.test"]',
        "CSRF_TRUSTED_ORIGINS": '["https://agents.example.test"]',
        "CORS_ALLOWED_ORIGINS": "[]",
        "TRUST_PROXY_HEADERS": "true",
        "SECURE_SSL_REDIRECT": "true",
        "SECURE_HSTS_SECONDS": "3600",
        "FORWARDED_ALLOW_IPS": "",
        **overrides,
    }
    return subprocess.run(
        [
            sys.executable,
            "-c",
            "import json; from config.settings import prod_compose as settings; "
            "print(json.dumps([settings.DEBUG, settings.SESSION_COOKIE_SECURE, "
            "settings.CSRF_COOKIE_SECURE, settings.SECURE_SSL_REDIRECT, "
            "settings.DATABASES['default']['OPTIONS']['gssencmode']]))",
        ],
        env=environment,
        capture_output=True,
        check=False,
        text=True,
    )


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"DATABASE_URL": "postgresql://app:synthetic@db.example.test/agents"}, "verify-full"),
        ({"REDIS_URL": "redis://app:synthetic@cache.example.test/0"}, "REDIS_URL"),
        (
            {"REDIS_URL": "rediss://app:synthetic@cache.example.test/0?ssl_check_hostname=false"},
            "hostname verification",
        ),
        ({"ALLOWED_HOSTS": '[".example.test"]'}, "ALLOWED_HOSTS"),
        ({"CSRF_TRUSTED_ORIGINS": '["http://agents.example.test"]'}, "CSRF_TRUSTED_ORIGINS"),
        ({"CSRF_TRUSTED_ORIGINS": '["https://other.example.test"]'}, "CSRF_TRUSTED_ORIGINS"),
        ({"TRUST_PROXY_HEADERS": "false"}, "TLS proxy"),
        ({"FORWARDED_ALLOW_IPS": "*"}, "FORWARDED_ALLOW_IPS"),
        ({"FORWARDED_ALLOW_IPS": "0.0.0.0/0"}, "FORWARDED_ALLOW_IPS"),
        ({"APP_IMAGE_REF": "registry.example.test/agents:latest"}, "APP_IMAGE"),
    ],
)
def test_production_compose_rejects_unsafe_settings(overrides, reason):
    result = import_settings(**overrides)
    assert result.returncode != 0
    assert reason in result.stderr
    assert "app:synthetic" not in result.stderr


@pytest.mark.parametrize("forwarded_ips", ["", "127.0.0.1,::1"])
def test_production_compose_accepts_explicit_tls_settings(forwarded_ips):
    result = import_settings(FORWARDED_ALLOW_IPS=forwarded_ips)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == [False, True, True, True, "disable"]
