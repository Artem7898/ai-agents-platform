"""Assignment and execution authorization; credentials never enter run snapshots."""

from typing import Any

from asgiref.sync import sync_to_async
from django.core.exceptions import ValidationError as DjangoValidationError
from django.utils import timezone
from pydantic import TypeAdapter

from src.agents.schemas import AgentSpec

from .models import LLMRuntime, ProviderConnection
from .policies import validate_runtime_endpoint
from .schemas import FallbackTarget, FrozenFallback, RuntimeSpec

_fallback_targets = TypeAdapter(tuple[FallbackTarget, ...])


def _validate_endpoint(spec: RuntimeSpec) -> str:
    if spec.provider_id is not None:
        from .providers import validate_provider_endpoint

        return validate_provider_endpoint(spec.provider_id, spec.base_url)
    return validate_runtime_endpoint(spec.base_url, spec.profile)


def _assert_live_credential(runtime_id: Any) -> None:
    deadline = (
        ProviderConnection.objects.filter(runtime_id=runtime_id)
        .values_list("credential_expires_at", flat=True)
        .first()
    )
    if deadline is not None and deadline <= timezone.now():
        raise ValueError("Provider account authorization has expired; reconnect the account")


def validate_fallback_targets(runtime: LLMRuntime, targets: Any, owner_id: Any) -> list[dict]:
    """Validate an explicit route without silently introducing new destinations."""
    values = _fallback_targets.validate_python(targets)
    if len(values) > 2:
        raise ValueError("At most two fallback destinations are permitted")
    identities = [(str(target.runtime_id), target.model_name) for target in values]
    if len(set(identities)) != len(identities) or any(
        runtime_id == str(runtime.pk) for runtime_id, _ in identities
    ):
        raise ValueError("Fallback destinations must be distinct and cannot reference self")
    if str(getattr(runtime, "owner_id")) != str(owner_id):
        raise ValueError("Fallback route must belong to its owner")
    primary = runtime.to_spec()
    candidates = {
        str(candidate.pk): candidate
        for candidate in LLMRuntime.objects.filter(pk__in=[target.runtime_id for target in values])
    }
    for target in values:
        candidate = candidates.get(str(target.runtime_id))
        if candidate is None:
            raise ValueError("Fallback runtime is unavailable")
        spec = candidate.to_spec()
        _validate_destination(primary, spec, target.model_name, owner_id)
    return [target.model_dump(mode="json") for target in values]


def _validate_destination(
    primary: RuntimeSpec, candidate: RuntimeSpec, model_name: str, owner_id: Any
) -> None:
    if str(candidate.owner_id) != str(owner_id) or not candidate.enabled:
        raise ValueError("Fallback runtime is unavailable")
    if model_name not in candidate.allowed_models:
        raise ValueError("Fallback model is not permitted")
    _assert_live_credential(candidate.id)
    for capability in ("tools", "structured_outputs", "streaming", "strict_tools"):
        if getattr(primary.capabilities, capability) and not getattr(
            candidate.capabilities, capability
        ):
            raise ValueError("Fallback runtime capabilities are incompatible")
    try:
        _validate_endpoint(candidate)
    except (DjangoValidationError, ValueError):
        raise ValueError("Fallback endpoint is not permitted") from None


def validate_runtime_for_agent(runtime: LLMRuntime, owner_id: Any, agent: AgentSpec) -> RuntimeSpec:
    spec = runtime.to_spec()
    if str(spec.owner_id) != str(owner_id):
        raise ValueError("Runtime must belong to the agent owner")
    if not spec.enabled:
        raise ValueError("Runtime is disabled")
    _assert_live_credential(spec.id)
    if agent.model_name not in spec.allowed_models:
        raise ValueError("Model is not allowed by this runtime")
    if agent.tool_ids and not spec.capabilities.tools:
        raise ValueError("Runtime does not support the agent's tools")
    try:
        _validate_endpoint(spec)
    except (DjangoValidationError, ValueError) as exc:
        raise ValueError("Runtime endpoint is not permitted") from exc
    return spec


def snapshot_run_runtimes(agent_snapshots: dict[str, Any], owner_id: Any) -> dict[str, Any]:
    agents = [AgentSpec.model_validate(snapshot["spec"]) for snapshot in agent_snapshots.values()]
    runtime_ids = {agent.runtime_id for agent in agents if agent.runtime_id is not None}
    # Discover IDs without locks, then lock the entire bounded union in one
    # order. Two reverse routes must not acquire primary/backup in opposite order.
    discovered = list(LLMRuntime.objects.filter(pk__in=runtime_ids).order_by("pk"))
    target_ids = {
        target.runtime_id for runtime in discovered for target in runtime.to_spec().fallback_targets
    }
    all_ids = runtime_ids | target_ids
    locked = {
        runtime.pk: runtime
        for runtime in LLMRuntime.objects.select_for_update().filter(pk__in=all_ids).order_by("pk")
    }
    runtimes = {
        runtime_id: locked[runtime_id] for runtime_id in runtime_ids if runtime_id in locked
    }
    if len(runtimes) != len(runtime_ids):
        raise ValueError("Agent runtime is unavailable")
    current_targets = {
        target.runtime_id
        for runtime in runtimes.values()
        for target in runtime.to_spec().fallback_targets
    }
    if not current_targets.issubset(all_ids):
        raise ValueError("Fallback route changed while the run was being created")
    target_ids = current_targets
    targets = {runtime_id: locked[runtime_id] for runtime_id in target_ids if runtime_id in locked}
    if len(targets) != len(target_ids):
        raise ValueError("Fallback runtime is unavailable")
    frozen: dict[str, Any] = {}
    for agent in agents:
        if agent.runtime_id is not None:
            spec = validate_runtime_for_agent(runtimes[agent.runtime_id], owner_id, agent)
            fallbacks = []
            for target in spec.fallback_targets:
                candidate = targets[target.runtime_id].to_spec()
                _validate_destination(spec, candidate, target.model_name, owner_id)
                candidate = candidate.model_copy(
                    update={"fallback_targets": (), "fallback_specs": ()}
                )
                fallbacks.append(FrozenFallback(model_name=target.model_name, runtime=candidate))
                frozen.setdefault(candidate.id, candidate.model_dump(mode="json"))
            spec = spec.model_copy(update={"fallback_specs": tuple(fallbacks)})
            frozen[str(agent.runtime_id)] = spec.model_dump(mode="json")
    return frozen


