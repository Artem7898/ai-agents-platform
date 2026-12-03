"""Proof and retry boundaries for the opt-in external-operation pilot."""

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from src.side_effects.providers.base import Finding, ReconciliationFinding
from src.side_effects.schemas import OperationPolicy, OperationState, SyntheticEmailPayload
from src.side_effects.state_machine import proven_finding, safe_retry, state_for_finding


@pytest.mark.parametrize(
    ("finding", "expected"),
    [
        (
            ReconciliationFinding(
                Finding.ACCEPTED, provider_reference="receipt-1", authoritative=True
            ),
            Finding.ACCEPTED,
        ),
        (
            ReconciliationFinding(Finding.ACCEPTED, provider_reference="receipt-1"),
            Finding.UNKNOWN,
        ),
        (ReconciliationFinding(Finding.ACCEPTED, authoritative=True), Finding.UNKNOWN),
        (
            ReconciliationFinding(
                Finding.NOT_ACCEPTED_PROVEN,
                authoritative=True,
                completeness_scope="intent",
            ),
            Finding.NOT_ACCEPTED_PROVEN,
        ),
        (
            ReconciliationFinding(Finding.NOT_ACCEPTED_PROVEN, authoritative=True),
            Finding.UNKNOWN,
        ),
        (
            ReconciliationFinding(Finding.NOT_ACCEPTED_PROVEN, completeness_scope="intent"),
            Finding.UNKNOWN,
        ),
        (
            ReconciliationFinding(Finding.UNKNOWN, authoritative=True, completeness_scope="intent"),
            Finding.UNKNOWN,
        ),
        (ReconciliationFinding(Finding.UNKNOWN), Finding.UNKNOWN),
    ],
)
def test_only_qualified_provider_evidence_proves_an_external_outcome(finding, expected):
    assert proven_finding(finding) == expected


def test_absent_provider_observation_does_not_imply_non_acceptance():
    observation = ReconciliationFinding(
        Finding.UNKNOWN, event_type="unknown", error_kind="not_found"
    )
    assert proven_finding(observation) == Finding.UNKNOWN
    assert state_for_finding(proven_finding(observation)) == OperationState.REVIEW_REQUIRED


@pytest.mark.parametrize(
    ("finding", "expected"),
    [
        (Finding.ACCEPTED, OperationState.ACCEPTED),
        (Finding.NOT_ACCEPTED_PROVEN, OperationState.NOT_ACCEPTED_PROVEN),
        (Finding.UNKNOWN, OperationState.REVIEW_REQUIRED),
    ],
)
def test_external_outcomes_keep_acceptance_rejection_and_uncertainty_distinct(finding, expected):
    assert state_for_finding(finding) == expected


@pytest.mark.parametrize("supports_idempotent_dispatch", [False, True])
@pytest.mark.parametrize("remaining_seconds", [None, -1, 0, 1])
def test_strict_policy_never_retries_unknown_even_if_a_provider_advertises_idempotency(
    supports_idempotent_dispatch, remaining_seconds
):
    now = datetime(2026, 1, 1, tzinfo=UTC)
    expires_at = None if remaining_seconds is None else now + timedelta(seconds=remaining_seconds)
    assert not safe_retry(
        finding=Finding.UNKNOWN,
        policy=OperationPolicy.STRICT,
        supports_idempotent_dispatch=supports_idempotent_dispatch,
        idempotency_expires_at=expires_at,
        now=now,
    )


@pytest.mark.parametrize(
    ("supports_idempotent_dispatch", "remaining_seconds", "expected"),
    [(False, 1, False), (True, None, False), (True, -1, False), (True, 0, False), (True, 1, True)],
)
def test_unknown_retry_requires_both_explicit_policy_and_a_still_valid_provider_guarantee(
    supports_idempotent_dispatch, remaining_seconds, expected
):
    now = datetime(2026, 1, 1, tzinfo=UTC)
    expires_at = None if remaining_seconds is None else now + timedelta(seconds=remaining_seconds)
    assert (
        safe_retry(
            finding=Finding.UNKNOWN,
            policy=OperationPolicy.PROVIDER_IDEMPOTENT,
            supports_idempotent_dispatch=supports_idempotent_dispatch,
            idempotency_expires_at=expires_at,
            now=now,
        )
        is expected
    )


@pytest.mark.parametrize("policy", list(OperationPolicy))
def test_proven_acceptance_prevents_another_dispatch_even_with_an_unexpired_provider_key(policy):
    now = datetime(2026, 1, 1, tzinfo=UTC)
    assert not safe_retry(
        finding=Finding.ACCEPTED,
        policy=policy,
        supports_idempotent_dispatch=True,
        idempotency_expires_at=now + timedelta(hours=24),
        now=now,
    )


@pytest.mark.parametrize("policy", list(OperationPolicy))
def test_authoritatively_proven_non_acceptance_can_be_retried_without_provider_deduplication(
    policy,
):
    assert safe_retry(
        finding=Finding.NOT_ACCEPTED_PROVEN,
        policy=policy,
        supports_idempotent_dispatch=False,
        idempotency_expires_at=None,
        now=datetime(2026, 1, 1, tzinfo=UTC),
    )


def test_synthetic_payload_contains_only_opaque_recipient_and_fixed_template():
    payload = SyntheticEmailPayload.model_validate(
        {"recipient_ref": "demo-recipient-ES_001", "correlation_id": "ES-001"}
    )
    assert payload.model_dump() == {
        "recipient_ref": "demo-recipient-ES_001",
        "template_id": "demo_notification_v1",
        "correlation_id": "ES-001",
    }
    with pytest.raises(ValidationError):
        payload.recipient_ref = "demo-recipient-other"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("recipient_ref", "someone@example.com"),
        ("recipient_ref", "demo-recipient-a@example.com"),
        ("recipient_ref", "demo-recipient-"),
        ("recipient_ref", "demo-recipient-" + "a" * 49),
        ("recipient_ref", "demo-recipient-á"),
        ("recipient_ref", "demo-recipient-a\n"),
        ("recipient_ref", 1),
        ("correlation_id", ""),
        ("correlation_id", "a" * 65),
        ("correlation_id", "someone@example.com"),
        ("correlation_id", "correlation with spaces"),
        ("correlation_id", None),
        ("template_id", "arbitrary_template"),
        ("template_id", None),
    ],
)
def test_synthetic_payload_rejects_real_addresses_and_unbounded_or_untyped_fields(field, value):
    values = {"recipient_ref": "demo-recipient-ES_001", "correlation_id": "ES-001"}
    values[field] = value
    with pytest.raises(ValidationError):
        SyntheticEmailPayload.model_validate(values)


@pytest.mark.parametrize("extra", ["email", "body", "html", "api_key", "provider", "intent_key"])
def test_synthetic_payload_cannot_smuggle_real_content_credentials_or_trusted_identity(extra):
    with pytest.raises(ValidationError):
        SyntheticEmailPayload.model_validate(
            {
                "recipient_ref": "demo-recipient-ES_001",
                "correlation_id": "ES-001",
                extra: "untrusted-value",
            }
        )


@pytest.mark.parametrize("missing", ["recipient_ref", "correlation_id"])
def test_synthetic_payload_requires_the_recipient_reference_and_correlation(missing):
    values = {"recipient_ref": "demo-recipient-ES_001", "correlation_id": "ES-001"}
    del values[missing]
    with pytest.raises(ValidationError):
        SyntheticEmailPayload.model_validate(values)
