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


_PROVIDER_PATHS = [
    "/api/v1/provider-connections/",
    "/api/v1/provider-connections/a/",
    "/api/v1/provider-connections/a/test/",
    "/api/v1/provider-connections/a/rotate-key/",
    "/console/api/provider-connections/",
    "/console/api/provider-connections/a/",
    "/console/api/provider-connections/a/test/",
    "/console/api/provider-connections/a/sync-models/",
    "/console/api/provider-connections/a/revoke/",
    "/console/api/provider-connections/oauth/openrouter/start/",
    "/console/api/provider-connections/oauth/huggingface/start/",
]


@pytest.mark.asyncio
@pytest.mark.parametrize("path", _PROVIDER_PATHS)
@pytest.mark.parametrize("method", ["POST", "PATCH"])
async def test_secret_bearing_provider_bodies_are_bounded_before_dispatch(settings, path, method):
    settings.EXECUTION_MAX_BODY_BYTES = 4
    sent, reached = await request(
        [
            {"type": "http.request", "body": b"abc", "more_body": True},
            {"type": "http.request", "body": b"de", "more_body": False},
        ],
        path=path,
        method=method,
    )
    assert not reached and sent[0]["status"] == 413


@pytest.mark.asyncio
@pytest.mark.parametrize("path", _PROVIDER_PATHS)
async def test_provider_declared_oversize_is_rejected_without_reading_key(settings, path):
    settings.EXECUTION_MAX_BODY_BYTES = 4
    sent, reached = await request([], headers=[(b"content-length", b"5")], path=path)
    assert not reached and sent[0]["status"] == 413


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [
    "/api/v1/provider-connections/",
    "/console/api/provider-connections/a/rotate-key/",
    "/console/api/provider-connections/oauth/huggingface/start/",
])
async def test_slow_provider_key_upload_expires_before_django_buffers_it(settings, path):
    settings.EXECUTION_BODY_TIMEOUT_SECONDS = 0.01

    async def stalled():
        await asyncio.sleep(1)
        return {"type": "http.request", "body": b"{}"}

    sent, reached = await request([stalled], path=path)
    assert not reached and sent[0]["status"] == 408


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["openrouter", "huggingface"])
async def test_oauth_get_callback_is_not_rewritten_as_a_command_body(settings, provider):
    settings.EXECUTION_MAX_BODY_BYTES = 1
    sent, reached = await request(
        [{"type": "http.request", "body": b"{}"}],
        path=f"/console/api/provider-connections/oauth/{provider}/callback/",
        method="GET",
    )
    assert not sent and reached == [{"type": "http.request", "body": b"{}"}]


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [
    "/console/api/accounts/register/",
    "/console/api/accounts/verify/",
    "/console/api/accounts/reset/request/",
    "/console/api/accounts/reset/confirm/",
    "/console/api/accounts/invitations/accept/",
    "/console/api/workspaces/",
    "/console/api/workspaces/a/members/1/",
    "/console/api/trial/start/",
    "/console/api/trial/runs/a/resume/",
])
async def test_local_account_and_tenant_commands_are_bounded_before_dispatch(settings, path):
    settings.EXECUTION_MAX_BODY_BYTES = 4
    sent, reached = await request(
        [
            {"type": "http.request", "body": b"abc", "more_body": True},
            {"type": "http.request", "body": b"de", "more_body": False},
        ], path=path,
    )
    assert not reached and sent[0]["status"] == 413
