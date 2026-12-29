"""Guest diagnosis, trust labels and privacy in the browser-only platform demo."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.skipif(os.environ.get("CONSOLE_BROWSER_TESTS") != "1", reason="Requires Chromium")
@pytest.mark.parametrize(
    ("release", "public", "expected_sha", "mode"),
    [
        pytest.param("a" * 40, "1", "a" * 40, "full", id="guest-walkthrough"),
        pytest.param("B" * 40, "1", "b" * 40, "metadata", id="published"),
        pytest.param("C" * 40, "0", "c" * 40, "metadata", id="private"),
        pytest.param("D" * 64, "yes", "d" * 64, "metadata", id="unconfirmed"),
        pytest.param(None, "1", None, "metadata", id="unset"),
        pytest.param("g" * 40, "1", None, "metadata", id="invalid"),
    ],
)
def test_guest_evidence_in_chromium(
    settings, live_server, monkeypatch, tmp_path, release, public, expected_sha, mode
):
    settings.ROOT_URLCONF = "src.sandbox.urls"
    settings.BROWSER_SANDBOX = True
    if release is None:
        monkeypatch.delenv("APP_RELEASE_SHA", raising=False)
    else:
        monkeypatch.setenv("APP_RELEASE_SHA", release)
    monkeypatch.setenv("SANDBOX_PUBLIC_REVISION", public)
    monkeypatch.setenv("APP_DEPLOYED_AT", "2026-12-19T12:00:00Z")
    environment = os.environ.copy()
    if chromium := shutil.which("chromium") or shutil.which("chromium-browser"):
        environment.setdefault("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH", chromium)
    subprocess.run(
        [
            "node",
            "tests/browser/platform-evidence.mjs",
            live_server.url,
            str(tmp_path),
            mode,
            expected_sha or "",
        ],
        cwd=ROOT,
        env=environment,
        check=True,
        timeout=60,
    )
