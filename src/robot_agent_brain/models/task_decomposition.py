"""Wire contract, source coverage and execution segments for semantic decomposition."""
from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ..contracts.decomposition import SubtaskKind, TaskDecomposition

KINDS = [kind.value for kind in SubtaskKind]


def execution_segments(steps):
    """Plan adjacent robot clauses together, not as independently exported plans.

    Scene reads/edits are hard boundaries. The full robot instruction is sent
    through understanding and Atomic planning once so later operations share
    object bindings and controller runtime state.
    """
    grouped = []
    sources = []
    for step in steps:
        if grouped and step.kind == SubtaskKind.ROBOT_TASK and grouped[-1].kind == step.kind:
            sources[-1].append(step.instruction)
            grouped[-1] = grouped[-1].model_copy(update={"instruction": "；然后".join(sources[-1])})
        else:
            grouped.append(step.model_copy(deep=True))
            sources.append([step.instruction])
    return grouped, sources

class TaskDecompositionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    instruction: str = Field(min_length=1)
    original_instruction: str | None = None
    scene_context: dict[str, Any] = Field(default_factory=dict)


def task_decomposition_wire_schema(page_limit: int | None = None) -> dict[str, Any]:
    plan = {
        "type": "object",
        "additionalProperties": False,
        "required": ["steps"],
        "properties": {
            "steps": {
                "type": "array",
                "minItems": 1,
                **({"maxItems": page_limit} if page_limit is not None else {}),
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["kind", "instruction"],
                    "properties": {
                        "kind": {"type": "string", "enum": KINDS},
                        "instruction": {"type": "string", "minLength": 1},
                    },
                },
            }
        },
    }

    question = {"type": "object", "additionalProperties": False, "required": ["question"],
                "properties": {"question": {"type": "string", "minLength": 1}}}
    return {"anyOf": [plan, question]}


class DecompositionClarification(Exception):
    """The order or intended goals cannot be established from the utterance."""


# Separators may be omitted between quoted clauses. They never trigger splitting.
_separator = re.compile(r"(?:[\s，,。.;；、：:!?！？]|然后|之后|随后|接着|最后|并且|同时|并|再|先|"
                        r"\b(?:and|then|first|next|finally|after that)\b)*", re.I)
_trailing = re.compile(r"[\s，,。.;；、!?！？]*")


def source_spans(instruction, steps, cursor):
    spans = []
    for step in steps:
        start = instruction.find(step.instruction, cursor)
        if start < 0 or not _separator.fullmatch(instruction[cursor:start]):
            raise ValueError(f"decomposition_source_mismatch: offset={cursor} quote={step.instruction!r}")
        end = start + len(step.instruction)
        spans.append((start, end))
        cursor = end
    return spans


def source_complete(instruction, cursor):
    return bool(_trailing.fullmatch(instruction[cursor:]))


def parse_decomposition(value: Any) -> TaskDecomposition:
    """Wire output to the canonical contract, with no repair of the model's words."""
    if isinstance(value, list):
        value = {"steps": value}
    return TaskDecomposition.model_validate(value)

def nominal_fragment(text, catalog):
    """Identify a coordinated catalog noun phrase that lacks its own action."""
    if not catalog:
        return False
    from ..scene.colors import ALIASES, PALETTE
    words = text.casefold().strip(" ，,。.;；!")
    labels = {label.casefold() for asset in catalog.models for label in (asset.name, *asset.aliases) if label}
    colors = "|".join(map(re.escape, sorted({*ALIASES, *PALETTE}, key=len, reverse=True)))
    words = re.sub(r"^(?:(?:and|a|an|the|one|two|three|four|five|six|some|another)\b\s*|[及与和一二两三四五六七八九十个只件颗根本粒0-9]\s*)+", "", words)
    words = re.sub(r"^(?:" + colors + r"|#[0-9a-f]{6,8})(?:的|\s)*", "", words)
    return words in labels or (words.endswith("s") and words[:-1] in labels)
