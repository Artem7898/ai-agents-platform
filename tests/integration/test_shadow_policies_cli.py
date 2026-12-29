"""Compare two policies against persisted events, without re-entering the workflow."""

import json
from io import StringIO
from uuid import uuid4

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from src.core.models import ContentErasure
from src.runs.models import OutboxMessage, RunEvent, WorkflowRun
from src.workflows.models import Workflow

pytestmark = pytest.mark.django_db


@pytest.fixture
def run():
    workflow = Workflow.objects.create(
        name="sample", nodes=[{"kind": "hitl_approval", "id": "review"}], limits={"max_steps": 1}
    )
    record = WorkflowRun.objects.create(
        workflow=workflow,
        status="waiting_human",
        workflow_snapshot={"limits": {"max_steps": 2}},
        input_data={"text": "private input"},
        checkpoint={"private": "checkpoint"},
    )
    OutboxMessage.objects.create(run=record, topic="resume_workflow", payload={"private": "choice"})
    events = [
        ("node_enter", {"kind": "condition"}),
        ("node_enter", {"kind": "tool_exec"}),
        ("tool_call", {}),
        ("node_enter", {"kind": "hitl_approval"}),
        ("hitl_waiting", {}),
        ("private custom event", {}),
    ]
    for sequence, (event, payload) in reversed(list(enumerate(events, 1))):
        RunEvent.objects.create(
            run=record,
            sequence=sequence,
            event_type=event,
            payload={**payload, "text": "private data", "node_id": "private id"},
            context_snapshot={"input": "private context"},
        )
    return record


@pytest.fixture
def policy(tmp_path):
    path = tmp_path / "candidate.json"
    path.write_text(
        json.dumps(
            {
                "limits": {"max_steps": 1, "max_tool_calls": 1},
                "rules": [
                    {"when": [{"path": "type", "value": "hitl_waiting"}], "decision": "review"}
                ],
            }
        )
    )
    return str(path)


def commands(policy, *args):
    out = StringIO()
    call_command("shadow_policies", "--candidate", policy, *args, stdout=out)
    assert "private" not in out.getvalue()
    return [json.loads(line) for line in out.getvalue().splitlines()]


def test_uses_frozen_limits_without_reading_inputs_or_writing_state(run, policy):
    with CaptureQueriesContext(connection) as sql:
        (result,) = commands(policy, "--run-id", str(run.pk))
    assert all(query["sql"].startswith("SELECT") for query in sql)
    assert all(
        all(name not in query["sql"] for name in ["context_snapshot", "input_data", "checkpoint"])
        for query in sql
    )
    assert result["mode"] == "shadow"
    (record,) = result["runs"]
    assert record["baseline"] == {"allow": 5, "deny": 1, "review": 0}
    assert record["candidate"] == {"allow": 2, "deny": 3, "review": 1}
    assert record["processed"] == 6
    assert record["changed"] == 3
    assert not record["has_more"]
    assert [r["sequence"] for r in record["differences"]] == [2, 3, 5]
    assert [r["candidate"]["reason"] for r in record["differences"]] == [
        "max_steps",
        "max_tool_calls",
        "rule_1",
    ]
    assert record["counters"]["steps"] == 3
    assert record["counters"]["tool_calls"] == 2
    run.refresh_from_db()
    assert run.status == "waiting_human"
    assert run.checkpoint == {"private": "checkpoint"}
    assert run.commands.get().status == "pending"
    assert run.event_records.count() == 6


def test_cursor_rebuilds_counters_without_recounting_earlier_decisions(run, policy):
    first = commands(policy, "--run-id", str(run.pk), "--limit", "2", "--examples", "0")[0]["runs"][
        0
    ]
    assert first["has_more"] and first["changed"] == 1 and first["differences"] == []
    second = commands(policy, "--run-id", first["cursor"], "--examples", "1")[0]["runs"][0]
    assert second["after"] == 2 and second["processed"] == 4
    assert second["changed"] == 2 and len(second["differences"]) == 1
    assert second["differences"][0]["candidate"]["reason"] == "max_tool_calls"
    assert not second["has_more"]
    done = commands(policy, "--run-id", second["cursor"])[0]["runs"][0]
    assert done["processed"] == done["changed"] == 0


def test_each_stream_uses_its_own_counts_and_comparison_is_deterministic(run, policy):
    other = WorkflowRun.objects.create(workflow=run.workflow)
    RunEvent.objects.create(
        run=other, sequence=1, event_type="node_enter", payload={"kind": "condition"}
    )
    args = ("--run-id", str(run.pk), "--run-id", str(other.pk), "--baseline", policy)
    result = commands(policy, *args)
    assert commands(policy, *args) == result
    records = result[0]["runs"]
    assert [r["changed"] for r in records] == [0, 0]
    assert [r["counters"]["steps"] for r in records] == [3, 1]


