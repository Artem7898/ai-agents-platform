"""Build the static guest site from commits in disposable repositories only."""

import subprocess
import sys
from pathlib import Path

import pytest

BUILDER = Path(__file__).resolve().parents[2] / "scripts" / "build_guest_pages.py"
SOURCE = "src/console/templates/sandbox"
MARKER = b'<meta name="agentops-source-sha" content="">'


def git(repo, *args):
    return subprocess.check_output(["git", *args], cwd=repo, text=True).strip()


def commit(repo, message):
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", message)
    return git(repo, "rev-parse", "--verify", "HEAD")


def write_sources(repo, revision):
    files = {
        "platform.html": b"<html><head>"
        + MARKER
        + b"</head>\r\n<body>"
        + revision
        + b" "
        + b"a" * 40
        + b"</body></html>\r\n",
        "walkthrough.mp4": b"\x00\xff\r\n" + revision,
        **{
            f"walkthrough.{locale}.vtt": b"WEBVTT\r\n" + locale.encode() + revision
            for locale in ("en", "es", "ru")
        },
    }
    for name, data in files.items():
        (repo / SOURCE / name).write_bytes(data)
    return files


@pytest.fixture
def repo(tmp_path, monkeypatch, request):
    for variable in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        monkeypatch.delenv(variable, raising=False)
    repo = tmp_path / "fixture"
    (repo / SOURCE).mkdir(parents=True)
    git(repo, "init", "-q", "--object-format=" + getattr(request, "param", "sha1"))
    git(repo, "config", "user.name", "Guest fixture")
    git(repo, "config", "user.email", "fixture@example.invalid")
    git(repo, "config", "commit.gpgsign", "false")
    git(repo, "config", "core.autocrlf", "false")
    (repo / SOURCE / "unrelated.html").write_bytes(b"Never publish this file")
    return repo


def build(repo, revision, output):
    return subprocess.run(
        [sys.executable, str(BUILDER), "--revision", revision, "--output", str(output)],
        cwd=repo,
        capture_output=True,
        text=True,
        timeout=30,
    )


def snapshot(directory):
    return {file.name: file.read_bytes() for file in directory.iterdir()}


def assert_release(output, files, sha):
    expected = files.copy()
    html = expected.pop("platform.html")
    stamped = b'<meta name="agentops-source-sha" content="' + sha.encode() + b'">'
    expected["index.html"] = html.replace(MARKER, stamped)
    expected[".nojekyll"] = b""
    assert snapshot(output) == expected
    assert (output / "index.html").read_bytes().count(stamped) == 1


@pytest.mark.parametrize("repo", ["sha1", "sha256"], indirect=True)
def test_r01_repeat_build_only_fills_marker_and_preserves_all_other_bytes(repo, tmp_path):
    files = write_sources(repo, b"A")
    sha = commit(repo, "Commit A")
    first, second = tmp_path / "first", tmp_path / "second"
    for path in (first, second):
        result = build(repo, sha, path)
        assert result.returncode == 0, result.stderr
        assert sha in result.stdout
        assert_release(path, files, sha)
    assert snapshot(first) == snapshot(second)
    if len(sha) == 64:
        assert build(repo, sha[:40], tmp_path / "prefix").returncode != 0
        assert not (tmp_path / "prefix").exists()
    assert (repo / SOURCE / "platform.html").read_bytes() == files["platform.html"]
    assert not git(repo, "status", "--porcelain")


def test_r02_explicit_commit_and_head_ignore_dirty_files_and_index(repo, tmp_path):
    first = write_sources(repo, b"A")
    a = commit(repo, "Commit A")
    second = write_sources(repo, b"B")
    b = commit(repo, "Commit B")
    assert a != b
    write_sources(repo, b"Uncommitted")
    git(repo, "add", f"{SOURCE}/walkthrough.es.vtt")
    before = snapshot(repo / SOURCE)
    for revision, sha, files in ((a.upper(), a, first), ("HEAD", b, second)):
        path = tmp_path / sha
        result = build(repo, revision, path)
        assert result.returncode == 0, result.stderr
        assert sha in result.stdout
        assert_release(path, files, sha)
    assert snapshot(repo / SOURCE) == before
    assert git(repo, "rev-parse", "HEAD") == b


@pytest.mark.parametrize(
    "case",
    [
        "short",
        "unknown",
        "expression",
        "blob",
        "tree",
        "tag",
        "video",
        "captions",
        "absent",
        "duplicate",
        "prefilled",
        "conflicting",
        "comment",
        "occupied",
        "empty_directory",
        "existing_file",
    ],
)
def test_r03_invalid_input_fails_without_disturbing_source_or_destination(repo, tmp_path, case):
    output = tmp_path / "site"
    write_sources(repo, b"A")
    source = repo / SOURCE
    replacements = {
        "absent": b"",
        "duplicate": MARKER * 2,
        "prefilled": MARKER.replace(b'""', b'"' + b"b" * 40 + b'"'),
        "conflicting": MARKER + b'<meta content="other" name="agentops-source-sha">',
        "comment": b"<!--" + MARKER + b"-->",
    }
    if case in replacements:
        template = source / "platform.html"
        template.write_bytes(template.read_bytes().replace(MARKER, replacements[case]))
    if case in {"video", "captions"}:
        (source / ("walkthrough.mp4" if case == "video" else "walkthrough.ru.vtt")).unlink()
    sha = commit(repo, "Committed source fixture")
    revision = "HEAD"
    if case == "short":
        revision = sha[:12]
    elif case == "unknown":
        revision = "f" * len(sha)
    elif case == "expression":
        revision = "HEAD^{commit}"
    elif case == "blob":
        revision = git(repo, "rev-parse", f"HEAD:{SOURCE}/platform.html")
    elif case == "tree":
        revision = git(repo, "rev-parse", "HEAD^{tree}")
    elif case == "tag":
        git(repo, "tag", "-a", "test", "-m", "Fixture tag")
        revision = git(repo, "rev-parse", "refs/tags/test")
    elif case in {"occupied", "empty_directory"}:
        output.mkdir()
        if case == "occupied":
            (output / "index.html").write_bytes(b"Keep this document")
    elif case == "existing_file":
        output.write_bytes(b"Keep this file")
    before = snapshot(source)
    result = build(repo, revision, output)
    assert result.returncode != 0
    assert result.stderr
    assert snapshot(source) == before
    if case in {"occupied", "empty_directory"}:
        assert snapshot(output) == (
            {"index.html": b"Keep this document"} if case == "occupied" else {}
        )
    elif case == "existing_file":
        assert output.read_bytes() == b"Keep this file"
    else:
        assert not output.exists()
    assert set(tmp_path.iterdir()) <= {repo, output}
