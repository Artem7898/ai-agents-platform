import json
import tomllib
from pathlib import Path

import pytest

from scripts.security_inventory import inventory


def test_security_inventory_covers_every_locked_registry_pin_and_discloses_git_gap():
    source = Path("uv.lock").read_bytes()
    text, coverage = inventory(source)
    expected = {
        (p["name"], p["version"])
        for p in tomllib.loads(source.decode())["package"]
        if "registry" in p["source"]
    }
    actual = {tuple(line.split(" ", 1)[0].split("==")) for line in text.splitlines()}
    assert actual == expected
    assert coverage["registry_pin_count"] == len(expected)
    nova = next(gap for gap in coverage["source_audit_gaps"] if gap["name"] == "django-nova")
    assert nova["commit"] == "40d85a05b32a8f5ddb50d9d640362a3fafc7ecb3"
    assert nova["source_kind"] == "git"
    assert nova["version"] == "0.7.5"


def test_security_inventory_does_not_export_git_url_credentials():
    source = b"""[[package]]
name = "private"
version = "1.0"
source = {git = "https://secret-token@example.test/repo#aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}
[[package]]
name = "safe"
version = "1.0"
source = {registry = "https://pypi.org/simple"}
sdist = {hash = "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}
"""
    text, coverage = inventory(source)
    exported = text + json.dumps(coverage)
    assert "secret-token" not in exported
    assert "example.test" not in exported
    assert "safe==1.0 --hash=sha256:" in text


@pytest.mark.parametrize("name", ["bad\\n--index-url", "--requirement", "a b"])
def test_security_inventory_rejects_requirement_injection(name):
    lock = f'''[[package]]
name = "{name}"
version = "1.0"
source = {{registry = "https://pypi.org/simple"}}
sdist = {{hash = "sha256:{"a" * 64}"}}
'''
    with pytest.raises(ValueError):
        inventory(lock.encode())


def test_security_inventory_requires_registry_artifact_hashes():
    with pytest.raises(ValueError, match="SHA-256"):
        inventory(
            b'[[package]]\nname="safe"\nversion="1.0"\nsource={registry="https://pypi.org/simple"}'
        )
