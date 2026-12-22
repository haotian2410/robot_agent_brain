"""Compile a C+D decision once, before acquiring the scene lease.

One serializable Pending is the unit of semantic reuse. It cannot contain
executable Commands. Segment grouping never changes a step's provenance.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..contracts.decomposition import Subtask, SubtaskKind
from ..contracts.turn import BrainTurn
from ..scene.initial_robot import split_initial_robot
from ..semantics.sequence_text import sequence_text
from ..web.protocol import digest
from .amendments import amend
from .contracts import (
    Decision,
    Pending,
    Pointer,
    Snapshot,
    Step,
    TurnFact,
    unbound_segment,
)
from .projection import resolve, snapshot_stamp
from .reader import LOCAL


# These words describe the discarded *slots*, not the operation moving
# into a new slot. Never strip an ordinal subject (first cup, 最后一个)
# or an internal temporal modifier. The journal keeps the original text.
_SLOT_PREFIX = re.compile(
    r"^(?:先(?=把|将)|随后|然后|接着|(?:最后|再)(?=把|将)|"
    r"(?:first|last|firstly|lastly)\s*,|(?:then|afterwards|finally)\b)[,，\s]*",
    re.IGNORECASE,
)


def _reordered(text):
    return _SLOT_PREFIX.sub("", text, count=1).strip() or text


def _identity(session):
    return {
        "scene_digest": digest(session.scene) if session.scene is not None else None,
        "revision": getattr(session.pipeline.asset_catalog, "revision", None),
    }


def _patch(session, snapshot, decision, *, can_execute):
    goals = session.conversation_memory.goals
    key, value = decision.change.field, decision.change.value
    before = snapshot.pending[0] if snapshot.pending else Pending(key="last", instruction=snapshot.current)
    text = snapshot.current
    identity = _identity(session)
    bindings = {}
    clauses = list(before.clauses)
    if key == "order":
        clauses = [_reordered(goals.remaining[i - 1]) for i in value]
        turn, bindings = goals.reorderable.permute(value, sequence_text(clauses, segment=True), **identity)
    elif key == "unchanged":
        if can_execute:
            raise ValueError("context_proposal_execution_not_authorized")
        saved = goals.bound_choice
        saved.check_snapshot(**identity)
        turn = saved.turn.model_copy(deep=True)
        bindings = {name: [oid] for name, oid in saved.bindings.items()}
    elif key == "member_first":
        group = goals.shared_transfer
        bindings = group.bindings(value, session.scene, **identity)
        if not bindings:
            raise ValueError("context_member_tie")
        turn = group.turn.model_copy(deep=True)
    elif key == "spacing":
        from ..contracts.measured_length import (
            LENGTH,
            MeasuredLength,
            PlacementOffset,
            quoted_length,
        )

        pair = goals.placement
        if (
            not pair
            or not goals.confirmed
            or goals.confirmed.digest != identity["scene_digest"]
            or pair.catalog_revision != identity["revision"]
        ):
            raise ValueError("failure_context_candidate_snapshot_changed")
        (phrase,) = [m.group() for m in LENGTH.finditer(text)]
        length, unit = quoted_length(phrase)
        offset = PlacementOffset(
            basis=value,
            measurement=MeasuredLength(
                operation_id="op-1",
                clause=text,
                field="placement_offset",
                phrase=phrase,
                value=float(length),
                unit=unit,
            ),
        )
        turn = pair.with_spacing(text, offset)
    else:
        turn, bindings = amend(session, before, decision, text)
    result = before.model_copy(deep=True)
    result.instruction = turn.instruction
    result.clauses = clauses
    result.route = turn.turn_kind.value
    result.canonical = turn.model_dump(mode="json")
    result.bindings = bindings
    result.catalog_revision = identity["revision"]
    result.scene_digest = identity["scene_digest"]
    result.conditions[key] = str(value)
    result.unresolved = None
    result.grants = {}
    result.depends_on = {}
    return result


@dataclass
class Segment:
    parts: list[Pending]
    index: int = 0
    before: set[int] = field(default_factory=set)
    refs: dict[str, Pointer] = field(default_factory=dict)
    turn: BrainTurn | None = None
    bindings: dict[str, list[int]] = field(default_factory=dict)
    roles: dict[str, Pointer] = field(default_factory=dict)
    outcome: str | None = None

    def check_turn(self, turn):
        """An omitted step cannot reappear implicitly in the domain answer."""
        if turn.scene_edit:
            from .edit_authority import check_effects

            check_effects(turn, self.step.instruction)
        denied = {a for p in self.parts for a in p.prohibitions}
        if (
            denied
            and turn.status == "accepted"
            and (
                not turn.task_intent
                or any(op.task_type.value in denied for op in turn.task_intent.operations)
            )
        ):
            raise ValueError("context_negation_dropped")
        self.turn = turn.model_copy(deep=True)

    @property
    def clauses(self):
        return [c for p in self.parts for c in (p.clauses or [p.instruction])]

    @property
    def step(self):
        items = [p.instruction for p in self.parts]
        return Subtask(
            kind=self.parts[0].route,
            instruction=items[0] if len(items) == 1 else sequence_text(items, segment=True),
        )

    def _resolve(self, part, session, owner, outcomes):
        refs = dict(part.grants)
        for role, key in part.depends_on.items():
            if key not in outcomes:
                raise ValueError("context_step_result_unavailable")
            refs[role] = outcomes[key]
        for pointer in refs.values():
            resolve(session, owner, pointer)
        return refs

    def begin(self, session, owner, outcomes):
        self.before = {o.object_id_in_scene for o in session.scene.objects} if session.scene else set()
        self.outcome = None
        self.roles = {}
        self.bindings = {}
        self.turn = None
        # One U per ordinary contiguous robot segment. In-segment dependencies
        # are expressed by the same TaskIntent's roles, not a predicted scene.
        internal = {p.key for p in self.parts}
        reusable = any(p.canonical for p in self.parts)
        if not reusable:
            external = {}
            for part in self.parts:
                links = {k: v for k, v in part.depends_on.items() if v not in internal}
                granted = self._resolve(
                    part.model_copy(update={"depends_on": links}), session, owner, outcomes
                )
                if any(key in external and external[key] != ptr for key, ptr in granted.items()):
                    raise ValueError("context_duplicate_role")
                external.update(granted)
            self.refs = external
            return None
        pairs = []
        for part in self.parts:
            refs = self._resolve(part, session, owner, outcomes)
            if part.canonical:
                stamp = _identity(session)
                if (
                    not part.scene_digest
                    or stamp["scene_digest"] != part.scene_digest
                    or not part.catalog_revision
                    or stamp["revision"] != part.catalog_revision
                ):
                    raise ValueError("failure_context_candidate_snapshot_changed")
                turn = BrainTurn.model_validate(part.canonical)
                if turn.instruction != part.instruction or turn.turn_kind != part.route:
                    raise ValueError("context_step_mismatch")
                for ptr in part.roles.values():
                    resolve(session, owner, ptr)
            else:
                turn = session.pipeline.understand_turn(
                    part.instruction, scene=session.scene, step_kind=part.route, resolved_roles=refs
                )
                if turn.status != "accepted":
                    raise ValueError("context_segment_incomplete")
            pairs.append((turn, part.bindings))
        if len(pairs) == 1:
            self.turn, self.bindings = pairs[0]
        else:
            from .sequence import combine

            self.turn, self.bindings = combine(pairs, self.step.instruction)
        return self.turn


@dataclass
class Run:
    owner: str
    snapshot: Snapshot
    decision: Decision
    segments: list[Segment] = field(default_factory=list)
    prefix: list = field(default_factory=list)
    facts: list[TurnFact] = field(default_factory=list)
    outcomes: dict[str, Pointer] = field(default_factory=dict)
    current: Segment | None = None
    verified: bool = False
    steps: list[Step] = field(default_factory=list)
    submitted_digest: str | None = None

    def verify(self, session, scene):
        self.verified = False
        incoming = digest(scene) if scene is not None else None
        if (
            snapshot_stamp(session, self.owner) != self.snapshot.stamp
            or (self.submitted_digest is not None and self.submitted_digest != incoming)
            or (session.scene is not None and digest(session.scene) != incoming)
        ):
            raise ValueError("context_snapshot_changed")
        for ptr in (p for s in self.segments for part in s.parts for p in part.grants.values()):
            resolve(session, self.owner, ptr)
        self.verified = True

    def activate(self, session):
        if not self.verified:
            raise ValueError("context_lease_not_verified")
        memory = session.conversation_memory
        chain = memory.unresolved_chain
        if self.decision.intent == "new_task":
            if chain is not None:
                chain.state = type(chain.state).SUPERSEDED
                chain.latest_question = None
            memory.pending_context = []
        elif chain is not None and self.decision.intent in {"continue", "revise", "append"}:
            self.prefix = [row.model_copy(deep=True) for row in chain.step_ledger if row.completed_outcome]
        return [s.step for s in self.segments]

    def start(self, session, index):
        if not self.verified:
            raise ValueError("context_lease_not_verified")
        self.current = self.segments[index - 1 - len(self.prefix)]
        turn = self.current.begin(session, self.owner, self.outcomes)
        ctx = session.fusion_context
        ctx.pop("awaiting_selection", None)
        ctx["resolved_roles"] = self.current.refs
        ctx.pop("ordered_clauses", None)
        if len(self.current.clauses) > 1:
            ctx["ordered_clauses"] = self.current.clauses
        if turn is not None:
            ctx.update(
                amended_turn=turn,
                repaired_step=index,
                ordered_bindings=self.current.bindings,
                amendment_scope=(ctx.get("edits") or [{"field": "reuse"}])[0],
            )
        return turn

    def trace(self):
        return {
            "protocol": self.decision.protocol,
            "snapshot": self.snapshot.stamp,
            "decision": self.decision.model_dump(mode="json", exclude_none=True),
            "steps": [st.model_dump(mode="json", exclude_none=True) for st in self.steps],
            "segments": [
                {
                    "instructions": s.clauses,
                    "route": s.step.kind.value,
                    "prepared": [bool(p.canonical) for p in s.parts],
                    "outcome": s.outcome,
                    "bindings": s.bindings,
                }
                for s in self.segments
            ],
        }


def compile_run(session, run, provider, *, can_execute=False):
    """Amend only the first incomplete step. All other accepted work is owned by the ledger."""
    snapshot, decision = run.snapshot, run.decision
    pending = [p.model_copy(deep=True) for p in snapshot.pending]
    current = []
    inherited_vetoes = []
    keys = {s.step: f"current-{s.step}" for s in decision.steps}
    if decision.change and decision.change.field == "withdraw_last":
        from .amendments import withdrawal

        veto = withdrawal(pending, snapshot.current)
        if not veto or veto != decision.change.value:
            raise ValueError("context_negation_dropped")
        if len(pending) == 1:
            (item,) = pending
            turn = BrainTurn.model_validate(item.canonical)
            item.clauses.pop()
            item.instruction = sequence_text(item.clauses, segment=True)
            turn.instruction = turn.task_intent.instruction = item.instruction
            turn.task_intent.operations.pop()
            item.canonical = BrainTurn.model_validate(turn.model_dump(mode="json")).model_dump(mode="json")
        else:
            pending.pop()
        for item in pending:
            if veto not in item.prohibitions:
                item.prohibitions.append(veto)
    elif decision.change and decision.change.field == "step_order":
        width = unbound_segment(pending)
        seq = decision.change.value
        if (
            width < 2
            or not isinstance(seq, tuple)
            or sorted(seq) != list(range(1, width + 1))
            or any(p.depends_on for p in pending[:width])
        ):
            raise ValueError("context_step_order_invalid")
        pending[:width] = [pending[n - 1] for n in seq]
        for item in pending[:width]:
            item.instruction = _reordered(item.instruction)
            item.clauses = [_reordered(s) for s in item.clauses]
    elif decision.change:
        pending[:1] = [_patch(session, snapshot, decision, can_execute=can_execute)]
    elif decision.intent == "append":
        pass
    elif decision.intent in {"continue", "revise"}:
        if pending and decision.steps:
            # Replacing the first outstanding step also redirects the
            # following steps' *symbolic* dependencies. They must never be
            # frozen to the object predicted by an unexecuted proposal.
            keys[decision.steps[0].step] = pending[0].key
        # The complete revised operation segment is one unit. Do not
        # append an obsolete tail after the model has already included it.
        width = unbound_segment(pending) if decision.replace_scope == "segment" else 1
        if decision.replace_scope == "segment" and (decision.intent != "revise" or width < 2):
            raise ValueError("context_revision_scope_invalid")
        if width > 1:
            consumed = {p.key for p in pending[:width]}
            if any(consumed & set(p.depends_on.values()) for p in pending[width:]):
                raise ValueError("context_step_result_unavailable")
        # Rewording a pending request must not silently re-enable an
        # explicitly withdrawn skill. A fresh independent goal is separate.
        inherited_vetoes = sorted({a for p in pending[:width] for a in p.prohibitions})
        pending = pending[width:]
    else:
        pending = []
    for s in decision.steps:
        part = Pending(key=keys[s.step], instruction=s.instruction)
        for grant in s.references:
            match = LOCAL.fullmatch(grant.ref)
            if match:
                part.depends_on[grant.role] = keys[int(match[1])]
            else:
                part.grants[grant.role] = snapshot.pointers[grant.ref]
        current.append(part)
    retained = [
        Step(step=i, origin="pending", source_text=p.key, instruction=p.instruction, inherited_from=p.key)
        for i, p in enumerate(pending, 1)
    ]
    prepend = decision.intent == "append" or decision.change
    order = pending + current if prepend else current + pending
    provenance = retained + list(decision.steps) if prepend else list(decision.steps) + retained
    run.steps = [s.model_copy(update={"step": i}) for i, s in enumerate(provenance, 1)]
    unknown = [p for p in order if p.route is None]
    if not order:
        raise ValueError("context_no_steps")
    if unknown:
        try:
            routes = provider.decide_routes([split_initial_robot(p.instruction)[1] for p in unknown])
        finally:
            calls = getattr(getattr(provider, "fusion_router", None), "calls", None)
            pages = getattr(provider, "last_decomposition_pages", None)
            if pages and calls:
                pages[-1]["decisions"] = list(calls)
        if len(routes) != len(unknown):
            raise ValueError("router_result_incomplete")
        for p, route in zip(unknown, routes):
            p.route = SubtaskKind(route).value
    for p in current:
        if p.route == "robot_task":
            p.prohibitions = list(inherited_vetoes)
    from .authority import validate_scope, verify_operand_evidence

    validate_scope(snapshot, decision, current, pending)
    for step, part in zip(decision.steps, current, strict=True):
        if part.route == "robot_task" or snapshot.expired:
            verify_operand_evidence(session, snapshot, step)
    for part in order:
        if part.route == "robot_task" and run.segments and run.segments[-1].step.kind == "robot_task":
            run.segments[-1].parts.append(part)
        else:
            run.segments.append(Segment([part], index=len(run.segments) + 1))
    return run
