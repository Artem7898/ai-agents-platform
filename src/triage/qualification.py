"""Fail-closed, opt-in qualification for the supervised Ollama triage pilot."""

import asyncio
import hashlib
import json
import math
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from asgiref.sync import sync_to_async
from django.conf import settings
from django.core.exceptions import ValidationError as DjangoValidationError
from openai import AsyncOpenAI

from src.agents.json_schema import strict_json_schema
from src.agents.schemas import AgentSpec
from src.runtimes.policies import canonicalize_endpoint, validate_runtime_endpoint
from src.runtimes.schemas import RuntimeSpec
from src.usage.contracts import InvocationContext
from src.workflows.output_schemas import OutputSchemaRegistry
from src.workflows.schemas import WorkflowSpec

from .evaluation import EvaluationMetadata, decode_json, read_json, read_regular_bytes
from .scenario import (
    PROMPT_TEMPLATE,
    SYSTEM_PROMPT_V2,
    TRIAGE_MAX_OUTPUT_TOKENS,
    triage_workflow_spec,
)
from .schemas import CATEGORIES, TicketClassificationV2

PILOT_MODEL = "qwen2.5:7b"
PILOT_REPORT_PAYLOAD_FIELD = "triage_qualification_sha256"
SCHEMA_REF = {"id": "ticket_classification", "version": 2}
DEFAULT_THRESHOLDS = {
    "macro_f1": 0.85,
    "critical_recall": 0.95,
    "handoff_f1": 0.85,
    "reject_f1": 0.85,
    "invalid_output_rate": 0.02,
}
_HASH = re.compile(r"^[a-f0-9]{64}$")
_PROMPT = Path(__file__).parent / "data" / "evaluation" / "prompt.json"
_MAX_REPORT_BYTES = 128_000
_MAX_IDENTITY_BYTES = 1_000_000


class PilotQualificationError(ValueError):
    """A static public refusal that does not expose deployment evidence or input."""

    def __init__(self):
        super().__init__("Commercial triage model qualification is unavailable or invalid")


def _score(value) -> float:
    if type(value) not in (float, int) or not 0 <= value <= 1 or not math.isfinite(value):
        raise PilotQualificationError()
    return float(value)


def _support(value, *, minimum=30, maximum=500) -> bool:
    return type(value) is int and minimum <= value <= maximum


def _thresholds() -> dict[str, float]:
    configured = getattr(settings, "TRIAGE_COMMERCIAL_PILOT_THRESHOLDS", {})
    if not isinstance(configured, dict) or configured.keys() - DEFAULT_THRESHOLDS.keys():
        raise PilotQualificationError()
    return DEFAULT_THRESHOLDS | {key: _score(value) for key, value in configured.items()}


def _candidate_model() -> str:
    return getattr(settings, "TRIAGE_COMMERCIAL_PILOT_MODEL", PILOT_MODEL)


def canonical_prompt_sha256() -> str:
    content = read_regular_bytes(_PROMPT, limit=64_000)
    if json.loads(content) != {"system": SYSTEM_PROMPT_V2, "user_template": PROMPT_TEMPLATE}:
        raise PilotQualificationError()
    return hashlib.sha256(content).hexdigest()


def assess_pilot_report(report: dict) -> dict[str, Any]:
    """Evaluate separately the scoring targets and the external admission prerequisites."""
    metadata = EvaluationMetadata.model_validate(report["metadata"])
    overall = report["model"]["overall"]
    outcomes = overall["per_outcome"]
    stats = {
        "macro_f1": overall["macro_f1"],
        "critical_recall": overall["critical_recall"],
        "handoff_f1": outcomes["handoff"]["f1"],
        "reject_f1": outcomes["reject"]["f1"],
        "invalid_output_rate": overall["invalid_output_rate"],
    }
    thresholds = _thresholds()
    targets = {
        name: value is not None
        and (
            _score(value) <= thresholds[name]
            if name == "invalid_output_rate"
            else _score(value) >= thresholds[name]
        )
        for name, value in stats.items()
    }
    contract = OutputSchemaRegistry.get(SCHEMA_REF)
    expected_prompt = canonical_prompt_sha256()
    files = report["files_sha256"]
    support = all(
        _support(overall["per_category"][category]["support"]) for category in CATEGORIES
    ) and all(_support(outcomes[key]["support"]) for key in ("handoff", "reject"))
    checks = {
        "real_model_predictions": (
            metadata.prediction_source == "model"
            and metadata.model_version is not None
            and metadata.model_digest is not None
            and metadata.model == _candidate_model()
        ),
        "production_recipe": (
            metadata.prompt_sha256 == expected_prompt
            and files.get("prompt") == expected_prompt
            and metadata.temperature == 0
            and metadata.max_output_tokens == TRIAGE_MAX_OUTPUT_TOKENS
            and report["schema"]
            == {
                **SCHEMA_REF,
                "fingerprint": contract.fingerprint,
            }
        ),
        "held_out_checked": (
            report["held_out_thread_check"] == "checked"
            and metadata.inputs_sha256 == files.get("inputs")
            and all(
                isinstance(files.get(name), str) and bool(_HASH.fullmatch(files[name]))
                for name in ("inputs", "labels", "predictions", "metadata", "development_inputs")
            )
        ),
        "sufficient_support": (
            _support(overall["count"], minimum=300)
            and overall["critical_category"] == "Facturación"
            and _support(overall["critical_support"])
            and support
        ),
        # This remains an operator declaration, not an attestation by this evaluator.
        "customer_approved_data_declared": metadata.dataset_kind == "customer_approved",
    }
    return {
        "version": 1,
        "thresholds": thresholds,
        "metric_targets_met": targets,
        "checks": checks,
        "eligible_for_supervised_admission": all(checks.values()) and all(targets.values()),
    }


