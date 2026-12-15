from importlib.metadata import PackageNotFoundError, version

import pytest

from src.core import build_info


@pytest.mark.parametrize("length", [40, 64])
def test_build_info_reads_verified_release_and_actual_rollout(monkeypatch, length):
    monkeypatch.setenv("APP_RELEASE_SHA", "A" * length)
    monkeypatch.setenv("APP_DEPLOYED_AT", "2026-12-11T01:25:00+02:00")
    assert build_info.build_info() == {
        "git_sha": "a" * length,
        "version": version("ai-agents-platform"),
        "deployed_at": "2026-12-10T23:25:00Z",
    }


def test_build_info_uses_source_revision_when_deployment_sha_is_unset(monkeypatch):
    monkeypatch.delenv("APP_RELEASE_SHA", raising=False)
    monkeypatch.delenv("APP_DEPLOYED_AT", raising=False)
    monkeypatch.setattr(build_info, "_source_sha", "b" * 40)

    info = build_info.build_info()
    assert info["git_sha"] == "b" * 40
    assert info["deployed_at"] is None


@pytest.mark.parametrize("rollout", ["", "2026-12-11T01:25:00", "not-a-timestamp"])
def test_build_info_omits_invalid_settings_without_guessing(rollout, monkeypatch):
    def missing_version(package):
        raise PackageNotFoundError(package)

    monkeypatch.setattr(build_info, "version", missing_version)
    monkeypatch.setenv("APP_RELEASE_SHA", "non-sha-configuration-value")
    monkeypatch.setenv("APP_DEPLOYED_AT", rollout)

    assert build_info.build_info() == {"git_sha": None, "version": None, "deployed_at": None}
