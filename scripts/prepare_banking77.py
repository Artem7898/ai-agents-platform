"""Build an offline public engineering benchmark, never a customer qualification set.

Copy banking_data/test.csv, banking_data/train.csv and the repository LICENSE from
the pinned revision into a private directory, preserving the original bytes. Run
python scripts/prepare_banking77.py --source-dir SOURCE --output-dir NEW_DIRECTORY
outside source control. No network, package installation, inference or model feedback.
"""

import argparse
import csv
import hashlib
import io
import json
import re
from collections import Counter
from contextlib import ExitStack
from pathlib import Path

REVISION = "57ec275d8078af65b7731c2a98be812d844a6d6b"
SOURCE = f"https://github.com/PolyAI-LDN/task-specific-datasets/tree/{REVISION}"
SOURCE_SHA256 = {
    "train.csv": "b06e26ac675513959a63135f11b94ea7786ed02da65db93a5650d8838cbc664b",
    "test.csv": "d12d6e3bc4c3103966ae786dc435913c0c563dfa328f5a3646d0e62cfeeb474d",
    "LICENSE": "7e7170e3cebf88a9f60c7b8421418323c09304da1af4d5e90f4da1dc1c8a2661",
}
INTENTS = {
    "Facturación": (
        "transaction_charged_twice",
        "card_payment_fee_charged",
        "request_refund",
        "extra_charge_on_statement",
    ),
    "Acceso": ("passcode_forgotten", "pin_blocked", "unable_to_verify_identity", "change_pin"),
    "Soporte técnico": (
        "contactless_not_working",
        "card_not_working",
        "virtual_card_not_working",
        "card_linking",
    ),
    "Otros": ("age_limit", "visa_or_mastercard", "supported_cards_and_currencies", "atm_support"),
}
CATEGORY = {intent: category for category, intents in INTENTS.items() for intent in intents}


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_source(directory: Path, name: str) -> bytes:
    path = directory / name
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Expected a regular source file: {name}")
    with path.open("rb") as stream:
        data = stream.read(1_000_001)
    if digest(data) != SOURCE_SHA256[name]:
        raise ValueError(f"Source SHA-256 mismatch: {name}")
    return data


def normalized(text: str) -> str:
    return re.sub("[^a-z]", "", text.casefold())


def candidates(data: bytes) -> list[tuple[str, str]]:
    reader = csv.DictReader(io.StringIO(data.decode("utf-8"), newline=""), strict=True)
    if reader.fieldnames != ["text", "category"]:
        raise ValueError("Unexpected Banking77 CSV header")
    result = []
    for row in reader:
        if None in row or not row["category"] or not row["text"].strip():
            raise ValueError("Malformed Banking77 row")
        result.append((row["text"].strip(), row["category"]))
    return result


def sample(rows, occurrences, quota):
    """Hash-order within each intent and across intents. IDs never encode source labels."""
    counts = Counter()
    inputs, labels = [], {}
    for text, intent in sorted(rows, key=lambda row: digest(row[0].encode())):
        if intent not in CATEGORY or counts[intent] == quota:
            continue
        key = normalized(text)
        # Reject normalized copies even in unused rows of either split. The
        # conservative character filter excludes numbers, emails and URLs.
        if (
            not key
            or occurrences[key] != 1
            or not re.fullmatch(r"[A-Za-z.,?!' -]{8,500}", text)
            or re.search(
                r"[a-z]\.[a-z]|\b(my name|i am called|contact me|i am in|i'm in|i live|my address)\b",
                text,
                re.I,
            )
        ):
            continue
        ticket = digest(("ticket:" + key).encode())[:32]
        inputs.append(
            {
                "ticket_id": ticket,
                "thread_id": digest(("thread:" + key).encode())[:32],
                "language": "en",
                "subject": "",
                "text": text,
            }
        )
        labels[ticket] = CATEGORY[intent]
        counts[intent] += 1
    if any(counts[intent] != quota for intent in CATEGORY):
        raise ValueError("Too few distinct eligible examples for one or more intents")
    return inputs, labels


def encode(data) -> bytes:
    return (json.dumps(data, sort_keys=True, ensure_ascii=False, indent=2) + "\n").encode()


def prepare(source: Path, output: Path) -> None:
    license_text = read_source(source, "LICENSE")
    evaluation = candidates(read_source(source, "test.csv"))
    train = candidates(read_source(source, "train.csv"))
    occurrences = Counter(normalized(text) for text, _ in evaluation + train)
    inputs, labels = sample(evaluation, occurrences, 20)
    development, _ = sample(train, occurrences, 5)
    for field in ("ticket_id", "thread_id"):
        if len({row[field] for row in inputs + development}) != len(inputs) + len(development):
            raise ValueError("Generated ID collision")
    artifacts = {
        "LICENSE": license_text,
        "inputs.json": encode(inputs),
        "labels.json": encode(labels),
        "development_inputs.json": encode(development),
    }
    manifest = {
        "version": 1,
        "dataset_kind": "public_engineering",
        "customer_approved": False,
        "commercial_admission": False,
        "source": "BANKING77, PolyAI-LDN/task-specific-datasets, banking_data/",
        "source_url": SOURCE,
        "source_revision": REVISION,
        "source_sha256": SOURCE_SHA256,
        "citation": (
            "Iñigo Casanueva, Tadas Temcinas, Daniela Gerz, Matthew Henderson and Ivan Vulić. "
            "Efficient Intent Detection with Dual Sentence Encoders (2020). "
            "https://arxiv.org/abs/2003.04807"
        ),
        "license": "CC BY 4.0 https://creativecommons.org/licenses/by/4.0/ (see LICENSE)",
        "changes": (
            "English subset, outer whitespace trimmed. Generated ticket and thread IDs "
            "identify individual utterances, not original conversations. Application labels "
            "derived from source intents, not independent customer annotations."
        ),
        "limitations": (
            "Engineering only. No customer approval, handoff or rejection examples. "
            "No evidence of independence from model pretraining or of pilot readiness."
        ),
        "selection": (
            "SHA-256 order of trimmed UTF-8 text after character and duplicate filtering. "
            "20 test and 5 training examples per intent. Development uses train.csv only."
        ),
        "intent_mapping": INTENTS,
        "decision_support": Counter(labels.values()),
        "language_counts": {"en": len(inputs)},
        "development_rows": len(development),
        "output_sha256": {name: digest(data) for name, data in artifacts.items()},
    }
    artifacts["manifest.json"] = encode(manifest)
    output.mkdir(mode=0o700)
    with ExitStack() as rollback:
        rollback.callback(output.rmdir)
        for name, data in artifacts.items():
            path = output / name
            with path.open("xb") as stream:
                rollback.callback(path.unlink, missing_ok=True)
                stream.write(data)
        rollback.pop_all()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    try:
        prepare(args.source_dir, args.output_dir)
    except (OSError, ValueError, csv.Error) as error:
        parser.error(str(error))
    print(args.output_dir / "manifest.json")


if __name__ == "__main__":
    main()
