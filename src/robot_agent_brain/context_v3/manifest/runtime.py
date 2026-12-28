"""Local runtime ledger. Task ownership and logical step order never depend on segment number."""

from __future__ import annotations

from dataclasses import dataclass, field

from ...contracts.turn import BrainTurn
from ...web.protocol import digest
from ..contracts import Pending, TurnFact
from ..manifest_safety import StepAuthority
from ..projection import resolve
from ..scheduler import Segment as ClauseGroup
from .diff import Program
from .protocol import Manifest
from .state import Unresolved
from .view import View, fingerprint


@dataclass
class Segment(ClauseGroup):
    run: Run | None = field(default=None, repr=False)
    prepared: list[bool] = field(default_factory=list)
    # Operation, local-entity and command lineage use separate namespaces.
    units: dict[str, BrainTurn] = field(default_factory=dict)
    step_units: dict[str, str] | None = None
    unit_refs: dict[str, dict] = field(default_factory=dict)
    ready: bool = False
    observed: dict = field(default_factory=dict)
    lineage: dict[str, str] = field(default_factory=dict)
    names: dict[str, dict[str, str]] = field(default_factory=dict)
    step_records: dict[str, TurnFact] = field(default_factory=dict)
    execution_fence: str | None = None
    before_digest: str | None = None
    affected_ids: list[int] = field(default_factory=list)
    removed_ids: list[int] = field(default_factory=list)

    def begin(self, session):
        from .domain import begin

        return begin(self, session)

    def check_turn(self, turn):
        from .domain import check_turn

        check_turn(self, turn)


