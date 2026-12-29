"""Fail-closed, opt-in qualification for the supervised Ollama triage pilot."""

import asyncio
import math
import re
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

from .evaluation import MAX_TICKETS, EvaluationMetadata, decode_json, read_json
from .prompts import get_pilot_prompt, pilot_prompt_by_digest
from .scenario import TRIAGE_MAX_OUTPUT_TOKENS, triage_workflow_spec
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


def _metric_values(overall: dict) -> dict:
    outcomes = overall["per_outcome"]
    return {
        "macro_f1": overall["macro_f1"],
        "critical_recall": overall["critical_recall"],
        "handoff_f1": outcomes["handoff"]["f1"],
        "reject_f1": outcomes["reject"]["f1"],
        "invalid_output_rate": overall["invalid_output_rate"],
    }


def _require_report_format(report: object) -> dict:
    if (
        not isinstance(report, dict)
        or type(report.get("format_version")) is not int
        or report["format_version"] != 1
        or report.get("scope") != "offline_scoring_of_supplied_predictions"
    ):
        raise PilotQualificationError()
    return report


def read_pilot_evaluation_report(path) -> tuple[dict, str]:
    report, digest = read_json(path, limit=_MAX_REPORT_BYTES)
    return _require_report_format(report), digest


def _comparison_identity(report: dict) -> tuple:
    """Validate and bind evidence while allowing a deliberate recipe change."""
    _require_report_format(report)
    metadata = EvaluationMetadata.model_validate(report["metadata"])
    files = report["files_sha256"]
    contract = OutputSchemaRegistry.get(SCHEMA_REF)
    overall = report["model"]["overall"]
    held_out_check = report["held_out_thread_check"]
    development = files.get("development_inputs")
    development_checked = (
        held_out_check == "checked"
        and isinstance(development, str)
        and bool(_HASH.fullmatch(development))
    )
    no_development = held_out_check == "not_supplied" and "development_inputs" not in files
    if (
        metadata.prediction_source != "model"
        or metadata.model_version is None
        or metadata.model_digest is None
        or metadata.inputs_sha256 != files["inputs"]
        or metadata.prompt_sha256 != files["prompt"]
        or not all(
            isinstance(files.get(name), str) and _HASH.fullmatch(files[name])
            for name in ("inputs", "labels", "predictions", "metadata", "prompt")
        )
        or not (development_checked or no_development)
        or report["schema"] != {**SCHEMA_REF, "fingerprint": contract.fingerprint}
        or overall["critical_category"] not in CATEGORIES
        or not _support(overall["count"], minimum=1, maximum=MAX_TICKETS)
        or not _support(overall["critical_support"], minimum=1, maximum=overall["count"])
    ):
        raise PilotQualificationError()
    corpus = (
        files["inputs"],
        files["labels"],
        development,
        metadata.dataset_kind,
        held_out_check,
        overall["critical_category"],
        overall["count"],
        overall["critical_support"],
    )
    return corpus, metadata.model_dump(mode="json"), overall


def compare_pilot_reports(candidate: dict, baseline: dict, baseline_sha256: str) -> dict:
    if not isinstance(baseline_sha256, str) or not _HASH.fullmatch(baseline_sha256):
        raise PilotQualificationError()
    candidate_corpus, candidate_metadata, candidate_overall = _comparison_identity(candidate)
    baseline_corpus, baseline_metadata, baseline_overall = _comparison_identity(baseline)
    if candidate_corpus != baseline_corpus:
        raise PilotQualificationError()
    current_metrics = _metric_values(candidate_overall)
    baseline_metrics = _metric_values(baseline_overall)
    results = {}
    for name, candidate_value in current_metrics.items():
        after = _score(candidate_value)
        before = _score(baseline_metrics[name])
        results[name] = {
            "baseline": before,
            "candidate": after,
            "delta": after - before,
            "no_regression": after <= before if name == "invalid_output_rate" else after >= before,
        }
    return {
        "version": 1,
        "baseline_report_sha256": baseline_sha256,
        "baseline_metadata": baseline_metadata,
        "candidate_metadata": candidate_metadata,
        "metrics": results,
        "passed": all(item["no_regression"] for item in results.values()),
    }


def _thresholds() -> dict[str, float]:
    configured = getattr(settings, "TRIAGE_COMMERCIAL_PILOT_THRESHOLDS", {})
    if not isinstance(configured, dict) or configured.keys() - DEFAULT_THRESHOLDS.keys():
        raise PilotQualificationError()
    return DEFAULT_THRESHOLDS | {key: _score(value) for key, value in configured.items()}


def _candidate_model() -> str:
    return getattr(settings, "TRIAGE_COMMERCIAL_PILOT_MODEL", PILOT_MODEL)


def canonical_prompt_sha256(revision: str = "legacy") -> str:
    return get_pilot_prompt(revision).sha256


def assess_pilot_report(report: dict) -> dict[str, Any]:
    """Evaluate separately the scoring targets and the external admission prerequisites."""
    metadata = EvaluationMetadata.model_validate(report["metadata"])
    overall = report["model"]["overall"]
    outcomes = overall["per_outcome"]
    stats = _metric_values(overall)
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
    try:
        expected_prompt = pilot_prompt_by_digest(metadata.prompt_sha256).sha256
    except ValueError:
        expected_prompt = None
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


