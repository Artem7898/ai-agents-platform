"""Public-safe metadata about the app artifact and its deployment."""

import os
import re
import subprocess
from datetime import UTC, datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import TypedDict


class BuildInfo(TypedDict):
    git_sha: str | None
    version: str | None
    deployed_at: str | None


def _git_sha(value: str) -> str | None:
    return value.lower() if re.fullmatch(r"(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})", value) else None


def _source_revision() -> str | None:
    root = Path(__file__).resolve().parents[2]
    if not (root / ".git").exists():
        return None
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--verify", "HEAD^{commit}"],
            capture_output=True,
            text=True,
            check=True,
            timeout=2,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return _git_sha(result.stdout.strip())


_source_sha = _source_revision()


def build_info() -> BuildInfo:
    configured_sha = os.environ.get("APP_RELEASE_SHA", "")
    git_sha = _git_sha(configured_sha) if configured_sha else _source_sha
    try:
        build_version = version("ai-agents-platform")
    except PackageNotFoundError:
        build_version = None

    # The rollout is supplied by the deployment. A restart or image build time
    # does not indicate when that rollout occurred.
    configured_date = os.environ.get("APP_DEPLOYED_AT", "")
    deployed_at = None
    try:
        rollout = datetime.fromisoformat(configured_date)
        if rollout.tzinfo is not None:
            deployed_at = rollout.astimezone(UTC).isoformat().replace("+00:00", "Z")
    except (ValueError, OverflowError):
        pass

    return {"git_sha": git_sha, "version": build_version, "deployed_at": deployed_at}
