"""Shared settings. Production requirements are validated in prod.py."""

import re
from pathlib import Path
from typing import Any, Literal

import dj_database_url
from pydantic import Field, SecretStr, StrictFloat, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent.parent


class EnvSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
        hide_input_in_errors=True,
    )

    SECRET_KEY: str = "django-insecure-local-development-only"
    DATABASE_URL: str = f"sqlite:///{BASE_DIR / 'db.sqlite3'}"
    ALLOWED_HOSTS: list[str] = ["localhost", "127.0.0.1"]
    CORS_ALLOWED_ORIGINS: list[str] = []
    CSRF_TRUSTED_ORIGINS: list[str] = []
    REDIS_URL: str = ""
    LOG_LEVEL: str = "INFO"
    NOVA_TRACING_ENABLED: bool = False
    SECURE_SSL_REDIRECT: bool = True
    SECURE_HSTS_SECONDS: int = 3600
    TRUST_PROXY_HEADERS: bool = False
    KNOWLEDGE_BASE_SEARCH_URL: str = ""
    KNOWLEDGE_BASE_PROFILES: dict[str, dict[str, Any]] = {}
    TOOL_DISABLED_OWNER_IDS: list[int] = []
    TOOL_DISABLED_IDS: list[str] = []
    EXECUTION_MAX_BODY_BYTES: int = Field(default=65536, ge=1024, le=1048576)
    EXECUTION_BODY_TIMEOUT_SECONDS: float = Field(default=10, ge=1, le=60)
    EXECUTION_RATE_LIMIT: int = Field(default=60, ge=1, le=100000)
    EXECUTION_MAX_PENDING_RUNS: int = Field(default=100, ge=1, le=100000)
    HELPDESK_LOCAL_ENABLED: bool = False
    HELPDESK_WEBHOOK_MAX_AGE_SECONDS: int = Field(default=300, ge=30, le=3600)
    OPENAI_API_KEY: SecretStr | None = None
    OPENAI_BASE_URL: str | None = None
    LLM_ALLOWED_BASE_URLS: list[str] = ["https://api.openai.com/v1"]
    LLM_RUNTIME_SECRETS: dict[str, SecretStr] = {}
    LLM_SECRET_BINDINGS: dict[str, dict[str, Any]] = {}
    LLM_SECRET_CACHE_TTL_SECONDS: float = Field(default=30, ge=0, le=300)
    LLM_SECRET_CACHE_MAX_ENTRIES: int = Field(default=128, ge=1, le=1024)
    LLM_SECRET_TIMEOUT_SECONDS: float = Field(default=5, ge=0.1, le=30)
    LLM_VAULT_URL: str = ""
    LLM_VAULT_MOUNT: str = "secret"
    LLM_VAULT_NAMESPACE: str = ""
    LLM_VAULT_TOKEN: SecretStr | None = None
    LLM_VAULT_TOKEN_FILE: str | None = None
    LLM_AWS_REGION: str | None = None
    LLM_GCP_PROJECT: str | None = None
    LLM_CONNECTIONS_ENABLED: bool = True
    LLM_CONNECTION_SECRET_BACKEND: Literal["disabled", "file", "vault", "aws", "gcp"] = "disabled"
    LLM_CONNECTION_SECRET_DIRECTORY: str = str(BASE_DIR / ".secrets" / "llm-connections")
    LLM_CONNECTION_ENCRYPTION_KEYS: list[SecretStr] = []
    LLM_CONNECTION_SECRET_PREFIX: str = "ai-agents/connections"
    LLM_OPENROUTER_CALLBACK_URL: str = ""
    LLM_HUGGINGFACE_CLIENT_ID: str = ""
    LLM_HUGGINGFACE_CALLBACK_URL: str = ""
    OUTBOX_LEASE_SECONDS: float = Field(default=600, ge=3, le=86400)
    OUTBOX_MAX_ATTEMPTS: int = Field(default=3, ge=1, le=100)
    LLM_TRANSPORT_MAX_RETRIES: int = Field(default=2, ge=0, le=2)
    LLM_RETRY_BASE_SECONDS: float = Field(default=0.25, ge=0, le=10)
    LLM_RESERVATION_OVERHEAD_TOKENS: int = Field(default=512, ge=0, le=8192)
    LLM_RECOVERY_ENABLED: bool = False
    LLM_RECOVERY_INTERVAL_SECONDS: int = Field(default=60, ge=1, le=86400)
    LLM_RECOVERY_BATCH_SIZE: int = Field(default=100, ge=1, le=1000)
    LLM_RECOVERY_MIN_AGE_SECONDS: int = Field(default=60, ge=0, le=86400)
    LLM_MASK_CONTACTS_FOR_ALL_CALLS: bool = False
    BILLING_ENABLED: bool = False
    BILLING_MODE: Literal["test", "live"] = "test"
    # Local SaaS rehearsal only; managed account access remains fail-closed when disabled.
    LOCAL_SAAS_ENABLED: bool = False
    LOCAL_SAAS_MAX_MEMBERS: int = Field(default=3, ge=1, le=100)
    LOCAL_ACCOUNT_OUTBOX_KEYS: list[SecretStr] = []
    LOCAL_ACCOUNT_TOKEN_TTL_SECONDS: int = Field(default=3600, ge=60, le=86400)
    LOCAL_ACCOUNT_INVITE_TTL_SECONDS: int = Field(default=172800, ge=60, le=604800)
    TRIAL_RUN_LIMIT: int = Field(default=200, ge=1, le=100000)
    TRIAL_CALL_LIMIT: int = Field(default=1000, ge=1, le=1000000)
    TRIAL_TOKEN_LIMIT: int = Field(default=200000, ge=1, le=100000000)
    TRIAL_MEMBER_LIMIT: int = Field(default=3, ge=1, le=100)
    TRIAL_WORKFLOW_LIMIT: int = Field(default=1, ge=1, le=1000)
    TRIAL_CONCURRENT_COMMAND_LIMIT: int = Field(default=1, ge=1, le=100)
    TRIAL_PLATFORM_COST_LIMIT_MINOR: int = Field(default=500, ge=1, le=100000)
    DEMO_TRIAGE_ENABLED: bool = False
    DEMO_TRIAGE_SINK_URL: str = ""
    DEMO_TRIAGE_SINK_TOKEN: SecretStr | None = None
    DEMO_TRIAGE_COMMIT_BARRIER_SECONDS: float = Field(default=0, ge=0, le=60)
    DEMO_TRIAGE_COMMIT_BARRIER_RUN_ID: str = Field(default="", max_length=36)
    TRIAGE_COMMERCIAL_PILOT_ENABLED: bool = False
    TRIAGE_COMMERCIAL_PILOT_POLICY_FILE: str = ""
    TRIAGE_COMMERCIAL_PILOT_POLICY_SHA256: str = ""
    TRIAGE_COMMERCIAL_PILOT_MODEL: str = "qwen2.5:7b"
    TRIAGE_COMMERCIAL_PILOT_QUALIFICATION_FILE: str = ""
    TRIAGE_COMMERCIAL_PILOT_QUALIFICATION_SHA256: str = ""
    TRIAGE_COMMERCIAL_PILOT_BASELINE_FILE: str = ""
    TRIAGE_COMMERCIAL_PILOT_BASELINE_SHA256: str = ""
    TRIAGE_COMMERCIAL_PILOT_THRESHOLDS: dict[str, StrictFloat] = {}
    # Separate, opt-in external-operation lifecycle; legacy workflow delivery is unchanged.
    SIDE_EFFECTS_ENABLED: bool = False
    SIDE_EFFECTS_REQUIRE_INITIAL_APPROVAL: bool = False
    SIDE_EFFECTS_POLICY: Literal["strict", "provider_idempotent"] = "strict"
    SIDE_EFFECTS_DEMO_PROVIDER_URL: str = ""
    SIDE_EFFECTS_DEMO_PROVIDER_TOKEN: SecretStr | None = None
    SIDE_EFFECTS_LEASE_SECONDS: float = Field(default=30, ge=3, le=300)
    SIDE_EFFECTS_MAX_ATTEMPTS: int = Field(default=3, ge=1, le=10)
    SIDE_EFFECTS_MAX_RECONCILIATIONS: int = Field(default=5, ge=1, le=100)
    SIDE_EFFECTS_RECONCILE_BACKOFF_SECONDS: float = Field(default=5, ge=0.1, le=3600)
    SIDE_EFFECTS_DEMO_IDEMPOTENCY_WINDOW_SECONDS: int = Field(default=0, ge=0, le=86400)
    SIDE_EFFECTS_REVIEW_SLA_SECONDS: int = Field(default=900, ge=1, le=604800)

    @field_validator("LLM_SECRET_BINDINGS")
    @classmethod
    def validate_secret_bindings(cls, bindings):
        for alias, binding in bindings.items():
            if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", alias) is None:
                raise ValueError("Secret aliases must be bounded identifiers")
            if binding.get("backend") not in {"vault", "aws", "gcp"}:
                raise ValueError("Secret bindings require a supported backend")
        return bindings


