"""Disposable, single-process browser lab. Never connect to the application database."""

import os
import secrets

import dj_database_url
from django.core.exceptions import ImproperlyConfigured

from .base import *  # noqa: F403
from .base import DATABASES as application_databases

# A deployment must provide its own database, even if the normal .env is present.
dsn = os.environ.get("SANDBOX_DATABASE_URL", "")
if not dsn.startswith(("postgres://", "postgresql://")):
    raise ImproperlyConfigured("A separate agentops_sandbox PostgreSQL database is required")
sandbox_db = dj_database_url.parse(dsn)
del dsn
if (
    sandbox_db["ENGINE"] != "django.db.backends.postgresql"
    or sandbox_db["NAME"] != "agentops_sandbox"
    or sandbox_db["USER"] != "sandbox"
    or sandbox_db["HOST"] not in {"sandbox-db", "127.0.0.1", "localhost"}
    or sandbox_db.get("OPTIONS")
    or sandbox_db["NAME"] == application_databases["default"]["NAME"]
):
    raise ImproperlyConfigured("Set SANDBOX_DATABASE_URL to a separate agentops_sandbox database")
DATABASES = {"default": sandbox_db}
BROWSER_SANDBOX = True
SANDBOX_SOLANA = os.environ.get("SANDBOX_SOLANA") == "1"
ROOT_URLCONF = "src.sandbox.urls"
DEBUG = False
SECRET_KEY = secrets.token_urlsafe(64)
CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
EMAIL_BACKEND = "django.core.mail.backends.dummy.EmailBackend"
SESSION_COOKIE_NAME = "agentops_sandbox"
CSRF_COOKIE_NAME = "agentops_sandbox_csrf"
SESSION_COOKIE_PATH = CSRF_COOKIE_PATH = "/sandbox/"
SESSION_COOKIE_AGE = 3600
SESSION_COOKIE_SAMESITE = CSRF_COOKIE_SAMESITE = "Strict"
SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = os.environ.get("SANDBOX_HTTPS") == "1"
if SESSION_COOKIE_SECURE:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SECURE_SSL_REDIRECT = True
CORS_ALLOWED_ORIGINS = CSRF_TRUSTED_ORIGINS = []
DATA_UPLOAD_MAX_MEMORY_SIZE = 2048
DATA_UPLOAD_MAX_NUMBER_FIELDS = 2
DATA_UPLOAD_MAX_NUMBER_FILES = 0
NOVA_TRACING_ENABLED = False
NOVA_SETTINGS = {"TRACING_ENABLED": False}

LOCAL_SAAS_ENABLED = BILLING_ENABLED = DEMO_TRIAGE_ENABLED = False
TRIAGE_COMMERCIAL_PILOT_ENABLED = HELPDESK_LOCAL_ENABLED = False
LLM_CONNECTIONS_ENABLED = False
LLM_ALLOWED_BASE_URLS = []
LLM_SECRET_BINDINGS = LLM_RUNTIME_SECRETS = KNOWLEDGE_BASE_PROFILES = {}
KNOWLEDGE_BASE_SEARCH_URL = ""
OPENAI_API_KEY = OPENAI_BASE_URL = None

# Used only as a stable identity for the synthetic intent. No HTTP adapter
# can be constructed without a token. Only the sandbox drives the lease.
SIDE_EFFECTS_ENABLED = True
SIDE_EFFECTS_DEMO_PROVIDER_URL = "http://127.0.0.1:1"
SIDE_EFFECTS_DEMO_PROVIDER_TOKEN = ""
SIDE_EFFECTS_DEMO_IDEMPOTENCY_WINDOW_SECONDS = 0
SIDE_EFFECTS_POLICY = "strict"
SIDE_EFFECTS_LEASE_SECONDS = 3
OUTBOX_LEASE_SECONDS = 10
