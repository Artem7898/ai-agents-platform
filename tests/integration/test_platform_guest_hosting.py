"""Guest browser metadata and same-origin media stay confined to the sandbox."""

import pytest
from django.test import AsyncClient

from src.sandbox import views

DEMO = "/sandbox/platform/"
VIDEO = DEMO + "walkthrough.mp4"


@pytest.fixture
def lab(settings):
    settings.ROOT_URLCONF = "src.sandbox.urls"
    settings.BROWSER_SANDBOX = True


@pytest.fixture
def clip(lab, monkeypatch, tmp_path):
    monkeypatch.setattr(views, "_PLATFORM_DEMO", tmp_path / "platform.html")
    (tmp_path / "walkthrough.mp4").write_bytes(b"0123456789")
    (tmp_path / "walkthrough.en.vtt").write_text("WEBVTT\n", encoding="utf-8")


def test_release_descriptions_come_from_host_not_request(lab, client, monkeypatch):
    monkeypatch.setattr("src.core.build_info.version", lambda name: "1.2.3")
    monkeypatch.delenv("SANDBOX_PUBLIC_REVISION", raising=False)
    monkeypatch.setenv("APP_RELEASE_SHA", "a" * 40)
    monkeypatch.setenv("APP_DEPLOYED_AT", "2026-12-15T09:00:00+09:00")
    page = client.get(
        DEMO, {"git_sha": "b" * 40, "published_sha": "a" * 40, "token": "test-secret"}, secure=True
    )
    assert page.status_code == 200
    release = page["Server-Timing"]
    assert f'git_sha;desc="{"a" * 40}"' in release
    assert 'deployed_at;desc="2026-12-15T00:00:00Z"' in release
    assert 'version;desc="1.2.3"' in release
    assert "b" * 40 not in release and "test-secret" not in release
    assert "published_sha" not in release
    assert "media-src 'self'" in page["Content-Security-Policy"]
    assert page["Referrer-Policy"] == "no-referrer"
    assert not page.cookies


@pytest.mark.parametrize("flag", ["0", "yes", "1"])
def test_public_revision_requires_explicit_host_opt_in(lab, client, monkeypatch, flag):
    sha = "a" * 40
    monkeypatch.setenv("APP_RELEASE_SHA", sha.upper())
    monkeypatch.setenv("SANDBOX_PUBLIC_REVISION", flag)
    metadata = client.get(DEMO, secure=True)["Server-Timing"]
    assert f'git_sha;desc="{sha}"' in metadata
    if flag == "1":
        assert f'published_sha;desc="{sha}"' in metadata
    else:
        assert "published_sha" not in metadata


@pytest.mark.parametrize("sha", ["", "bad,sha"])
def test_unstamped_or_invalid_release_no_fallback_to_checkout(lab, client, monkeypatch, sha):
    monkeypatch.setenv("SANDBOX_PUBLIC_REVISION", "1")
    monkeypatch.setenv("APP_RELEASE_SHA", sha)
    monkeypatch.setenv("APP_DEPLOYED_AT", "missing")
    header = client.get(DEMO).get("Server-Timing", "")
    assert "git_sha" not in header and "deployed_at" not in header and "published_sha" not in header


def test_assets_are_not_application_routes(settings, client):
    assert client.get(VIDEO).status_code == 404
    settings.ROOT_URLCONF = "src.sandbox.urls"
    settings.BROWSER_SANDBOX = False
    assert client.get(VIDEO).status_code == 404


def test_media_is_read_only_and_exactly_allowlisted(clip, client):
    assert client.post(VIDEO, {}).status_code == 405
    for blocked in ("platform.html", "other.mp4", "walkthrough.fr.vtt"):
        assert client.get(DEMO + blocked).status_code == 404
    assert client.get(DEMO + "walkthrough.ru.vtt").status_code == 404  # Missing from fixture.
    track = client.get(DEMO + "walkthrough.en.vtt")
    assert track["Content-Type"] == "text/vtt; charset=utf-8"
    assert b"".join(track.streaming_content) == b"WEBVTT\n"
    head = client.head(VIDEO)
    assert head.status_code == 200
    assert head["Content-Length"] == "10" and not head.content
    response = client.get(VIDEO)
    assert response["Content-Type"] == "video/mp4"
    assert response["Accept-Ranges"] == "bytes"
    assert response["X-Content-Type-Options"] == "nosniff"
    assert b"".join(response.streaming_content) == b"0123456789"
    assert not response.cookies
    stale = client.get(VIDEO, headers={"Range": "bytes=1-4", "If-Range": '"earlier-build"'})
    assert stale.status_code == 200 and b"".join(stale.streaming_content) == b"0123456789"


@pytest.mark.parametrize(
    "range_spec, expected, body",
    [
        ("0-0", "0-0", b"0"),
        ("3-5", "3-5", b"345"),
        ("8-99", "8-9", b"89"),
        ("8-", "8-9", b"89"),
        ("-3", "7-9", b"789"),
    ],
)
def test_video_byte_ranges(clip, client, range_spec, expected, body):
    response = client.get(VIDEO, headers={"Range": "bytes=" + range_spec})
    assert response.status_code == 206
    assert response["Content-Range"] == f"bytes {expected}/10"
    assert int(response["Content-Length"]) == len(body)
    assert b"".join(response.streaming_content) == body


@pytest.mark.parametrize("spec", ["10-", "7-4", "-0", "-", "0-1,4-5", "9" * 300 + "-"])
def test_unsatisfiable_media_range(clip, client, spec):
    response = client.get(VIDEO, headers={"Range": "bytes=" + spec})
    assert response.status_code == 416 and response["Content-Range"] == "bytes */10"
    assert not response.content


@pytest.mark.asyncio
async def test_asgi_video_seek_streams_in_bounded_chunks(clip, tmp_path):
    data = b"A" + b"B" * 70000
    (tmp_path / "walkthrough.mp4").write_bytes(data)
    response = await AsyncClient().get(VIDEO, headers={"Range": "bytes=1-"})
    assert response.status_code == 206 and response.is_async
    chunks = [chunk async for chunk in response.streaming_content]
    assert len(chunks) > 1 and b"".join(chunks) == data[1:]


def test_packaged_video_and_captions_are_streamable(lab, client):
    # Read the MP4 header alone. Its playback index must precede audio/video data.
    prefix = client.get(VIDEO, headers={"Range": "bytes=0-511"})
    assert prefix.status_code == 206
    data = b"".join(prefix.streaming_content)
    assert len(data) == 512 and data[4:8] == b"ftyp"
    assert b"moov" in data and b"mdat" not in data
    for language in ("en", "es", "ru"):
        track = client.get(DEMO + f"walkthrough.{language}.vtt")
        assert track.status_code == 200 and track["Content-Type"].startswith("text/vtt")
        text = b"".join(track.streaming_content).decode("utf-8")
        assert text.startswith("WEBVTT") and " --> " in text