def load_pinned_qualification(*, require_comparison: bool = True) -> EvaluationMetadata:
    path = getattr(settings, "TRIAGE_COMMERCIAL_PILOT_QUALIFICATION_FILE", "")
    digest = getattr(settings, "TRIAGE_COMMERCIAL_PILOT_QUALIFICATION_SHA256", "")
    if not path or not isinstance(digest, str) or not _HASH.fullmatch(digest):
        raise PilotQualificationError()
    try:
        report, observed = read_pilot_evaluation_report(path)
        if (
            observed != digest
            or report.get("commercial_pilot") != assess_pilot_report(report)
            or report["commercial_pilot"]["eligible_for_supervised_admission"] is not True
        ):
            raise PilotQualificationError()
        metadata = EvaluationMetadata.model_validate(report["metadata"])
        if (
            require_comparison
            or "baseline_comparison" in report
            or metadata.prompt_sha256 != get_pilot_prompt("legacy").sha256
        ):
            baseline_path = getattr(settings, "TRIAGE_COMMERCIAL_PILOT_BASELINE_FILE", "")
            baseline_sha256 = getattr(settings, "TRIAGE_COMMERCIAL_PILOT_BASELINE_SHA256", "")
            if not (
                isinstance(report.get("baseline_comparison"), dict)
                and baseline_path
                and isinstance(baseline_sha256, str)
                and _HASH.fullmatch(baseline_sha256)
            ):
                raise PilotQualificationError()
            baseline, observed_baseline = read_pilot_evaluation_report(baseline_path)
            if observed_baseline != baseline_sha256:
                raise PilotQualificationError()
            comparison = compare_pilot_reports(report, baseline, baseline_sha256)
            if (
                comparison != report.get("baseline_comparison")
                or not comparison["passed"]
                or report.get("ready_for_new_admission") is not True
            ):
                raise PilotQualificationError()
        if require_comparison:
            from .pilot_policy import check_policy_report, policy_required

            if policy_required():
                check_policy_report(report, metadata)
        return metadata
    except (OSError, KeyError, TypeError, AttributeError, ValueError, RecursionError):
        raise PilotQualificationError() from None


def _require_pilot_definition(
    spec: WorkflowSpec, agents: dict, runtimes: dict, *, require_comparison: bool = True
) -> tuple[EvaluationMetadata, RuntimeSpec]:
    qualification = load_pinned_qualification(require_comparison=require_comparison)
    prompt = pilot_prompt_by_digest(qualification.prompt_sha256)
    first = spec.nodes[0]
    expected = triage_workflow_spec(
        name=spec.name,
        version=spec.version,
        agent_id=first.agent_id,
        schema_version=2,
        prompt=prompt,
    )
    if (
        first.id != "classify"
        or spec.nodes != expected.nodes
        or spec.edges != expected.edges
        or spec.limits != expected.limits
        or spec.output_node_id != expected.output_node_id
    ):
        raise PilotQualificationError()
    agent = AgentSpec.model_validate(agents.get(str(first.agent_id), {}).get("spec"))
    runtime = RuntimeSpec.model_validate(runtimes.get(str(agent.runtime_id)))
    endpoint = validate_runtime_endpoint(runtime.base_url, runtime.profile)
    if require_comparison:
        from .pilot_policy import load_policy, policy_required

        if policy_required():
            load_policy().check_model(endpoint, qualification)
    if (
        agent.model_name != qualification.model
        or agent.system_prompt != prompt.system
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
        or runtime.capabilities.token_limit_parameter != "max_tokens"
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
    binding = (
        pilot_creation_commands().filter(run_id=run.pk).values_list("payload", flat=True).first()
    )
    if not binding:
        raise PilotQualificationError()
    governed = "pilot_policy_sha256" in binding or "pilot_handoff" in binding
    if governed:
        from .pilot_policy import load_policy

        policy = load_policy()
        if (
            not settings.TRIAGE_COMMERCIAL_PILOT_ENABLED
            or binding.get("pilot_policy_sha256") != settings.TRIAGE_COMMERCIAL_PILOT_POLICY_SHA256
            or binding.get("pilot_handoff") != policy.route()
            or run.billing_owner_id != policy.owner_id
        ):
            raise PilotQualificationError()
        policy.check_route(run.billing_owner_id)
    spec = WorkflowSpec.model_validate(run.workflow_snapshot)
    OutputSchemaRegistry.resolve_snapshot(spec.nodes[0], run.output_schema_snapshots)
    return _require_pilot_definition(
        spec, run.agent_snapshots, run.runtime_snapshots, require_comparison=governed
    )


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
        messages = parameters.get("messages")
        prompt = pilot_prompt_by_digest(qualified.prompt_sha256)
        if (
            context.node_id != "classify"
            or str(runtime_id) != runtime.id
            or parameters.keys()
            != {"model", "temperature", "max_tokens", "messages", "response_format"}
            or parameters.get("model") != qualified.model
            or type(parameters.get("temperature")) not in (float, int)
            or parameters.get("temperature") != qualified.temperature
            or type(parameters.get("max_tokens")) is not int
            or parameters.get("max_tokens") != qualified.max_output_tokens
            or parameters.get("response_format") != pilot_response_format()
            or not isinstance(messages, list)
            or len(messages) < 2
            or messages[0] != {"role": "system", "content": prompt.system}
            or any(
                not isinstance(message, dict)
                or message.keys() != {"role", "content"}
                or message["role"] != "user"
                or not isinstance(message["content"], str)
                for message in messages[1:]
            )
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
