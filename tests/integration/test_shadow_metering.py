"""Read a real worker timeline with one transient failure, using a synthetic provider."""

import json
from io import StringIO

import pytest
from asgiref.sync import sync_to_async
from django.core.management import call_command

from tests.integration import test_outbox_transport_retry as fixtures

http = fixtures.http
owner = fixtures.owner
start = fixtures.start


@pytest.mark.django_db(transaction=True)
async def test_shadow_replay_follows_the_real_ledger_without_another_dispatch(
    start, http, tmp_path
):
    run = await start()
    provider = http.post(fixtures.MODEL).mock(
        side_effect=[fixtures.failure(503), fixtures.completion("private synthetic content")]
    )
    await fixtures.work(run)
    assert run.status == "completed"
    first, second = await fixtures.calls(run)
    assert first.reservation_active and not second.reservation_active
    original = run.checkpoint
    policy = tmp_path / "rules.json"
    policy.write_text(
        json.dumps(
            {
                "limits": {"max_tokens": first.reserved_tokens + second.reserved_tokens - 1},
                "rules": [
                    {
                        "when": [
                            {"path": "type", "value": "llm.dispatched"},
                            {"path": "attempt", "op": "gt", "value": 1},
                        ],
                        "decision": "review",
                    }
                ],
            }
        )
    )
    output = StringIO()
    await sync_to_async(call_command)(
        "shadow_policies", "--candidate", str(policy), "--run-id", str(run.pk), stdout=output
    )
    raw = output.getvalue()
    report = json.loads(raw)["runs"][0]
    assert "private" not in raw and "synthetic" not in raw and "model" not in raw
    assert (
        report["counters"]["budget_tokens"]
        == first.reserved_tokens + 10
        == original["usage"]["budget_tokens"]
    )
    assert report["counters"]["dispatched_calls"] == 2
    assert [(item["type"], item["candidate"]["reason"]) for item in report["differences"]] == [
        ("llm.reserved", "max_tokens"),
        ("llm.dispatched", "rule_1"),
    ]
    await run.arefresh_from_db()
    assert run.checkpoint == original
    assert len(await fixtures.calls(run)) == provider.call_count == 2
