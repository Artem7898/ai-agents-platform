"""Exercise the guest document over plain project-path HTTP, independently of Django."""

import os
import shutil
import subprocess
import sys
import threading
from contextlib import contextmanager
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / "src/console/templates/sandbox/platform.html"
MARKER = b'<meta name="agentops-source-sha" content="">'
pytestmark = pytest.mark.skipif(
    os.environ.get("CONSOLE_BROWSER_TESTS") != "1", reason="Requires Chromium"
)


class GuestHandler(SimpleHTTPRequestHandler):
    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()


@contextmanager
def serve(directory):
    handler = partial(GuestHandler, directory=str(directory))
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/ai-agents-platform/"
        finally:
            server.shutdown()
            thread.join()


def chromium_test(mode, url, *args):
    env = os.environ.copy()
    if chromium := shutil.which("chromium") or shutil.which("chromium-browser"):
        env.setdefault("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH", chromium)
    subprocess.run(
        ["node", "tests/browser/platform-static-reports.mjs", mode, url, *args],
        cwd=ROOT,
        env=env,
        timeout=120,
        check=True,
    )


@pytest.mark.parametrize("mode", ["static-sha", "report-heading"])
def test_original_report_regressions(tmp_path, mode):
    # A controlled HTTP response isolates the browser regression from the build CLI.
    sha = "a" * 40
    document = TEMPLATE.read_bytes().replace(MARKER, b"")
    marker = MARKER.replace(b'""', f'"{sha}"'.encode())
    index = tmp_path / "ai-agents-platform" / "index.html"
    index.parent.mkdir()
    index.write_bytes(document.replace(b"<head>", b"<head>" + marker, 1))
    with serve(tmp_path) as url:
        chromium_test(mode, url, sha)


def head_sha(repo):
    return subprocess.check_output(
        ["git", "rev-parse", "--verify", "HEAD^{commit}"], cwd=repo, text=True
    ).strip()


def build_site(repo, output):
    sha = head_sha(repo)
    subprocess.run(
        [
            sys.executable,
            ROOT / "scripts/build_guest_pages.py",
            "--revision",
            sha,
            "--output",
            output,
        ],
        cwd=repo,
        check=True,
        timeout=30,
    )
    return sha


@pytest.fixture(scope="module")
def checkout(tmp_path_factory):
    root = tmp_path_factory.mktemp("guest-http")
    site = root / "ai-agents-platform"
    if prepared := os.environ.get("GUEST_PAGES_DIR"):
        # CI hands us its real, completed artifact. Only this copy is served.
        shutil.copytree(prepared, site)
        sha = head_sha(ROOT)
    else:
        sha = build_site(ROOT, site)
    with serve(root) as url:
        yield url, sha, site / "index.html"


@pytest.mark.parametrize(
    "mode",
    [
        "checkout",
        "metadata",
        "offline",
        "translations",
        "clipboard",
        "language",
        "lifecycle",
        "privacy",
    ],
)
def test_static_reports(checkout, tmp_path, mode):
    url, sha, index = checkout
    chromium_test(mode, url, sha, index, TEMPLATE, tmp_path)


@pytest.fixture(scope="module")
def next_release(tmp_path_factory):
    # A real second source commit, even with a shallow checkout or only one release.
    root = tmp_path_factory.mktemp("guest-release")
    repo = root / "source"
    folder = repo / TEMPLATE.parent.relative_to(ROOT)
    folder.mkdir(parents=True)
    shutil.copyfile(TEMPLATE, folder / TEMPLATE.name)
    for asset in TEMPLATE.parent.glob("walkthrough.*"):
        (folder / asset.name).write_bytes(b"Second test release")
    for args in (
        ["init", "-q"],
        ["add", "."],
        [
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit",
            "--no-gpg-sign",
            "-qm",
            "Second test release",
        ],
    ):
        subprocess.run(["git", *args], cwd=repo, check=True)
    site = root / "site"
    return build_site(repo, site), site / "index.html"


@pytest.mark.parametrize("mode", ["mixed", "legacy"])
def test_upgrade_on_same_origin(checkout, next_release, tmp_path, mode):
    _, sha, original = checkout
    new_sha, new_index = next_release
    assert sha != new_sha
    index = tmp_path / "ai-agents-platform" / "index.html"
    index.parent.mkdir()
    shutil.copyfile(original, index)
    with serve(tmp_path) as url:
        chromium_test(mode, url, sha, index, TEMPLATE, tmp_path, new_sha, new_index)