def load_pinned_qualification() -> EvaluationMetadata:
    path = getattr(settings, "TRIAGE_COMMERCIAL_PILOT_QUALIFICATION_FILE", "")
    digest = getattr(settings, "TRIAGE_COMMERCIAL_PILOT_QUALIFICATION_SHA256", "")
    if not path or not isinstance(digest, str) or not _HASH.fullmatch(digest):
        raise PilotQualificationError()
    try:
        report, observed = read_json(path, limit=_MAX_REPORT_BYTES)
        if (
            observed != digest
            or not isinstance(report, dict)
            or report.get("format_version") != 1
            or report.get("scope") != "offline_scoring_of_supplied_predictions"
            or report.get("commercial_pilot") != assess_pilot_report(report)
            or report["commercial_pilot"]["eligible_for_supervised_admission"] is not True
        ):
            raise PilotQualificationError()
        return EvaluationMetadata.model_validate(report["metadata"])
    except (OSError, KeyError, TypeError, AttributeError, ValueError, RecursionError):
        raise PilotQualificationError() from None


def _require_pilot_definition(
    spec: WorkflowSpec, agents: dict, runtimes: dict
) -> tuple[EvaluationMetadata, RuntimeSpec]:
    first = spec.nodes[0]
    expected = triage_workflow_spec(
        name=spec.name, version=spec.version, agent_id=first.agent_id, schema_version=2
    )
    if (
        first.id != "classify"
        or spec.nodes != expected.nodes
        or spec.edges != expected.edges
        or spec.limits != expected.limits
        or spec.output_node_id != expected.output_node_id
    ):
        raise PilotQualificationError()
    qualification = load_pinned_qualification()
    agent = AgentSpec.model_validate(agents.get(str(first.agent_id), {}).get("spec"))
    runtime = RuntimeSpec.model_validate(runtimes.get(str(agent.runtime_id)))
    endpoint = validate_runtime_endpoint(runtime.base_url, runtime.profile)
    if (
        agent.model_name != qualification.model
        or agent.system_prompt != SYSTEM_PROMPT_V2
        or agent.temperature != 0
        or agent.tool_ids
        or runtime.id != str(agent.runtime_id)
        or runtime.profile != "ollama"
        or not runtime.enabled
        or runtime.allowed_models != (qualification.model,)
        or runtime.fallback_targets
        or runtime.fallback_specs
        or not runtime.capabilities.structured_outputs
        or not runtime.capabilities.temperature
        or urlsplit(endpoint).path != "/v1"
    ):
        raise PilotQualificationError()
    return qualification, runtime


def require_pilot_workflow(
    spec: WorkflowSpec, agent_snapshots: dict, runtime_snapshots: dict
) -> str | None:
    """Check before queuing work. This boundary performs no network access."""
    if not getattr(settings, "TRIAGE_COMMERCIAL_PILOT_ENABLED", False) or not any(
        node.output_schema is not None and node.output_schema.id == SCHEMA_REF["id"]
        for node in spec.nodes
    ):
        return None
    try:
        _require_pilot_definition(spec, agent_snapshots, runtime_snapshots)
    except (ValueError, DjangoValidationError):
        raise PilotQualificationError() from None
    return settings.TRIAGE_COMMERCIAL_PILOT_QUALIFICATION_SHA256


def persisted_pilot_commands():
    """Only the server-written creation command establishes commercial scope."""
    from src.runs.models import OutboxMessage

    return OutboxMessage.objects.filter(
        topic="run_workflow", **{f"payload__{PILOT_REPORT_PAYLOAD_FIELD}__isnull": False}
    )


def pilot_creation_commands():
    digest = getattr(settings, "TRIAGE_COMMERCIAL_PILOT_QUALIFICATION_SHA256", "")
    commands = persisted_pilot_commands()
    if not isinstance(digest, str) or not _HASH.fullmatch(digest):
        return commands.none()
    return commands.filter(**{f"payload__{PILOT_REPORT_PAYLOAD_FIELD}": digest})