@dataclass
class Run:
    snapshot: View
    submitted_digest: str | None = None
    decision: Manifest = field(default_factory=lambda: Manifest("unparsed"))
    program: Program | None = None
    steps: list[dict] = field(default_factory=list)
    segments: list[Segment] = field(default_factory=list)
    permissions: dict[str, StepAuthority | dict] = field(default_factory=dict)
    verified: bool = False
    lease_stamp: str | None = None
    lease_digest: str | None = None
    activated: bool = False
    cancelled: bool = False
    unresolved: Unresolved | None = None
    current: Segment | None = None
    prefix: list = field(default_factory=list)
    facts: list[TurnFact] = field(default_factory=list)
    outcomes: dict = field(default_factory=dict)
    persisted: list[Pending] | None = None

    @property
    def owner(self):
        return self.snapshot.owner

    def verify(self, session, scene):
        self.verified = False
        incoming = digest(scene) if scene is not None else None
        if (
            fingerprint(session, self.owner) != self.snapshot.stamp
            or (self.submitted_digest is not None and self.submitted_digest != incoming)
            or (session.scene is not None and digest(session.scene) != incoming)
        ):
            raise ValueError("context_snapshot_changed")
        if not self.program or self.unresolved:
            raise ValueError("context_no_steps")
        for part in self.program.actions:
            for ptr in (*part.grants.values(), *part.roles.values()):
                resolve(session, self.owner, ptr)
        self.lease_stamp = fingerprint(session, self.owner, include_scene=False)
        self.lease_digest = incoming
        self.verified = True

    def activate(self, session):
        if not self.verified or self.activated:
            raise ValueError("context_lease_not_verified")
        # The first, nonempty browser snapshot may have been accepted in
        # between. No other change in memory, hands, or scene is admissible.
        if (
            self.lease_stamp != fingerprint(session, self.owner, include_scene=False)
            or session.scene is not None
            and digest(session.scene) != self.lease_digest
        ):
            self.verified = False
            raise ValueError("context_snapshot_changed")
        memory = session.conversation_memory
        if memory.manifest and (
            memory.manifest.owner != self.owner
            or memory.manifest != self.snapshot.state
        ):
            raise ValueError("context_revision_changed")
        chain = memory.unresolved_chain
        if chain:
            if self.decision.intent == "update":
                self.prefix = [
                    row.model_copy(deep=True)
                    for row in chain.step_ledger
                    if row.completed_outcome
                ]
            else:
                chain.state = type(chain.state).SUPERSEDED
                chain.latest_question = None
        self.activated = True
        for s in self.segments:
            s.prepared = [p.canonical is not None for p in s.parts]
        return [s.step for s in self.segments]

    def audit(self, part, turn):
        if part.route != turn.turn_kind and turn.status == "accepted":
            raise ValueError("context_action_conflict")
        auth = self.permissions.get(part.key)
        if not auth and not part.canonical:
            auth = dict(
                quote=part.origin.quote,
                instruction=part.instruction,
                route=part.route,
                previous="",
            )
        if auth:
            prior = self.program.prior(part.key)
            if not isinstance(auth, StepAuthority):
                # An offline replay supplies raw evidence. It has no authority
                # until it passes the same checks as a live request.
                auth = StepAuthority.authorize(self.owner, part, auth)
                self.permissions[part.key] = auth
            old = (
                BrainTurn.model_validate(prior.canonical)
                if prior and prior.canonical
                else None
            )
            auth.verify(self.owner, part, turn, old)

    def start(self, session, index):
        if not self.activated:
            raise ValueError("context_lease_not_verified")
        pos = index - 1 - len(self.prefix)
        if not 0 <= pos < len(self.segments):
            raise ValueError("context_step_identity_invalid")
        self.current = s = self.segments[pos]
        from ...semantic_context import ACTIVE
        frame = ACTIVE.get()
        if frame is not None:
            frame.begin_segment(s, len(self.segments))
        ctx = session.fusion_context
        for k in (
            "awaiting_selection",
            "ordered_clauses",
            "ordered_bindings",
            "amended_turn",
            "amendment_scope",
            "repaired_step",
            "resolved_roles",
        ):
            ctx.pop(k, None)
        turn = s.begin(session)
        ctx["resolved_roles"] = s.refs
        if len(s.clauses) > 1:
            ctx["ordered_clauses"] = s.clauses
        if turn is not None:
            ctx.update(
                amended_turn=turn,
                repaired_step=index,
                ordered_bindings=s.bindings,
                amendment_scope=(ctx.get("edits") or [{"field": "reuse"}])[0],
            )
        return turn

    def ordered(self):
        lookup = {p.key: k for k, p in self.snapshot.by_alias.items()}
        if self.program:
            lookup.update({v: k for k, v in self.program.aliases.items()})

        def items(rows):
            return [
                dict(id=lookup.get(p.key), **p.model_dump(mode="json")) for p in rows
            ]

        return dict(
            prior=items(self.snapshot.pending),
            final=items(
                self.persisted if self.persisted is not None else self.snapshot.pending
            ),
            activated=self.activated,
            removed=[dict(id=k, quote=v) for k, v in self.decision.removed.items()]
            if self.activated
            else [],
        )

    def trace(self):
        return {
            "protocol": self.decision.protocol,
            "snapshot": self.snapshot.stamp,
            "decision": self.decision.model_dump(),
            "steps": self.steps,
            "revision": self.program.revision.model_dump(mode="json")
            if self.program
            else None,
            "activated": self.activated,
            "failure": self.unresolved.reason if self.unresolved else None,
            "segments": [
                dict(
                    instructions=s.clauses,
                    route=s.step.kind.value,
                    prepared=s.prepared,
                    outcome=s.outcome,
                    execution_fence=s.execution_fence,
                    bindings=s.bindings,
                    step_uids=[p.key for p in s.parts],
                    operation_steps=s.observed.get("operations", s.lineage),
                    command_operations=s.observed.get("commands", {}),
                )
                for s in self.segments
            ],
            "records": [
                {
                    **f.record.model_dump(mode="json"),
                    "roles": {
                        k: {"ids": list(ptr.ids), "kinds": list(ptr.kinds)}
                        for k, ptr in f.roles.items()
                    },
                }
                for f in self.facts
                if f.record
            ],
        }

    def finalize(self, session, result, uncertain):
        from .effects import finalize

        finalize(self, session, result, uncertain)
