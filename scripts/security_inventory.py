"""Export every registry pin for pip-audit, and disclose non-registry audit gaps.

This intentionally scans all locked platforms and extras, rather than the current
interpreter's installed subset. The package's Git source is pinned but is not
covered by PyPI's vulnerability database.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import tomllib
from pathlib import Path


def inventory(lock_bytes: bytes) -> tuple[str, dict]:
    lock = tomllib.loads(lock_bytes.decode("utf-8"))
    requirements = set()
    gaps = []
    for package in lock["package"]:
        name = package["name"]
        version = package["version"]
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name) or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9.!+_-]*", version
        ):
            raise ValueError("Invalid locked package identity")
        source = package["source"]
        if "registry" in source:
            hashes = {
                artifact["hash"]
                for artifact in [package.get("sdist", {}), *package.get("wheels", [])]
                if "hash" in artifact
            }
            if not hashes or any(not re.fullmatch(r"sha256:[a-f0-9]{64}", h) for h in hashes):
                raise ValueError("Registry artifact is missing a SHA-256 pin")
            requirements.add(f"{name}=={version}" + "".join(f" --hash={h}" for h in sorted(hashes)))
        else:
            # Do not export source URLs: a private registry/Git URL can contain a credential.
            git_commit = source.get("git", "").rpartition("#")[2]
            gaps.append(
                {
                    "name": name,
                    "version": version,
                    "source_kind": "git" if "git" in source else "local",
                    "commit": git_commit if re.fullmatch(r"[a-f0-9]{40,64}", git_commit) else None,
                    "reason": "source_review_required; not covered by registry advisory scan",
                }
            )
    if not requirements:
        raise ValueError("No auditable registry packages in lockfile")
    return "\n".join(sorted(requirements)) + "\n", {
        "schema_version": 1,
        "lock_sha256": hashlib.sha256(lock_bytes).hexdigest(),
        "scope": "all_locked_registry_packages_including_extras_and_platforms",
        "registry_pin_count": len(requirements),
        "source_audit_gaps": sorted(gaps, key=lambda item: item["name"]),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lock", type=Path, default=Path("uv.lock"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    requirements, coverage = inventory(args.lock.read_bytes())
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "python-requirements.txt").write_text(requirements, encoding="utf-8")
    (args.output / "python-coverage.json").write_text(
        json.dumps(coverage, indent=2) + "\n", encoding="utf-8"
    )
    print(
        f"Exported {coverage['registry_pin_count']} registry pins; see python-coverage.json for gaps"
    )


if __name__ == "__main__":
    main()
