"""Read-only deployment checks without connection strings or application data."""

from __future__ import annotations

import importlib.metadata
import os
import platform
import re
from typing import Any

from django.conf import settings


def database_role_report(database_connection=None) -> dict[str, Any]:
    if database_connection is None:
        from django.db import connection

        database_connection = connection
    if database_connection.vendor != "postgresql":
        return {"supported": False, "safe_runtime_role": False, "reason": "postgresql_required"}
    with database_connection.cursor() as cursor:
        cursor.execute(
            "SELECT current_user, current_database(), r.rolsuper, r.rolcreatedb, "
            "r.rolcreaterole, r.rolreplication, r.rolbypassrls, d.datdba=r.oid, "
            "has_database_privilege(current_user,current_database(),'CREATE'), "
            "has_database_privilege(current_user,current_database(),'TEMP'), "
            "EXISTS (SELECT 1 FROM pg_namespace n WHERE n.nspowner=r.oid "
            "AND n.nspname !~ '^pg_' AND n.nspname<>'information_schema'), "
            "EXISTS (SELECT 1 FROM pg_namespace n WHERE n.nspname !~ '^pg_' "
            "AND n.nspname<>'information_schema' "
            "AND has_schema_privilege(current_user,n.oid,'CREATE')), "
            "EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
            "WHERE c.relowner=r.oid AND n.nspname !~ '^pg_' "
            "AND n.nspname<>'information_schema'), "
            "EXISTS (SELECT 1 FROM pg_roles p WHERE p.oid<>r.oid "
            "AND pg_has_role(r.oid,p.oid,'MEMBER') AND (p.rolsuper OR p.rolcreatedb "
            "OR p.rolcreaterole OR p.rolreplication OR p.rolbypassrls OR p.oid=d.datdba "
            "OR has_database_privilege(p.oid,d.oid,'CREATE') "
            "OR has_database_privilege(p.oid,d.oid,'TEMP') "
            "OR EXISTS (SELECT 1 FROM pg_namespace n WHERE (n.nspowner=p.oid "
            "OR has_schema_privilege(p.oid,n.oid,'CREATE')) "
            "AND n.nspname !~ '^pg_' AND n.nspname<>'information_schema') "
            "OR EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
            "WHERE c.relowner=p.oid AND n.nspname !~ '^pg_' "
            "AND n.nspname<>'information_schema'))) "
            "FROM pg_roles r CROSS JOIN pg_database d "
            "WHERE r.rolname=current_user AND d.datname=current_database()"
        )
        row = cursor.fetchone()
    if row is None:
        return {"supported": True, "safe_runtime_role": False, "reason": "role_not_observed"}
    checks = dict(
        zip(
            (
                "superuser",
                "create_database",
                "create_role",
                "replication",
                "bypass_rls",
                "database_owner",
                "database_create",
                "temporary_tables",
                "schema_owner",
                "schema_create",
                "relation_owner",
                "privileged_role_membership",
            ),
            map(bool, row[2:]),
            strict=True,
        )
    )
    return {
        "supported": True,
        "role": row[0],
        "database": row[1],
        "safe_runtime_role": not any(checks.values()),
        "unsafe_capabilities": checks,
        "scope": "current_database_and_role_memberships",
    }


def deployment_report(
    *, process_label: str = "unspecified", database_connection=None
) -> dict[str, Any]:
    release_sha = os.environ.get("APP_RELEASE_SHA", "")
    if re.fullmatch(r"[0-9a-fA-F]{40,64}", release_sha) is None:
        release_sha = ""
    return {
        "report_version": 1,
        "process_id": os.getpid(),
        "process_label": process_label,
        "process_label_source": "operator_supplied",
        "release_sha": release_sha or None,
        "django_version": importlib.metadata.version("Django"),
        "drf_version": importlib.metadata.version("djangorestframework"),
        "python_version": platform.python_version(),
        "platform": platform.system(),
        "database_role": database_role_report(database_connection),
        "configuration": {
            "debug": bool(settings.DEBUG),
            "secure_session_cookie": bool(settings.SESSION_COOKIE_SECURE),
            "secure_csrf_cookie": bool(settings.CSRF_COOKIE_SECURE),
            "https_redirect": bool(getattr(settings, "SECURE_SSL_REDIRECT", False)),
            "hsts_seconds": int(getattr(settings, "SECURE_HSTS_SECONDS", 0)),
            "trusted_proxy_header_configured": bool(
                getattr(settings, "SECURE_PROXY_SSL_HEADER", None)
            ),
            "shared_redis_cache": "redis"
            in str(settings.CACHES["default"].get("BACKEND", "")).lower(),
        },
        "limits": (
            "Read-only observation in this command process. It does not verify another PID, "
            "TLS proxy behavior, network isolation, MFA, encrypted storage or backups."
        ),
    }
