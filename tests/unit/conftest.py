"""Opt-in instrumentation for the four application-managed HTTP clients."""

import ssl

import httpx
import pytest


@pytest.fixture(params=["t01", "t02"])
def observed_http_client(request, monkeypatch, tmp_path):
    # Keep this test independent of the runner's proxy and trust store. A
    # missing CA file would make an environment-sensitive client fail at init.
    environment = {
        "HTTP_PROXY": "http://http-proxy.invalid:8001",
        "HTTPS_PROXY": "http://https-proxy.invalid:8002",
        "ALL_PROXY": "http://fallback-proxy.invalid:8003",
        "NO_PROXY": "bypass.invalid",
        "SSL_CERT_FILE": str(tmp_path / "missing-ca.pem"),
        "SSL_CERT_DIR": str(tmp_path / "missing-ca-directory"),
    }
    for name, value in environment.items():
        monkeypatch.delenv(name.lower(), raising=False)
        if request.param == "t02":
            monkeypatch.setenv(name, value)
        else:
            monkeypatch.delenv(name, raising=False)

    created = []
    original = httpx.AsyncClient.__init__

    def observe(client, *args, **kwargs):
        original(client, *args, **kwargs)
        created.append((client, kwargs.get("trust_env"), kwargs.get("limits")))

    monkeypatch.setattr(httpx.AsyncClient, "__init__", observe)

    def inspect_client():
        [(client, trust_env, limits)] = created
        assert trust_env is False
        assert client.trust_env is False and not client.follow_redirects
        # Inspect the actual HTTPX TLS context without making a connection.
        context = client._transport._pool._ssl_context
        assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname
        return client, limits

    return inspect_client