env = EnvSettings()
SECRET_KEY = env.SECRET_KEY
KNOWLEDGE_BASE_SEARCH_URL = env.KNOWLEDGE_BASE_SEARCH_URL
KNOWLEDGE_BASE_PROFILES = env.KNOWLEDGE_BASE_PROFILES
TOOL_DISABLED_OWNER_IDS = env.TOOL_DISABLED_OWNER_IDS
TOOL_DISABLED_IDS = env.TOOL_DISABLED_IDS
EXECUTION_MAX_BODY_BYTES = env.EXECUTION_MAX_BODY_BYTES
EXECUTION_BODY_TIMEOUT_SECONDS = env.EXECUTION_BODY_TIMEOUT_SECONDS
EXECUTION_RATE_LIMIT = env.EXECUTION_RATE_LIMIT
EXECUTION_MAX_PENDING_RUNS = env.EXECUTION_MAX_PENDING_RUNS
HELPDESK_LOCAL_ENABLED = env.HELPDESK_LOCAL_ENABLED
HELPDESK_WEBHOOK_MAX_AGE_SECONDS = env.HELPDESK_WEBHOOK_MAX_AGE_SECONDS
OPENAI_API_KEY = env.OPENAI_API_KEY.get_secret_value() if env.OPENAI_API_KEY else None
OPENAI_BASE_URL = env.OPENAI_BASE_URL
LLM_ALLOWED_BASE_URLS = env.LLM_ALLOWED_BASE_URLS
LLM_RUNTIME_SECRETS = env.LLM_RUNTIME_SECRETS
LLM_SECRET_BINDINGS = env.LLM_SECRET_BINDINGS
LLM_SECRET_CACHE_TTL_SECONDS = env.LLM_SECRET_CACHE_TTL_SECONDS
LLM_SECRET_CACHE_MAX_ENTRIES = env.LLM_SECRET_CACHE_MAX_ENTRIES
LLM_SECRET_TIMEOUT_SECONDS = env.LLM_SECRET_TIMEOUT_SECONDS
LLM_VAULT_URL = env.LLM_VAULT_URL
LLM_VAULT_MOUNT = env.LLM_VAULT_MOUNT
LLM_VAULT_NAMESPACE = env.LLM_VAULT_NAMESPACE
LLM_VAULT_TOKEN = env.LLM_VAULT_TOKEN
LLM_VAULT_TOKEN_FILE = env.LLM_VAULT_TOKEN_FILE
LLM_AWS_REGION = env.LLM_AWS_REGION
LLM_GCP_PROJECT = env.LLM_GCP_PROJECT
LLM_CONNECTIONS_ENABLED = env.LLM_CONNECTIONS_ENABLED
LLM_CONNECTION_SECRET_BACKEND = env.LLM_CONNECTION_SECRET_BACKEND
LLM_CONNECTION_SECRET_DIRECTORY = env.LLM_CONNECTION_SECRET_DIRECTORY
LLM_CONNECTION_ENCRYPTION_KEYS = env.LLM_CONNECTION_ENCRYPTION_KEYS
LLM_CONNECTION_SECRET_PREFIX = env.LLM_CONNECTION_SECRET_PREFIX
LLM_OPENROUTER_CALLBACK_URL = env.LLM_OPENROUTER_CALLBACK_URL
LLM_HUGGINGFACE_CLIENT_ID = env.LLM_HUGGINGFACE_CLIENT_ID
LLM_HUGGINGFACE_CALLBACK_URL = env.LLM_HUGGINGFACE_CALLBACK_URL
OUTBOX_LEASE_SECONDS = env.OUTBOX_LEASE_SECONDS
OUTBOX_MAX_ATTEMPTS = env.OUTBOX_MAX_ATTEMPTS
LLM_TRANSPORT_MAX_RETRIES = env.LLM_TRANSPORT_MAX_RETRIES
LLM_RETRY_BASE_SECONDS = env.LLM_RETRY_BASE_SECONDS
LLM_RESERVATION_OVERHEAD_TOKENS = env.LLM_RESERVATION_OVERHEAD_TOKENS
LLM_RECOVERY_ENABLED = env.LLM_RECOVERY_ENABLED
LLM_RECOVERY_INTERVAL_SECONDS = env.LLM_RECOVERY_INTERVAL_SECONDS
LLM_RECOVERY_BATCH_SIZE = env.LLM_RECOVERY_BATCH_SIZE
LLM_RECOVERY_MIN_AGE_SECONDS = env.LLM_RECOVERY_MIN_AGE_SECONDS
LLM_MASK_CONTACTS_FOR_ALL_CALLS = env.LLM_MASK_CONTACTS_FOR_ALL_CALLS
BILLING_ENABLED = env.BILLING_ENABLED
BILLING_MODE = env.BILLING_MODE
LOCAL_SAAS_ENABLED = env.LOCAL_SAAS_ENABLED
LOCAL_SAAS_MAX_MEMBERS = env.LOCAL_SAAS_MAX_MEMBERS
LOCAL_ACCOUNT_OUTBOX_KEYS = env.LOCAL_ACCOUNT_OUTBOX_KEYS
LOCAL_ACCOUNT_TOKEN_TTL_SECONDS = env.LOCAL_ACCOUNT_TOKEN_TTL_SECONDS
LOCAL_ACCOUNT_INVITE_TTL_SECONDS = env.LOCAL_ACCOUNT_INVITE_TTL_SECONDS
TRIAL_RUN_LIMIT = env.TRIAL_RUN_LIMIT
TRIAL_CALL_LIMIT = env.TRIAL_CALL_LIMIT
TRIAL_TOKEN_LIMIT = env.TRIAL_TOKEN_LIMIT
TRIAL_MEMBER_LIMIT = env.TRIAL_MEMBER_LIMIT
TRIAL_WORKFLOW_LIMIT = env.TRIAL_WORKFLOW_LIMIT
TRIAL_CONCURRENT_COMMAND_LIMIT = env.TRIAL_CONCURRENT_COMMAND_LIMIT
TRIAL_PLATFORM_COST_LIMIT_MINOR = env.TRIAL_PLATFORM_COST_LIMIT_MINOR
DEMO_TRIAGE_ENABLED = env.DEMO_TRIAGE_ENABLED
DEMO_TRIAGE_SINK_URL = env.DEMO_TRIAGE_SINK_URL
DEMO_TRIAGE_SINK_TOKEN = (
    env.DEMO_TRIAGE_SINK_TOKEN.get_secret_value() if env.DEMO_TRIAGE_SINK_TOKEN else ""
)
DEMO_TRIAGE_COMMIT_BARRIER_SECONDS = env.DEMO_TRIAGE_COMMIT_BARRIER_SECONDS
DEMO_TRIAGE_COMMIT_BARRIER_RUN_ID = env.DEMO_TRIAGE_COMMIT_BARRIER_RUN_ID
TRIAGE_COMMERCIAL_PILOT_ENABLED = env.TRIAGE_COMMERCIAL_PILOT_ENABLED
TRIAGE_COMMERCIAL_PILOT_POLICY_FILE = env.TRIAGE_COMMERCIAL_PILOT_POLICY_FILE
TRIAGE_COMMERCIAL_PILOT_POLICY_SHA256 = env.TRIAGE_COMMERCIAL_PILOT_POLICY_SHA256
TRIAGE_COMMERCIAL_PILOT_POLICY_REQUIRED = False
TRIAGE_COMMERCIAL_PILOT_MODEL = env.TRIAGE_COMMERCIAL_PILOT_MODEL
TRIAGE_COMMERCIAL_PILOT_QUALIFICATION_FILE = env.TRIAGE_COMMERCIAL_PILOT_QUALIFICATION_FILE
TRIAGE_COMMERCIAL_PILOT_QUALIFICATION_SHA256 = env.TRIAGE_COMMERCIAL_PILOT_QUALIFICATION_SHA256
TRIAGE_COMMERCIAL_PILOT_BASELINE_FILE = env.TRIAGE_COMMERCIAL_PILOT_BASELINE_FILE
TRIAGE_COMMERCIAL_PILOT_BASELINE_SHA256 = env.TRIAGE_COMMERCIAL_PILOT_BASELINE_SHA256
TRIAGE_COMMERCIAL_PILOT_THRESHOLDS = env.TRIAGE_COMMERCIAL_PILOT_THRESHOLDS
SIDE_EFFECTS_ENABLED = env.SIDE_EFFECTS_ENABLED
SIDE_EFFECTS_REQUIRE_INITIAL_APPROVAL = env.SIDE_EFFECTS_REQUIRE_INITIAL_APPROVAL
SIDE_EFFECTS_POLICY = env.SIDE_EFFECTS_POLICY
SIDE_EFFECTS_DEMO_PROVIDER_URL = env.SIDE_EFFECTS_DEMO_PROVIDER_URL
SIDE_EFFECTS_DEMO_PROVIDER_TOKEN = (
    env.SIDE_EFFECTS_DEMO_PROVIDER_TOKEN.get_secret_value()
    if env.SIDE_EFFECTS_DEMO_PROVIDER_TOKEN
    else ""
)
SIDE_EFFECTS_LEASE_SECONDS = env.SIDE_EFFECTS_LEASE_SECONDS
SIDE_EFFECTS_MAX_ATTEMPTS = env.SIDE_EFFECTS_MAX_ATTEMPTS
SIDE_EFFECTS_MAX_RECONCILIATIONS = env.SIDE_EFFECTS_MAX_RECONCILIATIONS
SIDE_EFFECTS_RECONCILE_BACKOFF_SECONDS = env.SIDE_EFFECTS_RECONCILE_BACKOFF_SECONDS
SIDE_EFFECTS_DEMO_IDEMPOTENCY_WINDOW_SECONDS = env.SIDE_EFFECTS_DEMO_IDEMPOTENCY_WINDOW_SECONDS
SIDE_EFFECTS_REVIEW_SLA_SECONDS = env.SIDE_EFFECTS_REVIEW_SLA_SECONDS
DEBUG = False
ALLOWED_HOSTS = env.ALLOWED_HOSTS
INSTALLED_APPS = [
    "unfold",
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.postgres",
    "rest_framework",
    "rest_framework.authtoken",
    "corsheaders",
    "nova",
    "src.core",
    "src.agents",
    "src.runtimes",
    "src.usage",
    "src.billing",
    "src.console",
    "src.workflows",
    "src.runs",
    "src.triage",
    "src.side_effects",
    "src.helpdesk",
    "src.saas",
    "src.accounts",
    "src.trials",
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "src.api.body_limit.DjangoCommandBodyLimit",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "src.accounts.sessions.AccountSessionRevocationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
ASGI_APPLICATION = "config.asgi.application"
WSGI_APPLICATION = "config.wsgi.application"
ROOT_URLCONF = "config.urls"
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ]
        },
    }
]
# Persistent Django connections should be disabled in ASGI mode. The database
# or an external pooler provides connection pooling when required.
DATABASES = {
    "default": dj_database_url.parse(env.DATABASE_URL, conn_max_age=0, conn_health_checks=True)
}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
if env.REDIS_URL:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.redis.RedisCache",
            "LOCATION": env.REDIS_URL,
            "TIMEOUT": 300,
        }
    }
