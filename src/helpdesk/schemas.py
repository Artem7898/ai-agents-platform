"""Versioned local webhook envelope; callers cannot select a workflow or URL."""

from pydantic import BaseModel, ConfigDict, Field


class LocalTicketEventV1(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    schema_version: int = Field(default=1, ge=1, le=1)
    event_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_.:-]+$")
    ticket_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    ticket_version: int = Field(ge=1, le=2**63 - 1)
    subject: str = Field(default="", max_length=500)
    text: str = Field(min_length=1, max_length=16000)
