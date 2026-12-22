"""Internal contract for the single language-history boundary.

The model emits only *current* text and capabilities chosen from the
snapshot. Step numbers, provenance, pending IDs and execution routes are
assigned locally. They are never model-controlled credentials.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

PROTOCOL = "context_decomposition.v1"
Intent = Literal["new_task", "continue", "revise", "append", "follow_up", "cancel", "status", "clarify"]
ROLES = ("source", "destination", "target", "reference", "members", "exclude")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class Reference(_Strict):
    role: Literal["source", "destination", "target", "reference", "members", "exclude"]
    ref: str = Field(min_length=1)


class Step(_Strict):
    step: int = Field(ge=1)
    source_text: str = Field(min_length=1)
    instruction: str = Field(min_length=1)
    origin: Literal["current", "pending"] = "current"
    source_span: tuple[int, int] | None = None
    references: tuple[Reference, ...] = ()
    inherited_from: str | None = None


def unbound_segment(pending) -> int:
    """Width of a pending robot segment before U, not the full old plan.

    One C+D revision may replace a group even if its initial U was
    interrupted. Never consume past a data/commit boundary or a pinned
    instance. A prepared segment is already one Pending.
    """
    covered = set()
    for item in pending:
        if (
            item.route != "robot_task"
            or item.canonical
            or item.roles
            or item.bindings
            or item.grants
            or set(item.depends_on.values()) - covered
        ):
            break
        covered.add(item.key)
    return len(covered)


class Change(_Strict):
    field: str
    value: str | int | tuple[int, ...]
    quote: str = Field(min_length=1)


class Decision(_Strict):
    protocol: Literal["context_decomposition.v1"] = PROTOCOL
    intent: Intent
    steps: tuple[Step, ...] = ()
    change: Change | None = None
    question: str | None = None
    replace_scope: Literal["first", "segment"] = "first"


@dataclass(frozen=True)
class Pointer:
    """Request-local meaning of a capability, never part of the model input."""

    ids: tuple[int, ...]
    kinds: tuple[str, ...]
    scene_id: int
    owner: str
    identity: tuple[tuple, ...] = ()
    hand: str | None = None


@dataclass(frozen=True)
class Snapshot:
    """The serialized projection is frozen for pagination and validation.

    Keep local identity handles separate from the payload to make it
    impossible to leak them via asdict()/payload construction.
    """

    current: str
    memory_json: str
    stamp: str
    pointers: dict[str, Pointer] = field(default_factory=dict)
    patches: dict[str, dict[str, Any]] = field(default_factory=dict)
    pending: tuple[Pending, ...] = ()
    blocked: str | None = None
    fresh: bool = False
    # Local tombstones only. They are not grounding options for the model.
    expired: dict[str, Pointer] = field(default_factory=dict)

    @property
    def memory(self):
        import json

        return json.loads(self.memory_json)


class RoleSet(BaseModel, extra="forbid"):
    """Authorization, candidates and actual selections are independent facts."""

    mode: Literal["unspecified", "one", "exact", "all", "candidate", "layout"] = "unspecified"
    requested_count: int | None = Field(default=None, ge=1)
    declared_pool_size: int | None = Field(default=None, ge=1, exclude_if=lambda n: n is None)
    candidate_ids: list[int] = Field(default_factory=list)
    selected_ids: list[int] = Field(default_factory=list)
    excluded_ids: list[int] = Field(default_factory=list)


class SourceField(BaseModel, extra="forbid"):
    turn: str
    quote: str
    span: tuple[int, int]
    value: str | int | bool


class StepOrigin(BaseModel, extra="forbid"):
    """Stored on a single Pending. All dependencies use stable keys, never list offsets."""

    goal_id: str
    turn: str
    quote: str
    span: tuple[int, int]
    revision: int = Field(default=1, ge=1)
    fields: dict[str, SourceField] = Field(default_factory=dict)
    # Destination role -> which result on the cited producer to take.
    result_roles: dict[str, str] = Field(default_factory=dict)
    after: list[str] = Field(default_factory=list)
    groups: dict[str, RoleSet] = Field(default_factory=dict)
    # Patches not yet applied to a typed U. Retain field ownership until
    # the corresponding step runs, even if an earlier sibling fails.
    changes: dict[str, dict[str, Any]] = Field(default_factory=dict)
    migration: Literal["legacy", "needs_verification"] | None = None


class StepRecord(BaseModel, extra="forbid"):
    step_uid: str
    step_revision: int
    goal_id: str
    revision: int
    segment_id: str
    operation_ids: list[str] = Field(default_factory=list)
    command_ids: list[int | str] = Field(default_factory=list)
    command_status: dict[str, str] = Field(default_factory=dict)
    request_id: str | None = None
    proposed: bool = False
    confirmed: bool = False
    receipts: list[str] = Field(default_factory=list)
    before_digest: str | None = None
    scene_digest: str | None = None
    scene_key: tuple[int, int, int] | None = None
    affected_ids: list[int] = Field(default_factory=list)
    removed_ids: list[int] = Field(default_factory=list)
    # Persist semantic ownership even when the completed step leaves the
    # proposal. Never reconstruct provenance by scanning past utterances.
    origin: StepOrigin | None = Field(default=None, exclude_if=lambda value: value is None)
    command_operations: dict[str, str] = Field(default_factory=dict)
    dependencies: dict[str, str] = Field(default_factory=dict)
    edits: list[dict[str, str | float | int]] = Field(default_factory=list)
    groups: dict[str, RoleSet] = Field(default_factory=dict)
    motion: list[dict[str, float | str]] = Field(default_factory=list)
    error: str | None = None


class TurnFact(BaseModel, extra="forbid"):
    """Compact durable projection. Local IDs must be removed before inference."""

    instruction: str
    outcome: str
    operations: list[str] = Field(default_factory=list)
    roles: dict[str, Pointer] = Field(default_factory=dict)
    record: StepRecord | None = Field(default=None, exclude_if=lambda value: value is None)


class Pending(BaseModel, extra="forbid"):
    """An uncommitted unit. No commands, lease or prior execution handles."""

    key: str
    instruction: str
    route: str | None = None
    canonical: dict[str, Any] | None = None
    bindings: dict[str, list[int]] = Field(default_factory=dict)
    roles: dict[str, Pointer] = Field(default_factory=dict)
    scene_digest: str | None = None
    catalog_revision: str | None = None
    unresolved: str | None = None
    conditions: dict[str, str] = Field(default_factory=dict)
    prohibitions: list[str] = Field(default_factory=list)
    # Local references are frozen when their producer commits. For a
    # not-yet-run producer retain its key, never a predicted object ID.
    grants: dict[str, Pointer] = Field(default_factory=dict)
    depends_on: dict[str, str] = Field(default_factory=dict)
    clauses: list[str] = Field(default_factory=list)
    origin: StepOrigin | None = Field(default=None, exclude_if=lambda value: value is None)
