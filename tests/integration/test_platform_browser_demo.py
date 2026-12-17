"""The offline platform exercise is exposed only by the isolated browser sandbox."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
URL = "/sandbox/platform/"


@pytest.fixture
def sandbox(settings):
    settings.ROOT_URLCONF = "src.sandbox.urls"
    settings.BROWSER_SANDBOX = True


def test_platform_demo_is_absent_outside_the_sandbox(client, settings):
    assert client.get(URL).status_code == 404
    settings.ROOT_URLCONF = "src.sandbox.urls"
    settings.BROWSER_SANDBOX = False
    assert client.get(URL).status_code == 404


def test_platform_demo_is_a_read_only_page(sandbox, client):
    page = client.get(URL)
    assert page.status_code == 200
    assert page["Content-Type"].startswith("text/html")
    assert page.content == (ROOT / "src/console/templates/sandbox/platform.html").read_bytes()
    assert "connect-src 'none'" in page["Content-Security-Policy"]
    assert client.post(URL, {"action": "confirm"}).status_code == 405
    legacy = client.get("/sandbox/?lang=ru")
    assert legacy.status_code == 200 and f"{URL}#lang=ru" in legacy.content.decode()


@pytest.mark.skipif(os.environ.get("CONSOLE_BROWSER_TESTS") != "1", reason="Requires Chromium")
def test_platform_demo_in_chromium(sandbox, live_server, tmp_path):
    environment = os.environ.copy()
    if chromium := shutil.which("chromium") or shutil.which("chromium-browser"):
        environment.setdefault("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH", chromium)
    subprocess.run(
        ["node", "tests/browser/platform-demo.mjs", live_server.url, str(tmp_path)],
        cwd=ROOT,
        env=environment,
        check=True,
        timeout=60,
    )
