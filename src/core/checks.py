"""Deployment checks describe requirements; they do not configure the host."""

from urllib.parse import urlsplit

from django.conf import settings
from django.core.checks import Error, Tags, Warning, register


def _secure_origin(origin):
    try:
        parsed = urlsplit(origin)
        _ = parsed.port
        return (
            parsed.scheme == "https" and bool(parsed.netloc) and "*" not in origin
            and parsed.username is None and parsed.password is None
            and not parsed.path and not parsed.query and not parsed.fragment
        )
    except (ValueError, TypeError):
        return False


@register(Tags.security, deploy=True)
def platform_deployment_checks(app_configs, **kwargs):
    if settings.DEBUG:
        return []
    findings = []
    cache = settings.CACHES.get("default", {})
    if cache.get("BACKEND") != "django.core.cache.backends.redis.RedisCache":
        findings.append(Error(
            "Production login limits require a shared Redis cache.",
            hint="Configure REDIS_URL on a private network; local memory is per process.",
            id="platform.E001",
        ))
    origins = [*settings.CORS_ALLOWED_ORIGINS, *settings.CSRF_TRUSTED_ORIGINS]
    if any(not _secure_origin(origin) for origin in origins):
        findings.append(Error(
            "Production CORS/CSRF origins must be explicit HTTPS origins.", id="platform.E002",
        ))
    if settings.NOVA_TRACING_ENABLED:
        findings.append(Warning(
            "Review third-party tracing exporters for data retention before production use.",
            hint="Application span privacy does not establish an external exporter's policy.",
            id="platform.W003",
        ))
    return findings
