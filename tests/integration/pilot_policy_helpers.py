"""Synthetic approvals for isolated test databases only."""

import hashlib
import json
from datetime import timedelta

from django.utils import timezone


def enable_pilot_policy(settings, tmp_path, owner, team, recipient):
    from pathlib import Path

    report = json.loads(Path(settings.TRIAGE_COMMERCIAL_PILOT_QUALIFICATION_FILE).read_bytes())
    now = timezone.now()
    policy = {
        "version": 1,
        "approved": True,
        "customer_approval_ref": "TEST-ONLY",
        "processing_terms_ref": "TEST-TERMS",
        "retention_plan_ref": "TEST-RETENTION",
        "purpose": "supervised_ticket_triage_v2",
        "data_fields": ["ticket_id", "subject", "text"],
        "valid_from": (now - timedelta(hours=1)).isoformat(),
        "expires_at": (now + timedelta(days=1)).isoformat(),
        "owner_id": owner.pk,
        "team_id": str(team.pk),
        "recipient_id": recipient.pk,
        "ollama_base_url": settings.LLM_ALLOWED_BASE_URLS[0],
        "model_version": report["metadata"]["model_version"],
        "model_digest": report["metadata"]["model_digest"].removeprefix("sha256:"),
        **{
            name + "_sha256": report["files_sha256"][name]
            for name in ("inputs", "labels", "development_inputs")
        },
    }
    pin_policy(settings, tmp_path, policy)
    return policy


def pin_policy(settings, tmp_path, policy):
    path = tmp_path / "test-policy.json"
    path.write_text(json.dumps(policy), encoding="utf-8")
    settings.TRIAGE_COMMERCIAL_PILOT_POLICY_FILE = str(path)
    settings.TRIAGE_COMMERCIAL_PILOT_POLICY_SHA256 = hashlib.sha256(path.read_bytes()).hexdigest()
