"""Record/check the exact local Windows web/worker dependency revision."""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import subprocess
from pathlib import Path

import django

ROOT = Path(__file__).resolve().parents[2]


def runtime_manifest(root: Path = ROOT) -> dict[str, str]:
    commit = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    ).stdout.strip()
    source = hashlib.sha256()
    paths = [
        root / "manage.py",
        root / "pyproject.toml",
        root / "scripts/windows/runtime_manifest.py",
    ]
    for directory in (root / "src", root / "config"):
        paths.extend(
            path
            for path in directory.rglob("*")
            if path.is_file()
            and path.suffix in {".py", ".html", ".js", ".css"}
            and "__pycache__" not in path.parts
        )
    for path in sorted(paths):
        source.update(path.relative_to(root).as_posix().encode("utf-8") + b"\0")
        source.update(hashlib.sha256(path.read_bytes()).digest())
    return {
        "git_sha": commit,
        "source_sha256": source.hexdigest(),
        "uv_lock_sha256": hashlib.sha256((root / "uv.lock").read_bytes()).hexdigest(),
        "django_version": django.get_version(),
        "python_version": platform.python_version(),
        "platform": platform.system(),
    }


def check_manifest(actual: dict[str, str], expected: dict[str, str]) -> None:
    if actual != expected:
        raise ValueError("Runtime differs from setup; stop both processes and rerun Setup.ps1")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--write", type=Path)
    action.add_argument("--check", type=Path)
    parser.add_argument("--service", choices=("Web", "Worker", "Check"), default="Check")
    options = parser.parse_args()
    try:
        manifest = runtime_manifest()
        if options.check:
            check_manifest(manifest, json.loads(options.check.read_text(encoding="utf-8")))
        if options.write:
            options.write.parent.mkdir(parents=True, exist_ok=True)
            options.write.write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
    except (OSError, ValueError, subprocess.SubprocessError):
        parser.exit(1, "Runtime verification failed; stop both processes and rerun Setup.ps1.\n")
    print(json.dumps({**manifest, "process": options.service}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
