"""Offline, reproducible scoring; this module performs no inference or delivery.

Held-out labels are used only by the scorer and are never passed to a model.
An evaluator checks calculations, not the honesty of externally supplied labels,
model identities or operator measurements.
"""

import hashlib
import json
import os
import re
import stat
from collections import Counter
from decimal import Decimal
from pathlib import Path
from statistics import median
from typing import Literal, cast

from pydantic import Field, field_validator, model_validator

from .schemas import CATEGORIES, StrictContract, TicketClassificationV2

MAX_INPUT_BYTES = 16_000_000
MAX_TICKETS = 10_000


class EvaluationRow(StrictContract):
    ticket_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")


class EvaluationInput(EvaluationRow):
    ticket_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    thread_id: str = Field(min_length=1, max_length=128)
    language: Literal["es", "en", "ru"]
    subject: str = Field(max_length=1000)
    text: str = Field(min_length=1, max_length=20_000)


class EvaluationPrediction(EvaluationRow):
    ticket_id: str = Field(min_length=1, max_length=64)
    output: TicketClassificationV2
    attempts: int = Field(ge=1, le=100)
    prompt_tokens: int | None = Field(ge=0, le=100_000_000)
    completion_tokens: int | None = Field(ge=0, le=100_000_000)
    cost_usd: str | None = Field(default=None, max_length=64)

    @field_validator("cost_usd")
    @classmethod
    def require_finite_cost(cls, value):
        if value is not None and not re.fullmatch(r"(?:0|[1-9][0-9]{0,8})(?:\.[0-9]{1,12})?", value):
            raise ValueError("Cost must be a nonnegative finite decimal string")
        return value


class EvaluationMetadata(StrictContract):
    dataset_kind: Literal["synthetic", "customer_approved"]
    model: str = Field(min_length=1, max_length=200)
    prediction_source: Literal["model", "contract_fixture"] = "model"
    model_digest: str | None = Field(pattern=r"^(?:sha256:)?[a-f0-9]{64}$")
    prompt_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    schema_version: Literal[2]
    temperature: float = Field(ge=0, le=2)
    max_output_tokens: int = Field(ge=1, le=1_000_000)

    @model_validator(mode="after")
    def require_honest_model_identity(self):
        if self.prediction_source == "model":
            if self.model_digest is None:
                raise ValueError("Model predictions require an exact model digest")
        elif self.dataset_kind != "synthetic" or self.model_digest is not None:
            raise ValueError("A contract fixture is synthetic and has no model weight digest")
        return self


class OperatorTiming(EvaluationRow):
    ticket_id: str = Field(min_length=1, max_length=64)
    manual_seconds: float = Field(gt=0, le=86_400)
    assisted_seconds: float = Field(gt=0, le=86_400)


KEYWORDS = {
    "Facturación": (
        "factura",
        "cobro",
        "cobrado",
        "pago",
        "invoice",
        "bill",
        "charged",
        "refund",
        "счёт",
        "счет",
        "оплат",
        "списал",
    ),
    "Acceso": (
        "contraseña",
        "iniciar sesión",
        "bloqueada",
        "password",
        "log in",
        "login",
        "парол",
        "войти",
        "заблокир",
    ),
    "Soporte técnico": (
        "error",
        "fallo",
        "no funciona",
        "crash",
        "broken",
        "ошиб",
        "не работает",
        "сбой",
    ),
}


def keyword_prediction(ticket: EvaluationInput) -> str:
    text = f"{ticket.subject}\n{ticket.text}".casefold()
    matches = [
        category for category, words in KEYWORDS.items() if any(word in text for word in words)
    ]
    return matches[0] if len(matches) == 1 else "Otros"


def _reject_constant(_):
    raise ValueError("Nonfinite JSON values are not accepted")


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON keys are not accepted")
        result[key] = value
    return result


def read_regular_bytes(path, *, limit=MAX_INPUT_BYTES) -> bytes:
    path = Path(path)
    descriptor = os.open(
        path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    )
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ValueError("Evaluation input must be a bounded regular file")
        encoded = stream.read(limit + 1)
    if len(encoded) > limit:
        raise ValueError("Evaluation input exceeds the byte limit")
    return encoded


