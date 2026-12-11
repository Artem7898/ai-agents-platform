"""Production policy for the opt-in deployment under deploy/production."""

import os
import re
from copy import deepcopy
from ipaddress import ip_address
from urllib.parse import parse_qs, urlsplit

from django.core.exceptions import ImproperlyConfigured

from .base import env
from .prod import *  # noqa: F403
from .prod import DATABASES as _PROD_DATABASES


def _authenticated_url(value, schemes, label):
    try:
        parsed = urlsplit(value)
        if parsed.scheme in schemes and parsed.hostname and parsed.password and not parsed.fragment:
            _ = parsed.port
            return parsed
    except ValueError:
        pass
    raise ImproperlyConfigured(f"{label} must be an authenticated TLS endpoint")


database = _authenticated_url(env.DATABASE_URL, {"postgresql", "postgres"}, "DATABASE_URL")
if not database.username or parse_qs(database.query, keep_blank_values=True).get("sslmode") != [
    "verify-full"
]:
    raise ImproperlyConfigured("DATABASE_URL requires a login and sslmode=verify-full")
DATABASES = deepcopy(_PROD_DATABASES)
DATABASES["default"].setdefault("OPTIONS", {})["gssencmode"] = "disable"
DATABASES["default"]["OPTIONS"].setdefault("connect_timeout", 5)

redis = _authenticated_url(env.REDIS_URL, {"rediss"}, "REDIS_URL")
redis_options = parse_qs(redis.query, keep_blank_values=True)
if redis_options.get("ssl_cert_reqs", ["required"]) != ["required"] or redis_options.get(
    "ssl_check_hostname", ["true"]
) != ["true"]:
    raise ImproperlyConfigured("REDIS_URL requires certificate and hostname verification")

host_pattern = r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?"
if any(len(host) > 253 or re.fullmatch(host_pattern, host) is None for host in env.ALLOWED_HOSTS):
    raise ImproperlyConfigured("ALLOWED_HOSTS requires exact lowercase DNS names")


def _https_origin(value):
    try:
        origin = urlsplit(value)
        _ = origin.port
        return (
            origin.scheme == "https"
            and origin.hostname in env.ALLOWED_HOSTS
            and origin.username is None
            and value == f"https://{origin.netloc}"
        )
    except ValueError:
        return False


if not env.CSRF_TRUSTED_ORIGINS or not all(map(_https_origin, env.CSRF_TRUSTED_ORIGINS)):
    raise ImproperlyConfigured("CSRF_TRUSTED_ORIGINS requires HTTPS origins in ALLOWED_HOSTS")
if not env.TRUST_PROXY_HEADERS or not env.SECURE_SSL_REDIRECT or env.SECURE_HSTS_SECONDS < 1:
    raise ImproperlyConfigured("The Compose deployment requires trusted TLS proxy settings")
forwarded_ips = os.environ.get("FORWARDED_ALLOW_IPS", "")
if forwarded_ips:
    try:
        for value in forwarded_ips.split(","):
            ip_address(value.strip())
    except ValueError:
        raise ImproperlyConfigured(
            "FORWARDED_ALLOW_IPS requires exact proxy IP addresses"
        ) from None
if not re.fullmatch(r"(?:[^\s@]+@)?sha256:[a-f0-9]{64}", os.environ.get("APP_IMAGE_REF", "")):
    raise ImproperlyConfigured("APP_IMAGE must be pinned by SHA-256 digest or local image ID")