def test_follow_reads_new_rows_once_after_initial_pages(run, policy, monkeypatch):
    polls = []

    def poll(seconds):
        polls.append(seconds)
        if len(polls) == 1:
            RunEvent.objects.create(run=run, sequence=7, event_type="hitl_resumed")
        elif len(polls) == 3:
            raise KeyboardInterrupt

    monkeypatch.setattr("src.runs.management.commands.shadow_policies.time.sleep", poll)
    results = commands(
        policy, "--run-id", str(run.pk), "--follow", "--limit", "4", "--poll-seconds", "3"
    )
    assert polls == [3, 3, 3]
    assert [(line["runs"][0]["after"], line["runs"][0]["processed"]) for line in results] == [
        (0, 4),
        (4, 2),
        (6, 1),
    ]


@pytest.mark.parametrize(
    "raw",
    [
        b"private not json",
        b'{"rules":[],"rules":[]}',
        b'{"limits":{"max_steps":true}}',
        b'{"rules":[{"when":[{"path":"private"}],"decision":"allow"}]}',
        b" " * 65536 + b"{}",
        b"\xff",
    ],
)
def test_invalid_policies_are_rejected_before_querying_and_do_not_echo_values(tmp_path, raw):
    file = tmp_path / "private.json"
    file.write_bytes(raw)
    with CaptureQueriesContext(connection) as sql, pytest.raises(CommandError) as error:
        commands(str(file), "--run-id", str(uuid4()))
    assert "private" not in str(error.value)
    assert not sql.captured_queries


def test_incomplete_missing_and_erased_runs_stop_comparison(run, policy):
    for handle in [f"{run.pk}:7", f"{run.pk}:-1", str(uuid4())]:
        with pytest.raises(CommandError):
            commands(policy, "--run-id", handle)
    with pytest.raises(CommandError):
        commands(policy, "--run-id", str(run.pk), "--run-id", str(run.pk))
    ContentErasure.objects.create(run=run, cutoff=timezone.now())
    with pytest.raises(CommandError):
        commands(policy, "--run-id", str(run.pk))


def test_decision_and_reason_changes_are_distinct_and_examples_do_not_echo_unknown_types(
    run, tmp_path
):
    left, right = tmp_path / "left.json", tmp_path / "right.json"
    left.write_text('{"default":"review"}')
    right.write_text(
        json.dumps(
            {
                "rules": [
                    {"when": [{"path": "type", "value": "other"}], "decision": "deny"},
                    {"when": [{"path": "type", "value": "hitl_waiting"}], "decision": "review"},
                ],
                "default": "review",
            }
        )
    )
    record = commands(str(right), "--run-id", str(run.pk), "--baseline", str(left))[0]["runs"][0]
    assert record["changed"] == record["reason_only"] == 1
    assert [entry["type"] for entry in record["differences"]] == ["hitl_waiting", "other"]


@pytest.mark.parametrize(
    "option,value",
    [
        ("--examples", "-1"),
        ("--examples", "21"),
        ("--limit", "0"),
        ("--limit", "1001"),
        ("--poll-seconds", "0"),
        ("--poll-seconds", "61"),
    ],
)
def test_page_and_polling_controls_are_bounded(run, policy, option, value):
    with pytest.raises(CommandError):
        commands(policy, "--run-id", str(run.pk), option, value)


@pytest.mark.parametrize("kind", ["tool", "output"])
def test_legacy_snapshots_keep_zero_repairs_unless_explicitly_overridden(run, tmp_path, kind):
    RunEvent.objects.create(
        run=run,
        sequence=7,
        event_type=f"{kind}_validation_failed",
        payload={"will_retry": False, "repair_count": 0},
    )
    path = tmp_path / "policy.json"
    key = f"max_{kind}_repairs"
    path.write_text(json.dumps({"limits": {key: 1}}))
    report = commands(str(path), "--run-id", f"{run.pk}:6")[0]["runs"][0]
    assert report["processed"] == report["changed"] == 1
    assert report["differences"][0]["baseline"] == {"decision": "deny", "reason": key}
    assert report["candidate"]["allow"] == 1


@pytest.mark.parametrize("offset", [0, 2, 6])
def test_missing_sequence_in_prefix_or_page_stops_replay(run, policy, offset):
    RunEvent.objects.filter(run=run, sequence=3).delete()
    with pytest.raises(CommandError):
        commands(policy, "--run-id", f"{run.pk}:{offset}")
