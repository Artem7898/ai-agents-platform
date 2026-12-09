"""Streaming bounds are enforced before a command handler can have effects."""

import asyncio

import pytest

from src.api.body_limit import CommandBodyLimit


async def request(messages, *, headers=None, path="/api/v2/runs/execute", method="POST"):
    sent, reached = [], []
    queue = iter(messages)

    async def receive():
        item = next(queue)
        if callable(item):
            return await item()
        return item

    async def send(value):
        sent.append(value)

    async def app(scope, receive, send):
        reached.append(await receive())

    await CommandBodyLimit(app)(
        {"type": "http", "method": method, "path": path, "headers": headers or []}, receive, send,
    )
    return sent, reached


@pytest.mark.asyncio
async def test_oversized_chunked_body_is_not_dispatched(settings):
    settings.EXECUTION_MAX_BODY_BYTES = 4
    sent, reached = await request([
        {"type": "http.request", "body": b"abc", "more_body": True},
        {"type": "http.request", "body": b"de", "more_body": False},
    ])
    assert not reached and sent[0]["status"] == 413


@pytest.mark.asyncio
async def test_exact_streaming_limit_replays_one_bounded_message(settings):
    settings.EXECUTION_MAX_BODY_BYTES = 4
    sent, reached = await request([
        {"type": "http.request", "body": b"ab", "more_body": True},
        {"type": "http.request", "body": b"cd", "more_body": False},
    ])
    assert sent == []
    assert reached == [{"type": "http.request", "body": b"abcd", "more_body": False}]


@pytest.mark.asyncio
@pytest.mark.parametrize("headers,status", [
    ([(b"content-length", b"9999999999999999999999999999999999999")], 413),
    ([(b"content-length", b"5")], 413),
    ([(b"content-length", b"1"), (b"content-length", b"1")], 400),
    ([(b"content-length", b"-1")], 400), ([(b"content-length", b"not-an-integer")], 400),
])
async def test_invalid_or_oversized_declared_length_does_not_read_body(settings, headers, status):
    settings.EXECUTION_MAX_BODY_BYTES = 4
    sent, reached = await request([], headers=headers)
    assert sent[0]["status"] == status and not reached


@pytest.mark.asyncio
async def test_slow_incomplete_body_times_out_before_dispatch(settings):
    settings.EXECUTION_BODY_TIMEOUT_SECONDS = 0.01

    async def stalled():
        await asyncio.sleep(1)
        return {"type": "http.request", "body": b"{}"}

    sent, reached = await request([stalled])
    assert sent[0]["status"] == 408 and not reached


@pytest.mark.asyncio
async def test_disconnect_or_mismatched_length_cannot_dispatch(settings):
    sent, reached = await request([{"type": "http.disconnect"}])
    assert not sent and not reached
    sent, reached = await request(
        [{"type": "http.request", "body": b"{}"}], headers=[(b"content-length", b"1")],
    )
    assert sent[0]["status"] == 400 and not reached


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [
    "/api/v2/runs/execute", "/api/v2/runs/a/resume", "/api/v2/runs/a/cancel",
    "/console/api/execute/", "/console/api/runs/a/resume/",
    "/console/api/triage/runs/a/confirm/", "/api/integrations/local-helpdesk/a/events/",
])
async def test_both_api_stacks_and_webhook_share_the_body_limit(settings, path):
    settings.EXECUTION_MAX_BODY_BYTES = 1
    sent, reached = await request([{"type": "http.request", "body": b"{}"}], path=path)
    assert sent[0]["status"] == 413 and not reached
