"""Exercise the guest document over plain project-path HTTP, independently of Django."""

import os
import shutil
import subprocess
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


@contextmanager
def serve(directory):
    handler = partial(SimpleHTTPRequestHandler, directory=str(directory))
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
