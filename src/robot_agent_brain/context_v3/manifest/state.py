"""Ledger metadata. ConversationMemory.pending_context is the sole active list.

A proposal's role bindings may be reused; its predicted position or hand state
never constitutes evidence about the physical or simulated world.
"""

from __future__ import annotations

import hashlib
import json
from typing import Literal

from pydantic import BaseModel, Field

from ..contracts import Pending, StepOrigin, TurnFact

PROTOCOL = "context_decomposition.v2"
VERSION = "sim-manifest/1"
ROUTES = ("robot_task", "scene_edit", "scene_layout", "scene_query")
ROLES = ("source", "target", "destination", "reference", "members", "exclude")
OUTPUTS = (
    "source",
    "destination",
    "target",
    "reference",
    "focus",
    "created_set",
    "members",
)

# Potential results of a step, not an assertion that an instance exists.
# These are the only roles the result recorder can publish for each route.
# A specific operation may produce fewer (e.g. a deletion has no live focus).
RESULT_ROLES = {
    "robot_task": frozenset(("source", "destination", "target", "reference", "focus")),
    "scene_edit": frozenset(("target", "focus", "reference", "created_set")),
    "scene_layout": frozenset(("members", "focus", "created_set")),
    "scene_query": frozenset(("target", "focus")),
}


def creates_members(turn):
    """A new-instance grant and the receipt for it have the same producer."""
    return bool(
        turn.scene_edit
        and any(op.operation in {"add", "replace"} for op in turn.scene_edit.operations)
        or turn.arrangement_spec
        and turn.arrangement_spec.operation == "create"
    )


def identity(*parts: str) -> str:
    """Reproducible for one accepted request and private to its owner."""
    data = json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(data).hexdigest()[:32]


class Revision(BaseModel, extra="forbid"):
    goal_id: str
    revision: int
    turn: str
    intent: str
    order: list[str]
    withdrawn: dict[str, str] = Field(default_factory=dict)
    changed: dict[str, list[str]] = Field(default_factory=dict)
    superseded: list[str] = Field(default_factory=list)
    completed: list[str] = Field(default_factory=list)


class Unresolved(BaseModel, extra="forbid"):
    """Not an instruction, and never grants permission or a binding."""

    turn: str
    text: str
    reason: str
    question: str | None = None
    candidate: dict | None = None
    conflicting: bool = False
    # An undelivered, field-only proposal. No list of executable steps is
    # checkpointed alongside pending_context.
    basis: str | None = None
    waiting_for: tuple[str, str] | None = None


