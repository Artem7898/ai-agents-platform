"""Provision the supervised V2 pilot on a trusted deployment host."""

import json
from urllib.parse import urlsplit

import httpx
from asgiref.sync import async_to_sync
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from src.runtimes.models import LLMRuntime
from src.runtimes.policies import validate_runtime_endpoint
from src.triage.prompts import pilot_prompt_by_digest
from src.triage.qualification import (
    load_pinned_qualification,
    require_live_ollama_identity,
    require_pilot_workflow,
)
from src.triage.scenario import create_demo_workflow


class Command(BaseCommand):
    help = "Create an owned canonical V2 pilot workflow after verifying the pinned qualification."

    def add_arguments(self, parser):
        parser.add_argument("--owner", required=True, help="Existing active Django account")
        parser.add_argument(
            "--operator", required=True, help="Existing active Django staff account"
        )
        parser.add_argument("--base-url", required=True, help="Operator-allowlisted Ollama /v1 URL")

    def handle(self, *args, **options):
        if not getattr(settings, "TRIAGE_COMMERCIAL_PILOT_ENABLED", False):
            raise CommandError("Enable the commercial pilot before provisioning")
        users = get_user_model().objects
        if not users.filter(username=options["operator"], is_active=True, is_staff=True).exists():
            raise CommandError("An active staff operator is required")
        if not users.filter(username=options["owner"], is_active=True).exists():
            raise CommandError("An existing active workflow owner is required")

        from src.triage.pilot_policy import load_policy, policy_required

        try:
            qualification = load_pinned_qualification()
            prompt = pilot_prompt_by_digest(qualification.prompt_sha256)
            endpoint = validate_runtime_endpoint(options["base_url"], "ollama")
            if urlsplit(endpoint).path != "/v1":
                raise ValueError("Use the Ollama OpenAI-compatible base URL")
            if policy_required():
                policy = load_policy()
                policy.check_model(endpoint, qualification)
                policy.check_route(users.get(username=options["owner"]).pk)
            async_to_sync(require_live_ollama_identity)(endpoint, qualification)
            with transaction.atomic():
                owner = users.select_for_update().get(username=options["owner"], is_active=True)
                if not users.filter(
                    username=options["operator"], is_active=True, is_staff=True
                ).exists():
                    raise ValueError("The staff operator is no longer active")
                runtime = LLMRuntime.objects.create(
                    owner=owner,
                    name="Commercial triage pilot",
                    profile="ollama",
                    base_url=endpoint,
                    allowed_models=[qualification.model],
                    capabilities={"structured_outputs": True, "temperature": True},
                )
                workflow = create_demo_workflow(
                    owner,
                    runtime,
                    qualification.model,
                    name="Commercial · Ticket triage",
                    agent_name="Commercial · Ticket classifier",
                    schema_version=2,
                    prompt=prompt,
                )
                spec = workflow.to_spec()
                from src.agents.models import Agent

                agent = Agent.objects.get(pk=spec.nodes[0].agent_id, owner=owner)
                require_pilot_workflow(
                    spec,
                    {str(agent.pk): {"spec": agent.to_spec().model_dump(mode="json")}},
                    {str(runtime.pk): runtime.to_spec().model_dump(mode="json")},
                )
        except (
            DjangoValidationError,
            KeyError,
            TypeError,
            ValueError,
            TimeoutError,
            httpx.HTTPError,
            get_user_model().DoesNotExist,
        ):
            raise CommandError(
                "Pilot provisioning refused. Check the qualification, approved Ollama identity, "
                "owner and staff operator."
            ) from None
        self.stdout.write(
            json.dumps(
                {
                    "workflow_id": str(workflow.pk),
                    "agent_id": str(agent.pk),
                    "runtime_id": str(runtime.pk),
                    "model": qualification.model,
                    "prompt_revision": prompt.revision,
                    "prompt_sha256": prompt.sha256,
                }
            )
        )
