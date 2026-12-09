"""Server-provisioned sources and durable inbound event identities."""

import uuid
from typing import TYPE_CHECKING

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction


class HelpdeskSource(models.Model):
    if TYPE_CHECKING:
        owner_id: int
        workflow_id: uuid.UUID

    class Mode(models.TextChoices):
        OBSERVE = "observe", "Observe without writes"
        CONFIRMED = "confirmed", "Explicitly confirmed local writes"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    name = models.SlugField(max_length=80)
    workflow = models.ForeignKey("workflows.Workflow", on_delete=models.PROTECT)
    secret_name = models.CharField(max_length=128)
    enabled = models.BooleanField(default=False)
    mode = models.CharField(max_length=16, choices=Mode.choices, default=Mode.OBSERVE)
    writes_enabled = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["owner", "name"], name="helpdesk_owner_source_name")
        ]

    def clean(self):
        from src.agents.models import Agent
        from src.agents.tool_registry import ToolRegistry

        if self.workflow_id and self.workflow.owner_id != self.owner_id:
            raise ValidationError("The workflow must belong to the source owner")
        if self.mode == self.Mode.OBSERVE and self.writes_enabled:
            raise ValidationError("Observation mode cannot enable writes")
        if not self.secret_name or len(self.secret_name) > 128:
            raise ValidationError("A server-provisioned secret alias is required")
        if not self.workflow_id:
            return
        allowed_names = {"search_knowledge_base"}
        if self.mode == self.Mode.CONFIRMED:
            allowed_names |= {"save_ticket_classification", "save_ticket_classification_v2"}
        allowed = {spec.id for spec in ToolRegistry.get_specs() if spec.name in allowed_names}
        spec = self.workflow.to_spec()
        if any(node.tool_id is not None and node.tool_id not in allowed for node in spec.nodes):
            raise ValidationError("The local source workflow includes an unsupported tool")
        agent_ids = {node.agent_id for node in spec.nodes if node.agent_id is not None}
        for agent in Agent.objects.filter(pk__in=agent_ids):
            if getattr(agent, "owner_id") != self.owner_id or set(agent.to_spec().tool_ids) - allowed:
                raise ValidationError("Source agents must have only the source's allowed tools")

    def save(self, *args, **kwargs):
        with transaction.atomic():
            if not self._state.adding:
                old = type(self).objects.select_for_update().get(pk=self.pk)
                if old.owner_id != self.owner_id or old.name != self.name:
                    raise ValidationError("Source owner and identity are immutable")
            self.full_clean()
            return super().save(*args, **kwargs)


class EventQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise ValidationError("Inbound event receipts are immutable")

    def delete(self):
        raise ValidationError("Inbound event receipts are immutable")


class HelpdeskEvent(models.Model):
    if TYPE_CHECKING:
        source_id: uuid.UUID
        run_id: uuid.UUID

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    source = models.ForeignKey(HelpdeskSource, on_delete=models.PROTECT, related_name="events")
    event_id = models.CharField(max_length=128)
    ticket_id = models.CharField(max_length=64)
    ticket_version = models.PositiveBigIntegerField()
    payload_hash = models.CharField(max_length=64)
    mode = models.CharField(max_length=16, choices=HelpdeskSource.Mode.choices)
    run = models.OneToOneField("runs.WorkflowRun", on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)
    objects = EventQuerySet.as_manager()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["source", "event_id"], name="helpdesk_source_event"),
            models.UniqueConstraint(
                fields=["source", "ticket_id", "ticket_version"], name="helpdesk_ticket_revision"
            ),
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError("Inbound event receipts are immutable")
        kwargs["force_insert"] = True
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Inbound event receipts are immutable")
