"""Guest diagnosis, trust labels and privacy in the browser-only platform demo."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.skipif(os.environ.get("CONSOLE_BROWSER_TESTS") != "1", reason="Requires Chromium")
def test_guest_evidence_in_chromium(settings, live_server, monkeypatch):
    settings.ROOT_URLCONF = "src.sandbox.urls"
    settings.BROWSER_SANDBOX = True
    monkeypatch.setenv("APP_RELEASE_SHA", "a" * 40)
    monkeypatch.setenv("SANDBOX_PUBLIC_REVISION", "1")
    monkeypatch.setenv("APP_DEPLOYED_AT", "2026-12-19T12:00:00Z")
    environment = os.environ.copy()
    if chromium := shutil.which("chromium") or shutil.which("chromium-browser"):
        environment.setdefault("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH", chromium)
    subprocess.run(
        ["node", "tests/browser/platform-evidence.mjs", live_server.url],
        cwd=ROOT,
        env=environment,
        check=True,
        timeout=60,
    )
