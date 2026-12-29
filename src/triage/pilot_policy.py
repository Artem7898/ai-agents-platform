"""A locally pinned record of external approval, never a substitute for customer consent."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from django.conf import settings
from django.utils import timezone
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, PositiveInt

from src.core.privacy import minimize_ticket_input

from .evaluation import read_json
from .models import TriageMembership
from .qualification import DEFAULT_THRESHOLDS, PILOT_MODEL, PilotQualificationError

Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Reference = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{1,95}$")]


class PilotPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    version: Literal[1]
    approved: Literal[True]
    customer_approval_ref: Reference
    processing_terms_ref: Reference
    retention_plan_ref: Reference
    purpose: Literal["supervised_ticket_triage_v2"]
    data_fields: tuple[Literal["ticket_id"], Literal["subject"], Literal["text"]]
    valid_from: AwareDatetime
    expires_at: AwareDatetime
    owner_id: PositiveInt
    team_id: UUID
    recipient_id: PositiveInt
    ollama_base_url: str = Field(max_length=512)
    model_version: Reference
    model_digest: Digest
    inputs_sha256: Digest
    labels_sha256: Digest
    development_inputs_sha256: Digest

    def check_model(self, endpoint, metadata):
        if (
            endpoint != self.ollama_base_url
            or metadata.model != PILOT_MODEL
            or metadata.model_version != self.model_version
            or (metadata.model_digest or "").removeprefix("sha256:") != self.model_digest
        ):
            raise PilotQualificationError()

    def check_files(self, files):
        if any(
            files[key] != getattr(self, key + "_sha256")
            for key in ("inputs", "labels", "development_inputs")
        ):
            raise PilotQualificationError()

    def check_route(self, owner_id):
        if (
            owner_id != self.owner_id
            or not TriageMembership.objects.filter(
                team_id=self.team_id,
                team__owner_id=self.owner_id,
                team__owner__is_active=True,
                user_id=self.recipient_id,
                active=True,
                user__is_active=True,
            ).exists()
        ):
            raise PilotQualificationError()

    def route(self):
        return {"team_id": str(self.team_id), "recipient_id": self.recipient_id}


def policy_required() -> bool:
    return bool(
        getattr(settings, "TRIAGE_COMMERCIAL_PILOT_POLICY_REQUIRED", False)
        or settings.TRIAGE_COMMERCIAL_PILOT_POLICY_FILE
        or settings.TRIAGE_COMMERCIAL_PILOT_POLICY_SHA256
    )


def load_policy() -> PilotPolicy:
    """Read on each use so withdrawal or expiration stops new processing."""
    try:
        value, digest = read_json(settings.TRIAGE_COMMERCIAL_PILOT_POLICY_FILE, limit=16_384)
        if (
            digest != settings.TRIAGE_COMMERCIAL_PILOT_POLICY_SHA256
            or not isinstance(value, dict)
            or value.get("approved") is not True
            or type(value.get("version")) is not int
            or value["data_fields"] != ["ticket_id", "subject", "text"]
        ):
            raise PilotQualificationError()
        policy = PilotPolicy.model_validate(
            {
                **value,
                "team_id": UUID(value["team_id"]),
                "data_fields": tuple(value["data_fields"]),
                "valid_from": datetime.fromisoformat(value["valid_from"]),
                "expires_at": datetime.fromisoformat(value["expires_at"]),
            }
        )
        if not policy.valid_from <= timezone.now() < policy.expires_at:
            raise PilotQualificationError()
        if policy.owner_id == policy.recipient_id:
            raise PilotQualificationError()
        return policy
    except (OSError, KeyError, AttributeError, TypeError, ValueError, RecursionError):
        raise PilotQualificationError() from None


def check_policy_report(report, metadata):
    policy = load_policy()
    policy.check_files(report["files_sha256"])
    policy.check_model(policy.ollama_base_url, metadata)
    for metric, threshold in DEFAULT_THRESHOLDS.items():
        actual = report["commercial_pilot"]["thresholds"][metric]
        weaker = actual > threshold if metric == "invalid_output_rate" else actual < threshold
        if weaker:
            raise PilotQualificationError()


def pilot_input(data):
    if set(data) - {"ticket_id", "subject", "text"}:
        raise PilotQualificationError()
    return minimize_ticket_input(data)
