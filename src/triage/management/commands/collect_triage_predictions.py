"""Collect held-out predictions from a version- and digest-pinned Ollama runtime."""

import asyncio
import os
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import httpx
from asgiref.sync import async_to_sync
from django.conf import settings
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.management.base import BaseCommand, CommandError
from pydantic import ValidationError

from src.core.privacy import minimize_ticket_input
from src.runtimes.policies import validate_runtime_endpoint
from src.triage.evaluation import (
    EvaluationInput,
    EvaluationMetadata,
    EvaluationPrediction,
    decode_json,
    evaluation_inputs,
    read_json,
    write_report,
)
from src.triage.pilot_policy import load_policy, policy_required
from src.triage.prompts import PILOT_PROMPT_REVISIONS, PilotPrompt, get_pilot_prompt
from src.triage.qualification import (
    PILOT_MODEL,
    ollama_json,
    pilot_response_format,
    require_live_ollama_identity,
)
from src.triage.scenario import TRIAGE_MAX_OUTPUT_TOKENS
from src.triage.schemas import TicketClassificationV2


def _known_tokens(usage, key):
    value = usage.get(key) if isinstance(usage, dict) else None
    return value if type(value) is int and 0 <= value <= 100_000_000 else None


def _prediction_output(choice):
    if (
        not isinstance(choice, dict)
        or not isinstance(choice.get("message"), dict)
        or not isinstance(choice.get("finish_reason"), str)
    ):
        raise ValueError("The response envelope is invalid")
    message = choice["message"]
    if choice["finish_reason"] == "stop" and not message.get("tool_calls"):
        try:
            return TicketClassificationV2.model_validate(decode_json(message["content"]))
        except (ValueError, TypeError, KeyError, RecursionError, ValidationError):
            pass
    # Invalid structured replies count against qualification without retaining
    # their contents or substituting a reject/handoff decision.
    return None


async def _collect(
    inputs: list[EvaluationInput],
    endpoint: str,
    metadata: EvaluationMetadata,
    prompt: PilotPrompt,
    *,
    timeout: int,
) -> list[dict]:
    controlled = metadata.dataset_kind == "customer_approved" and policy_required()
    if controlled:
        policy = load_policy()
        policy.check_model(endpoint, metadata)
        if metadata.inputs_sha256 != policy.inputs_sha256:
            raise ValueError("Inputs do not match approval")
    tickets = [minimize_ticket_input(row.model_dump()) for row in inputs]
    response_format = pilot_response_format()
    predictions = []
    async with httpx.AsyncClient(
        timeout=timeout,
        follow_redirects=False,
        trust_env=False,
        headers={"Accept-Encoding": "identity"},
    ) as client:
        for ticket in tickets:
            # Read only model identity metadata; never supply labels to Ollama.
            await require_live_ollama_identity(endpoint, metadata)
            if controlled:
                load_policy()  # Recheck expiry and the configured byte pin on every request.
            request = {
                "model": metadata.model,
                "stream": False,
                "temperature": metadata.temperature,
                "max_tokens": metadata.max_output_tokens,
                "response_format": response_format,
                "messages": [
                    {"role": "system", "content": prompt.system},
                    {
                        "role": "user",
                        "content": prompt.user_template.format(input=SimpleNamespace(**ticket)),
                    },
                ],
            }
            async with asyncio.timeout(timeout):
                response = await ollama_json(
                    client, endpoint + "/chat/completions", request=request
                )
            choices = response.get("choices")
            if (
                response.get("model") != metadata.model
                or not isinstance(choices, list)
                or len(choices) != 1
            ):
                raise ValueError("The response does not identify the qualified model")
            output = _prediction_output(choices[0])
            usage = response.get("usage")
            prediction = EvaluationPrediction.model_validate(
                {
                    "ticket_id": ticket["ticket_id"],
                    "output": output,
                    "failure": "invalid_model_output" if output is None else None,
                    "attempts": 1,
                    "prompt_tokens": _known_tokens(usage, "prompt_tokens"),
                    "completion_tokens": _known_tokens(usage, "completion_tokens"),
                    "cost_usd": None,
                }
            )
            predictions.append(prediction.model_dump(mode="json"))
        await require_live_ollama_identity(endpoint, metadata)
    return predictions


class Command(BaseCommand):
    help = "Collect V2 predictions from an installed Ollama model. Labels stay with the offline scorer."

    def add_arguments(self, parser):
        for name in ("base-url", "model-version", "model-digest", "inputs", "output"):
            parser.add_argument("--" + name, required=True)
        parser.add_argument(
            "--dataset-kind",
            choices=["synthetic", "public_engineering", "customer_approved"],
            default="synthetic",
        )
        parser.add_argument("--prompt-revision", choices=PILOT_PROMPT_REVISIONS, default="legacy")
        parser.add_argument("--timeout", type=int, default=90)

    def handle(self, *args, **options):
        try:
            endpoint = validate_runtime_endpoint(options["base_url"], "ollama")
            if urlsplit(endpoint).path != "/v1" or not 1 <= options["timeout"] <= 600:
                raise ValueError("The Ollama API base URL or request timeout is invalid")
            output = Path(options["output"])
            if os.path.lexists(output) or not output.parent.is_dir():
                raise ValueError("A fresh output file is required")
            values, digest = read_json(options["inputs"])
            inputs = evaluation_inputs(values)
            if len(inputs) > 500:
                raise ValueError("The collector supports up to 500 tickets")
            prompt = get_pilot_prompt(options["prompt_revision"])
            metadata = EvaluationMetadata(
                dataset_kind=options["dataset_kind"],
                model=getattr(settings, "TRIAGE_COMMERCIAL_PILOT_MODEL", PILOT_MODEL),
                model_version=options["model_version"],
                model_digest=options["model_digest"],
                inputs_sha256=digest,
                schema_version=2,
                prompt_sha256=prompt.sha256,
                temperature=0.0,
                max_output_tokens=TRIAGE_MAX_OUTPUT_TOKENS,
            )
            predictions = async_to_sync(_collect)(
                inputs, endpoint, metadata, prompt, timeout=options["timeout"]
            )
            write_report(
                output,
                {"metadata": metadata.model_dump(mode="json"), "predictions": predictions},
            )
        except (
            OSError,
            TimeoutError,
            ValueError,
            TypeError,
            KeyError,
            IndexError,
            AttributeError,
            RecursionError,
            DjangoValidationError,
            httpx.HTTPError,
        ):
            raise CommandError(
                "Prediction collection failed. Check the approved input, exact Ollama model identity, "
                "structured responses, and fresh output path."
            ) from None
        self.stdout.write(f"Collected {len(predictions)} predictions.")