def get_run_runtime_sync(run: Any, agent: AgentSpec) -> RuntimeSpec | None:
    if agent.runtime_id is None:
        return None
    snapshots = getattr(run, "runtime_snapshots", {})
    data = snapshots.get(str(agent.runtime_id))
    if not data:
        raise ValueError("Run has no immutable snapshot for its runtime")
    frozen = RuntimeSpec.model_validate(data)
    if str(frozen.id) != str(agent.runtime_id):
        raise ValueError("Runtime snapshot identity does not match its agent")
    if str(frozen.owner_id) != str(run.workflow.owner_id):
        raise ValueError("Runtime snapshot does not belong to the workflow owner")
    try:
        current = LLMRuntime.objects.get(pk=agent.runtime_id)
    except LLMRuntime.DoesNotExist as exc:
        raise ValueError("Agent runtime is unavailable") from exc
    # Configuration is frozen, while disabling/reassigning/removing a model is
    # effective immediately for subsequent calls, including resumed runs.
    validate_runtime_for_agent(current, run.workflow.owner_id, agent)
    if not frozen.enabled or agent.model_name not in frozen.allowed_models:
        raise ValueError("Runtime snapshot is unavailable for this model")
    try:
        _validate_endpoint(frozen)
    except (DjangoValidationError, ValueError) as exc:
        raise ValueError("Runtime snapshot endpoint is not permitted") from exc
    return frozen


@sync_to_async(thread_sensitive=True)
def get_run_runtime(run: Any, agent: AgentSpec) -> RuntimeSpec | None:
    return get_run_runtime_sync(run, agent)


def authorize_invocation_runtime(run: Any, node_id: str, runtime_id: Any, model_name: str) -> None:
    """Bind every metered physical destination to the frozen node and live consent.

    Metadata-only historical ledgers have no executable graph and retain their
    existing accounting contract. Public graph execution always checks a node.
    """
    snapshot = run.workflow_snapshot
    nodes = snapshot.get("nodes") if isinstance(snapshot, dict) else None
    if nodes is None:
        return
    matches = [node for node in nodes if isinstance(node, dict) and node.get("id") == node_id]
    if len(matches) != 1 or matches[0].get("kind") != "llm_call":
        raise ValueError("LLM destination does not match an executable frozen node")
    schema = matches[0].get("output_schema")
    if isinstance(schema, dict) and schema.get("id") == "ticket_classification":
        from django.conf import settings

        from src.triage.qualification import PilotQualificationError, persisted_pilot_commands

        if not getattr(settings, "TRIAGE_COMMERCIAL_PILOT_ENABLED", False) and (
            persisted_pilot_commands().filter(run_id=run.pk).exists()
        ):
            raise PilotQualificationError()
    frozen_agent = run.agent_snapshots.get(str(matches[0].get("agent_id")), {})
    agent = AgentSpec.model_validate(frozen_agent.get("spec"))
    primary = get_run_runtime_sync(run, agent)
    if primary is None:
        if runtime_id is not None or model_name != agent.model_name:
            raise ValueError("LLM destination does not match the frozen agent")
        return
    if str(runtime_id) == str(primary.id) and model_name == agent.model_name:
        return
    selected = next(
        (
            target
            for target in primary.fallback_specs
            if str(target.runtime.id) == str(runtime_id) and target.model_name == model_name
        ),
        None,
    )
    if selected is None:
        raise ValueError("LLM destination is not in the frozen fallback route")
    current_primary = LLMRuntime.objects.get(pk=primary.id)
    live_route = current_primary.to_spec().fallback_targets
    if not any(
        str(target.runtime_id) == str(runtime_id) and target.model_name == model_name
        for target in live_route
    ):
        raise ValueError("Fallback consent has been revoked")
    try:
        current = LLMRuntime.objects.get(pk=runtime_id)
    except LLMRuntime.DoesNotExist:
        raise ValueError("Fallback runtime is unavailable") from None
    _validate_destination(primary, current.to_spec(), model_name, run.workflow.owner_id)
    _validate_destination(primary, selected.runtime, model_name, run.workflow.owner_id)
