"""Wire contract, source coverage and execution segments for semantic decomposition."""
from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ..contracts.decomposition import SubtaskKind, TaskDecomposition
from ..semantics.sequence_text import sequence_text

KINDS = [kind.value for kind in SubtaskKind]


def execution_segments(steps, *, starts=()):
    """Plan adjacent robot clauses together, not as independently exported plans.

    Reads, edits and explicit message boundaries are hard boundaries.
    The zero-based starts do not represent D's pagination breaks.
    The full robot instruction is sent
    through understanding and Atomic planning once so later operations share
    object bindings and controller runtime state.
    """
    grouped = []
    sources = []
    starts = set(starts)
    for pos, step in enumerate(steps):
        if pos not in starts and grouped and step.kind == SubtaskKind.ROBOT_TASK and grouped[-1].kind == step.kind:
            sources[-1].append(step.instruction)
        else:
            grouped.append(step.model_copy(deep=True))
            sources.append([step.instruction])
    for step, clauses in zip(grouped, sources):
        if len(clauses) > 1:
            step.instruction = sequence_text(clauses, segment=True)
    return grouped, sources

class TaskDecompositionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    instruction: str = Field(min_length=1)
    original_instruction: str | None = None
    scene_context: dict[str, Any] = Field(default_factory=dict)


class Clause(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    instruction: str = Field(min_length=1, strict=True)


class SplitPage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    steps: list[Clause] = Field(min_length=1)


def task_decomposition_wire_schema(page_limit: int | None = None, *, split_only=False,
                                   allow_single=False) -> dict[str, Any]:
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

    if split_only:
        item = plan["properties"]["steps"]["items"]
        del item["properties"]["kind"]
        item["required"] = ["instruction"]
    question = {"type": "object", "additionalProperties": False, "required": ["question"],
                "properties": {"question": {"type": "string", "minLength": 1}}}
    variants = [plan, question]
    if split_only and allow_single and not page_limit:
        variants.insert(0, {"type":"object", "additionalProperties": False,
                            "required":["single"], "properties":{"single":{"type":"boolean","const":True}}})
    return {"anyOf": variants}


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

_KEEP_AS_IS = re.compile(
    r"[^，,；;。]{0,42}(?:留在原(?:处|地|位|位置)|(?:保持|维持)(?:原状|原位)|(?:不变|不动)|不要动)"
    r"(?:就行|即可|就好)?|"
    r"(?:leav(?:e|ing)|keep(?:ing)?)\b[^,;.!?]{1,68}\b(?:unchanged|in place|where (?:it is|they are)|as (?:it is|they are))",
    re.I)


_ASK_FIRST = re.compile(
    r"(?:如果|若是?|要是|万一|碰到|遇到)[^。！？;；]{1,55}?(?:问我|让我选|向我确认|请我确认)[^。！？;；]{0,32}|"
    r"(?:(?:if|in case)\b[^.;?!]{1,75}?\b(?:ask|check with|confirm with) me\b"
    r"|ask me (?:first )?(?:if|when)\b)[^.;?!]{0,56}", re.I)


def isolated_constraint(text):
    """Preservation and conditional clarification modify the governing step."""
    clause = text.strip(" ，,。；;!！.")
    return bool(_KEEP_AS_IS.fullmatch(clause) or _ASK_FIRST.fullmatch(clause))


def bind_qualifiers(text, plan, spans, cursor):
    """Keep a single goal and all its conditions together, verbatim.

    This runs *after* source coverage. Never invent a governing verb or
    drop a qualifier. With several possible parents or an unfinished page
    D must supply the missing association before any routing or execution.
    """
    if not cursor and len(plan.steps) == 1:
        return plan, spans
    conditions = sum(isolated_constraint(s.instruction) for s in plan.steps)
    if not conditions:
        return plan, spans
    if not cursor and conditions == len(plan.steps) - 1 and source_complete(text, spans[-1][1]):
        single = SplitPage(steps=[Clause(instruction=text)])
        return single, source_spans(text, single.steps, 0)
    raise ValueError("keep each preservation or user-confirmation constraint WITH its governing action")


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