def require_qualified_pilot_run(run) -> tuple[EvaluationMetadata, RuntimeSpec]:
    if not pilot_creation_commands().filter(run_id=run.pk).exists():
        raise PilotQualificationError()
    spec = WorkflowSpec.model_validate(run.workflow_snapshot)
    OutputSchemaRegistry.resolve_snapshot(spec.nodes[0], run.output_schema_snapshots)
    return _require_pilot_definition(spec, run.agent_snapshots, run.runtime_snapshots)


@sync_to_async(thread_sensitive=True)
def _frozen_pilot_definition(run_id: UUID) -> tuple[EvaluationMetadata, RuntimeSpec] | None:
    from src.runs.models import WorkflowRun

    run = WorkflowRun.objects.only(
        "workflow_snapshot", "output_schema_snapshots", "agent_snapshots", "runtime_snapshots"
    ).get(pk=run_id)
    nodes = run.workflow_snapshot.get("nodes", [])
    schemas = run.output_schema_snapshots
    if not (
        any(
            isinstance(node.get("output_schema"), dict)
            and node["output_schema"].get("id") == SCHEMA_REF["id"]
            for node in nodes
        )
        or any(
            isinstance(value, dict) and value.get("id") == SCHEMA_REF["id"]
            for value in schemas.values()
        )
    ):
        return None
    return require_qualified_pilot_run(run)


async def ollama_json(client: httpx.AsyncClient, url: str, *, request: dict | None = None) -> dict:
    async with client.stream("GET" if request is None else "POST", url, json=request) as response:
        response.raise_for_status()
        if response.headers.get("Content-Encoding", "identity").lower() != "identity":
            raise PilotQualificationError()
        content = bytearray()
        async for chunk in response.aiter_raw(chunk_size=16_384):
            if len(content) + len(chunk) > _MAX_IDENTITY_BYTES:
                raise PilotQualificationError()
            content.extend(chunk)
    data = decode_json(content)
    if not isinstance(data, dict):
        raise PilotQualificationError()
    return data


async def _live_identity(endpoint: str, model: str) -> tuple[str, str]:
    native = endpoint.removesuffix("/v1")
    async with asyncio.timeout(6):
        async with httpx.AsyncClient(
            timeout=4,
            follow_redirects=False,
            trust_env=False,
            headers={"Accept-Encoding": "identity"},
        ) as client:
            version = (await ollama_json(client, native + "/api/version")).get("version")
            tags = (await ollama_json(client, native + "/api/tags")).get("models")
    if not isinstance(version, str) or not isinstance(tags, list):
        raise PilotQualificationError()
    matches = [
        entry
        for entry in tags
        if isinstance(entry, dict) and model in (entry.get("name"), entry.get("model"))
    ]
    if len(matches) != 1 or not isinstance(matches[0].get("digest"), str):
        raise PilotQualificationError()
    digest = matches[0]["digest"].removeprefix("sha256:")
    if not _HASH.fullmatch(digest):
        raise PilotQualificationError()
    return version, digest


def pilot_response_format() -> dict:
    return {
        "type": "json_schema",
        "json_schema": {
            "name": TicketClassificationV2.__name__,
            "strict": True,
            "schema": strict_json_schema(TicketClassificationV2.model_json_schema()),
        },
    }


async def require_live_ollama_identity(endpoint: str, qualified: EvaluationMetadata) -> None:
    version, digest = await _live_identity(endpoint, qualified.model)
    if (
        version != qualified.model_version
        or qualified.model_digest is None
        or digest != qualified.model_digest.removeprefix("sha256:")
    ):
        raise PilotQualificationError()


async def verify_pilot_dispatch(
    context: InvocationContext, parameters: dict, client: AsyncOpenAI, *, runtime_id: UUID | None
) -> None:
    """A model tag is mutable. Recheck the live identity before each physical attempt."""
    if not getattr(settings, "TRIAGE_COMMERCIAL_PILOT_ENABLED", False):
        return
    try:
        selected = await _frozen_pilot_definition(context.run_id)
        if selected is None:
            return
        qualified, runtime = selected
        endpoint = validate_runtime_endpoint(runtime.base_url, "ollama")
        if (
            context.node_id != "classify"
            or str(runtime_id) != runtime.id
            or parameters.get("model") != qualified.model
            or parameters.get("temperature") != qualified.temperature
            or parameters.get(runtime.capabilities.token_limit_parameter)
            != TRIAGE_MAX_OUTPUT_TOKENS
            or parameters.get("tools")
            or parameters.get("stream")
            or parameters.get("response_format") != pilot_response_format()
            or canonicalize_endpoint(str(client.base_url)) != endpoint
        ):
            raise PilotQualificationError()
        await require_live_ollama_identity(endpoint, qualified)
    except (
        OSError,
        TimeoutError,
        ValueError,
        AttributeError,
        KeyError,
        TypeError,
        DjangoValidationError,
        httpx.HTTPError,
        RecursionError,
    ):
        raise PilotQualificationError() from None
