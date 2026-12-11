"""Checked-in V2 prompt revisions shared by collection, demo and pilot admission."""

import hashlib
from dataclasses import dataclass
from pathlib import Path

from .evaluation import decode_json, read_regular_bytes

_PROMPT_DIRECTORY = Path(__file__).parent / "data" / "evaluation"
_PROMPT_FILES = {"legacy": "prompt.json", "revised": "prompt-revised.json"}
PILOT_PROMPT_REVISIONS = tuple(_PROMPT_FILES)


@dataclass(frozen=True, slots=True)
class PilotPrompt:
    revision: str
    system: str
    user_template: str
    sha256: str
    path: Path


def get_pilot_prompt(revision: str = "legacy") -> PilotPrompt:
    filename = _PROMPT_FILES.get(revision)
    if filename is None:
        raise ValueError("Unknown V2 prompt revision")
    path = _PROMPT_DIRECTORY / filename
    content = read_regular_bytes(path, limit=64_000)
    prompt = decode_json(content)
    if (
        not isinstance(prompt, dict)
        or prompt.keys() != {"system", "user_template"}
        or any(not isinstance(value, str) or not value.strip() for value in prompt.values())
    ):
        raise ValueError("Invalid V2 prompt definition")
    return PilotPrompt(
        revision=revision,
        system=prompt["system"],
        user_template=prompt["user_template"],
        sha256=hashlib.sha256(content).hexdigest(),
        path=path,
    )


def pilot_prompt_by_digest(digest: str) -> PilotPrompt:
    for revision in PILOT_PROMPT_REVISIONS:
        prompt = get_pilot_prompt(revision)
        if prompt.sha256 == digest:
            return prompt
    raise ValueError("Unknown V2 prompt digest")
