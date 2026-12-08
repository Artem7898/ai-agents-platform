"""Verify a recovery bundle with Python's standard library, without Django."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# Only the repository's source is imported; evidence is always parsed as data.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.side_effects.evidence import EvidenceError, verify_bundle  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--expected-manifest-sha256")
    args = parser.parse_args()
    try:
        result = verify_bundle(args.bundle, expected_manifest_sha256=args.expected_manifest_sha256)
    except (EvidenceError, OSError) as exc:
        message = str(exc) if isinstance(exc, EvidenceError) else "Evidence files could not be read"
        print("Evidence verification failed: " + message, file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
