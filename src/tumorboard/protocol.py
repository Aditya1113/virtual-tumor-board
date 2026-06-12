"""The on-the-wire protocol for the tumor board room.

Band rooms carry chat messages with ``@mention`` routing. We layer a thin,
machine-readable protocol on top so that agents exchange *structured* context,
not just prose:

    <free-form clinical reasoning for humans to read>

    ```tumorboard:opinion
    { ...SpecialistOpinion JSON... }
    ```

The fenced block is the contract; the prose around it is the bedside manner.
``extract_block`` / ``format_block`` are the only places that know the wire
format, so changing it later touches one file.

Phase is tracked the same way — a tiny ``tumorboard:phase`` block — so any
agent (or the audit exporter) can reconstruct task state purely from the room
transcript. That "the transcript IS the audit trail" property is the whole
point of running this on Band instead of a private queue.
"""

from __future__ import annotations

import json
import re
from typing import Optional, Type, TypeVar

from pydantic import BaseModel

from tumorboard.models import (
    BoardRecommendation,
    CaseBrief,
    Phase,
    SafetyVerdict,
    SpecialistOpinion,
)

T = TypeVar("T", bound=BaseModel)

# block tag -> model
_TAGS: dict[str, Type[BaseModel]] = {
    "tumorboard:case": CaseBrief,
    "tumorboard:opinion": SpecialistOpinion,
    "tumorboard:safety": SafetyVerdict,
    "tumorboard:recommendation": BoardRecommendation,
}

_FENCE_RE = re.compile(
    r"```(?P<tag>tumorboard:[a-z]+)\s*\n(?P<body>.*?)\n```",
    re.DOTALL,
)
# Fallback: matches tumorboard:<tag> followed by a JSON object without ``` fences.
# Handles models that omit the triple-backtick wrapper.
_UNFENCED_RE = re.compile(
    r"(?:^|\n)(?P<tag>tumorboard:[a-z]+)\s*\n(?P<body>\{.*?\n\})",
    re.DOTALL,
)
_PHASE_RE = re.compile(r"```tumorboard:phase\s*\n(?P<phase>[a-z_]+)\s*\n```")


def format_block(model: BaseModel) -> str:
    """Serialize a model into its fenced wire block."""
    tag = next(t for t, cls in _TAGS.items() if isinstance(model, cls))
    payload = json.dumps(model.model_dump(mode="json"), indent=2)
    return f"```{tag}\n{payload}\n```"


def format_phase(phase: Phase) -> str:
    return f"```tumorboard:phase\n{phase.value}\n```"


def extract_block(text: str, model_cls: Type[T]) -> Optional[T]:
    """Pull the first block matching ``model_cls`` out of a message body.

    Returns ``None`` if absent or malformed — callers treat a missing block as
    "this turn was conversation, not a structured contribution."
    """
    want_tag = next(t for t, cls in _TAGS.items() if cls is model_cls)
    for m in _FENCE_RE.finditer(text):
        if m.group("tag") != want_tag:
            continue
        try:
            return model_cls.model_validate_json(m.group("body"))
        except Exception:
            return None
    # Fallback: try unfenced blocks
    for m in _UNFENCED_RE.finditer(text):
        if m.group("tag") != want_tag:
            continue
        try:
            return model_cls.model_validate_json(m.group("body"))
        except Exception:
            return None
    return None


def extract_all_opinions(text: str) -> list[SpecialistOpinion]:
    out: list[SpecialistOpinion] = []
    seen_roles: set[str] = set()
    # First pass: fenced blocks (deduplicate by role — keep first valid per role)
    for m in _FENCE_RE.finditer(text):
        if m.group("tag") != "tumorboard:opinion":
            continue
        try:
            op = SpecialistOpinion.model_validate_json(m.group("body"))
            if op.role.value not in seen_roles:
                seen_roles.add(op.role.value)
                out.append(op)
        except Exception:
            continue
    # Second pass: unfenced blocks (catch models that omit ``` fences)
    for m in _UNFENCED_RE.finditer(text):
        if m.group("tag") != "tumorboard:opinion":
            continue
        try:
            op = SpecialistOpinion.model_validate_json(m.group("body"))
            if op.role.value not in seen_roles:
                seen_roles.add(op.role.value)
                out.append(op)
        except Exception:
            continue
    return out


def extract_phase(text: str) -> Optional[Phase]:
    m = _PHASE_RE.search(text)
    if not m:
        return None
    try:
        return Phase(m.group("phase"))
    except ValueError:
        return None


def extract_latest_phase(text: str) -> Optional[Phase]:
    latest: Optional[Phase] = None
    for phase in extract_phases(text):
        latest = phase
    return latest


def extract_phases(text: str) -> list[Phase]:
    phases: list[Phase] = []
    for m in _PHASE_RE.finditer(text):
        try:
            phases.append(Phase(m.group("phase")))
        except ValueError:
            continue
    return phases
