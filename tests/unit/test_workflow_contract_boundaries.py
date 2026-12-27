"""Contract boundaries for graphs, typed responses, tool calls, approval and pricing."""

import json
from decimal import ROUND_CEILING, Decimal
from itertools import combinations, islice
from random import Random
from types import SimpleNamespace as Bag
from unittest.mock import Mock
from uuid import UUID

import pytest
from pydantic import BaseModel, Field, ValidationError

from src.agents.schemas import ToolCall
from src.agents.tool_registry import ToolArgumentsValidationError, ToolRegistry
from src.billing.entitlements import overage_minor, period_denial, reserve_period
from src.runs.executor import evaluate_condition
from src.triage.schemas import (
    ConfirmedCategoryV1,
    SinkSubmissionV2,
    TicketClassificationV2,
    TriageDecisionV2,
)
from src.workflows.output_schemas import OutputSchemaRef, OutputSchemaRegistry, ReviewDecisionV1
from src.workflows.schemas import (
    ConditionPredicate,
    ExecutionLimits,
    WorkflowNodeSpec,
    WorkflowSpec,
)


@pytest.mark.parametrize(
    "op,right,expected",
    [
        ("eq", 1, True),
        ("ne", 2, True),
        ("gt", 1, False),
        ("gte", 1, True),
        ("lt", 1, False),
        ("lte", 1, True),
        ("exists", None, True),
        ("truthy", None, True),
        ("falsy", None, False),
        ("in", [1, 2], True),
        ("not_in", [2, 3], True),
    ],
)
def test_truth_table(op, right, expected):
    context = {"input": {"items": [1]}}
    for i, answer in ((0, expected), (1, False)):
        pred = ConditionPredicate(path=f"input.items.{i}", op=op, value=right)
        assert evaluate_condition(pred, context) is answer


def test_membership_array():
    ConditionPredicate(path="input.x", op="in", value=[])
    with pytest.raises(ValidationError):
        ConditionPredicate(path="input.x", op="not_in", value="a")


def test_exact_limits():
    ExecutionLimits(max_steps=10000, max_tool_calls=0, max_tool_repairs=5, max_tokens=1000000)


def test_max_graph():
    ids = ["n" * 128, *[str(v) for v in range(999)]]
    nodes = [dict(id=u, kind="hitl_approval") for u in ids]

    edges = [dict(source=a, target=b) for a, b in islice(combinations(ids, 2), 10000)]
    graph = dict(name="ю" * 256, nodes=nodes, edges=edges, output_node_id=ids[0])
    spec = WorkflowSpec(**graph)
    assert WorkflowSpec(**{**graph, "output_node_id": None}).output_node_id is None
    assert (len(spec.nodes), len(spec.edges)) == (1000, 10000)
    for bad in ([edges[0], edges[0]], [dict(source="1", target="1")]):
        with pytest.raises(ValidationError):
            WorkflowSpec(**{**graph, "edges": bad})


def test_identity_boundaries():
    OutputSchemaRef(id="v" * 64, version=1_000_000)
    for n in (0.0, 1.0):
        ReviewDecisionV1(approved=True, score=n)

    class Registry(OutputSchemaRegistry):
        _definitions = {}

    for ident in ("b", "a"):
        Registry.register(ident, 1, description="я" * 2000)(ReviewDecisionV1)
    assert [s["id"] for s in Registry.list()] == ["a", "b"]