def read_json(path) -> tuple[object, str]:
    encoded = read_regular_bytes(path)
    value = json.loads(encoded, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
    return value, hashlib.sha256(encoded).hexdigest()


def _rows[T: EvaluationRow](model: type[T], values) -> list[T]:
    if not isinstance(values, list) or not 1 <= len(values) <= MAX_TICKETS:
        raise ValueError("Evaluation rows must be a bounded nonempty list")
    rows = [cast(T, model.model_validate(value)) for value in values]
    identifiers = [row.ticket_id for row in rows]
    if len(set(identifiers)) != len(identifiers):
        raise ValueError("Evaluation ticket IDs must be unique")
    return rows


def _metrics(rows, labels, categories, critical_category):
    confusion = {
        actual: {predicted: 0 for predicted in (*CATEGORIES, "handoff", "reject")}
        for actual in CATEGORIES
    }
    for row in rows:
        confusion[labels[row.ticket_id]][categories[row.ticket_id]] += 1
    per_category = {}
    for category in CATEGORIES:
        tp = confusion[category][category]
        support = sum(confusion[category].values())
        predicted = sum(values[category] for values in confusion.values())
        precision = tp / predicted if predicted else 0.0
        recall = tp / support if support else None
        f1 = 2 * tp / (support + predicted) if support + predicted else 0.0
        per_category[category] = {
            "support": support,
            "precision": precision,
            "recall": recall,
            "f1": f1,
        }
    total = len(rows)
    outcomes = Counter(categories[row.ticket_id] for row in rows)
    return {
        "count": total,
        "macro_f1": sum(value["f1"] for value in per_category.values()) / len(CATEGORIES),
        "accuracy": sum(confusion[category][category] for category in CATEGORIES) / total,
        "handoff_rate": outcomes["handoff"] / total,
        "rejection_rate": outcomes["reject"] / total,
        "critical_category": critical_category,
        "critical_recall": per_category[critical_category]["recall"],
        "critical_support": per_category[critical_category]["support"],
        "per_category": per_category,
        "confusion_matrix": confusion,
    }


def score_evaluation(
    inputs,
    labels,
    predictions,
    metadata,
    *,
    development_inputs=None,
    timings=None,
    critical_category="Facturación",
) -> dict:
    rows = _rows(EvaluationInput, inputs)
    predicted = _rows(EvaluationPrediction, predictions)
    metadata = EvaluationMetadata.model_validate(metadata)
    ids = {row.ticket_id for row in rows}
    if not isinstance(labels, dict) or set(labels) != ids or set(labels.values()) - set(CATEGORIES):
        raise ValueError("Held-out labels must cover exactly the evaluation IDs and categories")
    if {row.ticket_id for row in predicted} != ids:
        raise ValueError("Predictions must cover exactly the evaluation IDs")
    if critical_category not in CATEGORIES:
        raise ValueError("The critical category must be declared by the evaluation contract")
    if development_inputs is not None:
        development = _rows(EvaluationInput, development_inputs)
        if ids & {row.ticket_id for row in development} or {row.thread_id for row in rows} & {
            row.thread_id for row in development
        }:
            raise ValueError("Held-out tickets and threads must be disjoint from development data")
    choices = {
        row.ticket_id: row.output.category
        if row.output.outcome == "classify"
        else row.output.outcome
        for row in predicted
    }
    baseline = {row.ticket_id: keyword_prediction(row) for row in rows}
    overall = _metrics(rows, labels, choices, critical_category)
    by_language = {
        language: _metrics(
            [row for row in rows if row.language == language], labels, choices, critical_category
        )
        for language in sorted({row.language for row in rows})
    }
    attempts = sum(row.attempts for row in predicted)
    costs = [Decimal(row.cost_usd) for row in predicted if row.cost_usd is not None]
    usage = {
        "attempts": attempts,
        "retries": attempts - len(predicted),
        "prompt_tokens": sum(
            row.prompt_tokens for row in predicted if row.prompt_tokens is not None
        )
        if all(row.prompt_tokens is not None for row in predicted)
        else None,
        "completion_tokens": sum(
            row.completion_tokens for row in predicted if row.completion_tokens is not None
        )
        if all(row.completion_tokens is not None for row in predicted)
        else None,
        "unknown_token_rows": sum(
            row.prompt_tokens is None or row.completion_tokens is None for row in predicted
        ),
        "cost_usd": format(sum(costs, Decimal(0)), "f") if len(costs) == len(predicted) else None,
        "unknown_cost_rows": len(predicted) - len(costs),
        "accounting_contract": "Per-ticket totals must include every attempt and retry; values are externally supplied, not provider-attested.",
    }
    timing_result = None
    if timings is not None:
        observations = _rows(OperatorTiming, timings)
        if {row.ticket_id for row in observations} != ids:
            raise ValueError("Operator timing observations must cover exactly the evaluation IDs")
        manual = median(row.manual_seconds for row in observations)
        assisted = median(row.assisted_seconds for row in observations)
        timing_result = {
            "count": len(observations),
            "manual_median_seconds": manual,
            "assisted_median_seconds": assisted,
            "median_reduction_fraction": 1 - assisted / manual,
        }
    thresholds = {
        "macro_f1_target": 0.85,
        "macro_f1_met": overall["macro_f1"] >= 0.85,
        "critical_recall_target": 0.95,
        "critical_minimum_support": 30,
        "critical_recall_met": overall["critical_support"] >= 30
        and overall["critical_recall"] is not None
        and overall["critical_recall"] >= 0.95,
        "operator_median_reduction_target": 0.25,
        "operator_median_reduction_met": timing_result is not None
        and timing_result["median_reduction_fraction"] >= 0.25,
        "suggested_held_out_size": {"minimum": 300, "maximum": 500},
    }
    return {
        "format_version": 1,
        "scope": "offline_scoring_of_supplied_predictions",
        "metadata": metadata.model_dump(mode="json"),
        "model_identity_attested": False,
        "customer_consent_verified": False,
        "held_out_thread_check": "checked" if development_inputs is not None else "not_supplied",
        "pilot_acceptance_established": False,
        "model": {"overall": overall, "by_language": by_language},
        "baseline": {
            "version": "keyword-v1",
            "rules_sha256": hashlib.sha256(
                json.dumps(KEYWORDS, ensure_ascii=False, sort_keys=True).encode()
            ).hexdigest(),
            "overall": _metrics(rows, labels, baseline, critical_category),
        },
        "usage": usage,
        "operator_timing": timing_result,
        "illustrative_targets": thresholds,
        "limitations": [
            "Synthetic data cannot establish real-model or customer pilot quality.",
            "Thread overlap is checked only against the supplied development set.",
            "Operator time, costs and model digest are supplied observations, not independently attested.",
            "All recommendations still require the workflow's recorded human decision before any write.",
        ],
    }


def write_report(path, report):
    encoded = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False).encode() + b"\n"
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(encoded)