NOVA_CACHE_BACKEND = "memory"
NOVA_TRACING_ENABLED = env.NOVA_TRACING_ENABLED
NOVA_SETTINGS = {"TRACING_ENABLED": NOVA_TRACING_ENABLED}
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework.authentication.TokenAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_PARSER_CLASSES": ["rest_framework.parsers.JSONParser"],
    "DEFAULT_PAGINATION_CLASS": "rest_framework.pagination.LimitOffsetPagination",
    "PAGE_SIZE": 50,
    "DEFAULT_THROTTLE_CLASSES": [
        "rest_framework.throttling.AnonRateThrottle",
        "rest_framework.throttling.UserRateThrottle",
    ],
    "DEFAULT_THROTTLE_RATES": {"anon": "30/minute", "user": "300/minute"},
    "TEST_REQUEST_DEFAULT_FORMAT": "json",
}


# One content-free metadata channel for web, worker and dependency logs.
from src.core.logging import configure_logging  # noqa: E402

configure_logging()
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"metadata": {"()": "src.core.logging.MetadataLogFormatter"}},
    "handlers": {"console": {"class": "logging.StreamHandler", "formatter": "metadata"}},
    "root": {"handlers": ["console"], "level": env.LOG_LEVEL},
    "loggers": {
        name: {"handlers": ["console"], "level": "WARNING", "propagate": False}
        for name in (
            "django",
            "django.request",
            "django.server",
            "uvicorn",
            "uvicorn.error",
            "uvicorn.access",
            "httpx",
            "httpcore",
            "openai",
            "boto3",
            "botocore",
            "google.auth",
            "google.api_core",
            "google.cloud.secretmanager_v1",
            "google.cloud.secretmanager",
        )
    },
}
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True
STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"
CORS_ALLOW_ALL_ORIGINS = False
CORS_ALLOW_CREDENTIALS = False
CORS_ALLOWED_ORIGINS = env.CORS_ALLOWED_ORIGINS
CSRF_TRUSTED_ORIGINS = env.CSRF_TRUSTED_ORIGINS
SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_HTTPONLY = True
X_FRAME_OPTIONS = "DENY"