def test_exact_snapshot_byte_limit():
    # Construct a real single-field contract whose snapshots are exactly 1 MB in aggregate.
    class Local(OutputSchemaRegistry):
        _definitions = {}

    class Sized(BaseModel):
        text: str = Field(description="")

    def setup(n):
        Local._definitions = {}
        Sized.model_fields["text"].description = "s" * n
        Sized.model_rebuild(force=True)
        Local.register("sized", 1)(Sized)

    def node(i):
        return WorkflowNodeSpec(
            id=f"n{i:03d}",
            kind="llm_call",
            agent_id=UUID("00000000-0000-4000-8000-000000000000"),
            output_schema=OutputSchemaRef(id="sized", version=1),
        )

    nodes = [node(i) for i in range(20)]
    setup(0)
    size = len(json.dumps(Local.snapshot_for_nodes(nodes)).encode())
    assert (1_000_000 - size) % len(nodes) == 0
    setup((1_000_000 - size) // len(nodes))
    snapshots = Local.snapshot_for_nodes(nodes)
    assert len(json.dumps(snapshots).encode()) == 1_000_000
    assert Local.resolve_snapshot(nodes[0], snapshots) is Sized
    with pytest.raises(ValueError):
        Local.snapshot_for_nodes(nodes + [node(20)])


def test_operator_boundaries():
    example = dict(outcome="classify", category="Acceso")
    recommendation = TicketClassificationV2(**example, reason="я" * 1000)
    with pytest.raises(ValidationError):
        TicketClassificationV2(**example, reason="   ")
    for action in ("handoff", "reject"):
        with pytest.raises(ValidationError):
            TriageDecisionV2(action=action, approved=False, category=None, note="  ")
    for approved, category in ((True, None), (False, "Acceso")):
        with pytest.raises(ValidationError):
            TriageDecisionV2(action="confirm", approved=approved, category=category)
    with pytest.raises(ValidationError):
        ConfirmedCategoryV1(approved=False, category="Acceso")
    accepted = TriageDecisionV2(action="confirm", approved=True, category="Acceso", note="n" * 1000)
    run = UUID(int=1)
    rec = dict(
        run_id=run,
        workflow_id=UUID(int=2),
        node_id="save",
        idempotency_key=f"{run}:save:tool",
        ticket_id="B" * 64,
        classification=recommendation,
    )
    SinkSubmissionV2(**rec, confirmation=accepted)
    with pytest.raises(ValidationError):
        SinkSubmissionV2(
            **rec,
            confirmation=TriageDecisionV2(
                action="handoff", approved=False, category=None, note="reason"
            ),
        )


async def test_wire_limits():
    class Local(ToolRegistry):
        _definitions = {}
        _executors = {}
        _argument_models = {}
        _context_parameters = {}

    @Local.register(description="Count a synthetic unit")
    async def synthetic(text: str, count: int = 0) -> int:
        return count

    allowed = [Local.get_specs()[0].id]
    arguments = {"text": "a" * (256000 - len(json.dumps({"text": ""})))}
    Local.validate_arguments("synthetic", arguments, allowed_tool_ids=allowed)
    with pytest.raises(ToolArgumentsValidationError):
        Local.validate_arguments("synthetic", {"text": "", "count": "1"}, allowed_tool_ids=allowed)
    calls = [
        ToolCall(name="synthetic", id=str(i).zfill(128), arguments={"text": ""})
        for i in range(1000)
    ]
    Local.validate_calls(calls, allowed_tool_ids=allowed)
    assert (
        await Local.execute(
            "synthetic", {"text": ""}, allowed_tool_ids=allowed, timeout=300, max_result_bytes=1
        )
        == 0
    )


def test_integer_pricing_reference():
    rng = Random(45)
    plan = Bag(
        included_tokens=1,
        included_requests=1,
        overage_per_million_tokens_minor=1,
        overage_per_request_minor=1,
    )
    p = Bag(
        plan=plan, used_tokens=0, used_calls=0, reserved_calls=0, reserved_tokens=0, save=Mock()
    )

    def compare(n, r):
        ref = (
            Decimal(max(0, n - plan.included_tokens))
            * plan.overage_per_million_tokens_minor
            / 1_000_000
        ).to_integral_value(rounding=ROUND_CEILING)
        ref += max(0, r - plan.included_requests) * plan.overage_per_request_minor
        assert overage_minor(p, tokens=n, calls=r) == ref

    for n in (0, 1, 2, 1_000_001, 1_000_002):
        compare(n, 0)
    reserve_period(p, 1_000_001)
    assert (p.reserved_tokens, p.reserved_calls) == (1_000_001, 1)
    p.overage_limit_minor = 3
    assert period_denial(p, 1) is None
    p.overage_limit_minor = 2
    assert period_denial(p, 1) == "billing_overage_limit"
    for _ in range(5000):
        plan.included_tokens = rng.randrange(0, 5_000_000)
        plan.included_requests = rng.randrange(0, 100)
        plan.overage_per_million_tokens_minor = rng.randrange(10000)
        plan.overage_per_request_minor = rng.randrange(10000)
        compare(rng.randrange(10_000_000), rng.randrange(500))
