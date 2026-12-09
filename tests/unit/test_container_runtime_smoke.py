import pytest

from scripts.container_runtime_smoke import READINESS_PATH, validate_database_url


@pytest.mark.parametrize(
    "url",
    [
        "",
        "sqlite:///test.db",
        "postgresql://user:pass@customer.example/test_smoke",
        "postgresql://user:pass@127.0.0.1/customer_production",
        "postgresql://user:pass@127.0.0.1/%63ustomer_production",
    ],
)
def test_image_smoke_rejects_remote_and_non_test_databases(url):
    with pytest.raises(ValueError, match="isolated"):
        validate_database_url(url)


@pytest.mark.parametrize("name", ["image_smoke", "audit_image", "security_image", "test_image"])
def test_image_smoke_accepts_only_explicit_loopback_test_scopes(name):
    validate_database_url(f"postgresql://user:pass@127.0.0.1:55432/{name}")


def test_image_smoke_uses_actual_django_readiness_route():
    from django.urls import resolve, reverse

    from config.urls import readiness_check

    assert reverse("readiness-check") == READINESS_PATH
    assert resolve(READINESS_PATH).func is readiness_check