class ManifestState(BaseModel, extra="forbid"):
    version: Literal["sim-manifest/1"] = VERSION
    owner: str
    goal_id: str = ""
    revision: int = 0
    revisions: list[Revision] = Field(default_factory=list)
    # Only superseded semantic revisions of still-active steps are eligible
    # for field undo. Completed and withdrawn steps never come from this map.
    undo: dict[str, list[Pending]] = Field(default_factory=dict)
    legacy_map: dict[str, str] = Field(default_factory=dict)
    blocked: str | None = None
    unresolved: Unresolved | None = None
    state: Literal[
        "empty", "waiting_user", "planned_only", "completed", "cancelled", "blocked"
    ] = "empty"

    @property
    def retired(self):
        return {
            key
            for r in self.revisions
            for key in (*r.completed, *r.withdrawn, *r.superseded)
        }

    def check(self, owner: str, active: list[Pending] | tuple[Pending, ...]):
        if self.owner != owner:
            raise ValueError("context_session_mismatch")
        visited = set()
        retired = self.retired
        for p in active:
            if not p.origin or p.origin.goal_id != self.goal_id or p.key in visited:
                raise ValueError("context_step_identity_invalid")
            if p.key in retired:
                raise ValueError("context_completed_replay")
            if not set(p.depends_on.values()).union(p.origin.after) <= visited and not (
                self.blocked == "context_legacy_proposal_unverified"
                and p.origin.migration == "needs_verification"
            ):
                raise ValueError("context_step_dependency_invalid")
            if any(
                ptr.owner != owner for ptr in (*p.roles.values(), *p.grants.values())
            ):
                raise ValueError("context_session_mismatch")
            visited.add(p.key)

    def cancel(self, turn, text, active):
        if active:
            self.revision += 1
            self.revisions.append(
                Revision(
                    goal_id=self.goal_id,
                    revision=self.revision,
                    turn=turn,
                    intent="cancel",
                    order=[],
                    withdrawn={p.key: text for p in active},
                )
            )
        self.undo.clear()
        self.unresolved = None
        # A cancellation may drop an intent, never an execution fence.
        self.state = "blocked" if self.blocked else "cancelled"

    def record(self, revision: Revision, old, active, facts: list[TurnFact]):
        if any(r.turn == revision.turn for r in self.revisions):
            raise ValueError("context_duplicate_revision")
        if revision.revision != (
            self.revision + 1 if revision.goal_id == self.goal_id else 1
        ):
            raise ValueError("context_revision_changed")
        if revision.goal_id != self.goal_id:
            self.undo.clear()
        keep = {p.key for p in active}
        self.undo = {k: v for k, v in self.undo.items() if k in keep}
        for p in old:
            if p.key in revision.changed and p.key in keep:
                self.undo.setdefault(p.key, []).append(p.model_copy(deep=True))
        revision.completed = [
            f.record.step_uid for f in facts if f.record and f.record.confirmed
        ]
        self.revisions.append(revision)
        self.revision = revision.revision
        self.goal_id = revision.goal_id
        self.unresolved = None
        self.state = (
            "blocked"
            if self.blocked
            else "completed"
            if not active
            else "planned_only"
            if len(active) == sum(bool(f.record and f.record.proposed) for f in facts)
            else "waiting_user"
        )
        self.check(self.owner, active)


def read_ledger(memory, owner):
    """Return a private migration candidate. Never write to a pre-lease session.

    A V3 aggregate has no per-step lineage. Preserve it for audit and
    clarification; one recorded command segment does not prove how each
    old clause was bound.
    """
    if memory.manifest is not None:
        state = memory.manifest.model_copy(deep=True)
        state.check(owner, memory.pending_context)
        return state, [p.model_copy(deep=True) for p in memory.pending_context]

    from ..projection import _pending_view

    state = ManifestState(owner=owner)
    legacy = [p.model_copy(deep=True) for p in _pending_view(memory)]
    if not legacy:
        if memory.recent_turns:
            state.state = (
                "completed"
                if memory.recent_turns[-1].final_outcome
                in {
                    "answered",
                    "scene_updated",
                    "robot_configured",
                    "simulation_completed",
                }
                else "waiting_user"
            )
        return state, legacy

    root = memory.goals.goal_id or (
        memory.recent_turns[-1].turn_id if memory.recent_turns else "legacy"
    )
    state.goal_id = identity(owner, "legacy", root)
    state.revision = 1
    state.legacy_map = {p.key: identity(state.goal_id, p.key) for p in legacy}
    if len(state.legacy_map) != len(legacy):
        raise ValueError("context_step_identity_invalid")
    for p in legacy:
        p.key = state.legacy_map[p.key]
        p.depends_on = {
            role: state.legacy_map.get(key, "unavailable")
            for role, key in p.depends_on.items()
        }
        unknown = (
            len(p.clauses) > 1
            or not p.route
            or bool(p.depends_on)
            or not p.canonical
            and not memory.unresolved_chain
        )
        p.origin = StepOrigin(
            goal_id=state.goal_id,
            turn=root,
            quote=p.instruction,
            span=(0, len(p.instruction)),
            migration="needs_verification" if unknown else "legacy",
        )
        if unknown:
            state.blocked = "context_legacy_proposal_unverified"
    state.state = (
        "blocked"
        if state.blocked
        else "waiting_user"
        if memory.unresolved_chain
        else "planned_only"
    )
    state.revisions.append(
        Revision(
            goal_id=state.goal_id,
            revision=1,
            turn=root,
            intent="migration",
            order=[p.key for p in legacy],
        )
    )
    return state, legacy
