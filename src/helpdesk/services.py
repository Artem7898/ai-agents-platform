"""A local source event, run and queue command commit together."""

import hashlib
import json

from django.core.exceptions import ObjectDoesNotExist
from django.db import transaction

from src.core.privacy import minimize_ticket_input
from src.runs.services import create_run_sync

from .models import HelpdeskEvent, HelpdeskSource
from .schemas import LocalTicketEventV1


class EventConflict(ValueError):
    pass


def accept_event(source_id, event: LocalTicketEventV1, *, authenticated_secret_name=None):
    # Hash the typed original before minimization so changed private fields
    # cannot silently reuse an old event identity after redaction.
    content = event.model_dump(mode="json", exclude={"event_id"})
    digest = hashlib.sha256(json.dumps(
        content, sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False,
    ).encode()).hexdigest()
    ticket = minimize_ticket_input(content)
    with transaction.atomic():
        source = HelpdeskSource.objects.select_for_update(of=("self",)).select_related(
            "owner", "workflow"
        ).get(pk=source_id, enabled=True)
        if (
            not source.owner.is_active
            or source.workflow.owner_id != source.owner_id
            or (
                authenticated_secret_name is not None
                and authenticated_secret_name != source.secret_name
            )
        ):
            raise ObjectDoesNotExist("Source is unavailable")
        source.clean()
        existing = HelpdeskEvent.objects.filter(source=source, event_id=event.event_id).first()
        if existing is None:
            existing = HelpdeskEvent.objects.filter(
                source=source, ticket_id=event.ticket_id, ticket_version=event.ticket_version,
            ).first()
            if existing is not None:
                # Never accept an event ID without durably reserving it. The
                # sender must retry the original delivery identity for replay.
                raise EventConflict("Ticket revision already has a different event identity")
        if existing:
            if existing.payload_hash != digest:
                raise EventConflict("Event identity already belongs to different content")
            return existing, False
        # This synchronous service uses this connection and the outer atomic
        # transaction. Calling an independent HTTP execution API would not.
        run = create_run_sync(source.workflow_id, ticket, source.owner)
        receipt = HelpdeskEvent.objects.create(
            source=source, event_id=event.event_id, ticket_id=event.ticket_id,
            ticket_version=event.ticket_version, payload_hash=digest, mode=source.mode, run=run,
        )
        return receipt, True
