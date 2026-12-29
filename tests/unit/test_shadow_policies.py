"""Pure shadow policy contracts. No network or Django database."""

from uuid import uuid4

import pytest
from pydantic import ValidationError

from src.runs.shadow import Observations, ShadowPolicy
from src.workflows.schemas import ExecutionLimits


@pytest.mark.parametrize(
    "policy",
    [
        {"limits": {"max_steps": 0}},
        {"limits": {"max_tokens": "23"}},
        {"limits": {"max_tokens": 1_000_001}},
        {"limits": {"max_tool_calls": True}},
        {"limits": {"tool_timeout_seconds": 3}},
        {"rules": [{"when": [], "decision": "deny"}]},
        {"rules": [{"when": [{"path": "payload.text", "op": "exists"}], "decision": "deny"}]},
        {"rules": [{"when": [{"path": "kind", "value": "other"}], "decision": "deny"}]},
        {
            "rules": [
                {"when": [{"path": "status", "op": "gt", "value": "failed"}], "decision": "review"}
            ]
        },
        {"rules": [{"when": [{"path": "steps", "value": False}], "decision": "review"}]},
        {
            "rules": [
                {"when": [{"path": "steps", "op": "in", "value": [1, "2"]}], "decision": "review"}
            ]
        },
        {"default": "approve"},
        {"apply": True},
    ],
)
def test_shadow_config_rejects_unsupported_fields_and_invalid_types(policy):
    with pytest.raises(ValidationError):
        ShadowPolicy.model_validate(policy, strict=True)


def test_ordered_rules_only_see_observations_and_cannot_override_limits():
    policy = ShadowPolicy.model_validate(
        {
            "limits": {"max_steps": 2},
            "rules": [
                {
                    "when": [
                        {"path": "kind", "op": "in", "value": ["llm_call", "tool_exec"]},
                        {"path": "steps", "op": "gte", "value": 2},
                    ],
                    "decision": "review",
                },
                {"when": [{"path": "type", "value": "node_enter"}], "decision": "allow"},
            ],
            "default": "deny",
        }
    )
    observed = Observations()
    decisions = []
    for n in range(1, 4):
        facts, checks = observed.advance(
            {"sequence": n, "event_type": "node_enter", "kind": "llm_call", "request": "secret"}
        )
        assert "request" not in facts
        decisions.append(policy.decide(facts, checks, ExecutionLimits()))
    assert decisions == [("allow", "rule_2"), ("review", "rule_1"), ("deny", "max_steps")]


@pytest.mark.parametrize("kind", ["tool", "output"])
@pytest.mark.parametrize("granted,count", [(True, 2), (False, 1)])
def test_repair_counter_records_grants_not_rejected_requests(kind, granted, count):
    facts, checks = Observations().advance(
        {
            "event_type": kind + "_validation_failed",
            "sequence": 1,
            "will_retry": granted,
            "repair_count": count,
        }
    )
    key = f"max_{kind}_repairs"
    assert checks == {key: 2}
    assert ShadowPolicy().decide(facts, checks, ExecutionLimits()) == ("allow", "default")
    stricter = ShadowPolicy.model_validate({"limits": {key: 1}})
    assert stricter.decide(facts, checks, ExecutionLimits()) == ("deny", key)


def test_interleaved_calls_replace_each_estimate_once_and_do_not_charge_denials():
    first, second = str(uuid4()), str(uuid4())
    observed = Observations()
    events = [
        ("reserved", first, {"reserved_tokens": 50}, 50),
        ("dispatched", first, {}, 50),
        ("reserved", second, {"reserved_tokens": 70}, 120),
        ("dispatched", second, {}, 120),
        ("recovery_unknown", first, {}, 120),
        ("finalized", second, {"total_tokens": 12}, 62),
        ("finalized", first, {"total_tokens": None}, 62),
        ("reconciled", first, {"total_tokens": 17}, 29),
        ("finalized", first, {"total_tokens": 17}, 29),
        ("quota_denied", str(uuid4()), {"reserved_tokens": 30}, 29),
    ]
    for sequence, (event, key, extra, expected) in enumerate(events, 1):
        facts, checks = observed.advance(
            {"sequence": sequence, "event_type": "llm." + event, "invocation_id": key, **extra}
        )
        assert observed.budget_tokens == facts["budget_tokens"] == expected
        if event == "quota_denied":
            assert checks == {"max_tokens": 59}
    assert observed.dispatched_calls == 2


@pytest.mark.parametrize("outcome", ["finalized", "reconciled"])
def test_unsent_release(outcome):
    key = str(uuid4())
    observed = Observations()
    observed.advance(
        {"event_type": "llm.reserved", "sequence": 1, "invocation_id": key, "reserved_tokens": 32}
    )
    observed.advance({"event_type": "llm." + outcome, "sequence": 2, "invocation_id": key})
    assert observed.budget_tokens == 0


@pytest.mark.parametrize(
    "event",
    [
        {"event_type": "node_enter", "kind": "condition", "sequence": 2},
        {"event_type": "node_enter", "sequence": 1},
        {"event_type": "llm.dispatched", "sequence": 1, "invocation_id": str(uuid4())},
        {
            "event_type": "llm.reserved",
            "sequence": 1,
            "invocation_id": str(uuid4()),
            "reserved_tokens": -2,
        },
        {
            "event_type": "output_validation_failed",
            "sequence": 1,
            "will_retry": "yes",
            "repair_count": 0,
        },
    ],
)
def test_missing_or_invalid_evidence_does_not_become_zero(event):
    with pytest.raises(ValueError):
        Observations().advance(event)


def test_custom_events_cannot_supply_operands_reserved_for_known_metadata():
    facts, checks = Observations().advance(
        {
            "sequence": 1,
            "event_type": "private event",
            "status": "failed",
            "duration_ms": 123,
            "attempt": 3,
            "kind": "llm_call",
        }
    )
    assert facts == {
        "type": "other",
        "steps": 0,
        "tool_calls": 0,
        "budget_tokens": 0,
        "dispatched_calls": 0,
    }
    assert not checks
