"""Request-local answer handles for an existing, unresolved edit operand.

The model may *narrow* one pending role, never grant a new one. Only a
standard quoted amendment leaves this module. The original permissions,
grounding and staged write guards must still succeed.
"""

from contextlib import contextmanager
from unittest.mock import patch

from geometry_r3 import CURRENT
from roles_r3 import ColorClaim, hex_of

from robot_agent_brain.context_v3 import manifest_safety as safety
from robot_agent_brain.context_v3 import selection_evidence as evidence
from robot_agent_brain.context_v3.manifest import edits, protocol
from robot_agent_brain.context_v3.projection import resolve
from robot_agent_brain.contracts.spatial import (
    EXTREME_SPATIAL_RELATIONS,
    ResolvedSelectionRelation,
)
from robot_agent_brain.contracts.turn import BrainTurn
from robot_agent_brain.models.literal_evidence import ClauseLiterals
from robot_agent_brain.scene.colors import (
    PALETTE,
    color_name,
    color_name_of,
    instance_color_evidence,
)
from robot_agent_brain.scene.component_access import SceneIndex
from robot_agent_brain.semantics.recovery_frame import StepFields
from robot_agent_brain.web.protocol import digest

REJECT = "context_candidates_not_selected"


def _pool(view, session):
    if (
        view.fresh
        or view.blocked
        or view.state.blocked
        or view.state.owner != view.owner
        or view.state.state != "waiting_user"
        or set(view.by_alias) != {"p1"}
    ):
        return None
    p = view.by_alias["p1"]
    if (
        p.route != "scene_edit"
        or p.unresolved != "target"
        or not p.canonical
        or not p.origin
        or p.origin.goal_id != view.state.goal_id
        or p.key in view.state.retired
        or p.depends_on
        or session.scene is None
        or p.scene_digest != digest(session.scene)
        or p.catalog_revision
        != getattr(session.pipeline.asset_catalog, "revision", None)
    ):
        return None
    (row,) = view.memory["pending"]
    alias = row["roles"]["target"]
    if (
        row["id"] != "p1"
        or row.get("select") != "target"
        or alias not in view.candidates
    ):
        return None
    pointer = view.pointers[alias]
    ids = resolve(session, view.owner, pointer)
    g = p.origin.groups["target"]
    if (
        len(ids) < 2
        or tuple(g.candidate_ids) != ids
        or g.selected_ids
        or g.mode in {"layout", "all"}
        or g.requested_count not in (None, 1)
        or set(ids).intersection(g.excluded_ids)
    ):
        return None
    frame = StepFields(BrainTurn.model_validate(p.canonical))
    if (
        not frame.edit
        or frame.edit.scene_basis != "current"
        or len(frame.operations) != 1
    ):
        return None
    entity = edits._entity(frame, "target")
    if entity.all_available or entity.count != 1 or p.bindings.get(entity.entity_id):
        return None
    return alias, pointer, frame.operations[0].operation


def _describe(session, pointer):
    index = SceneIndex(session.scene)
    objects = [index.object(n) for n in pointer.ids]
    ranks = {n: [] for n in pointer.ids}
    # Reuse the same coordinate frame and tie policy as final grounding.
    for kind in sorted(EXTREME_SPATIAL_RELATIONS):
        rel = ResolvedSelectionRelation(relation=kind)
        selected = session.pipeline.grounder.relations.resolve(
            objects, [rel], session.scene
        )
        if len(selected) == 1:
            ranks[selected[0].object_id_in_scene].append(kind.value)
    rows = {}
    for i, (obj, kind) in enumerate(zip(objects, pointer.kinds, strict=True), 1):
        ev = instance_color_evidence(index, obj, session.pipeline.assets)
        colors = [color_name_of(c) or c for c in ev[0]] if ev else []
        rows[f"c{i}"] = {
            "kind": kind,
            "colors": colors,
            "positions": ranks[obj.object_id_in_scene],
        }
    return rows


def _restriction(text):
    """Validate a positive answer, without deriving an action or a new referent."""
    lit = ClauseLiterals(text)
    if (
        lit.actors
        or lit.lengths
        or lit.mentions_holding
        or lit.references.ids
        or safety.explicit_count_limits(text) - {1}
        or safety._allowed(text)
        or safety._vetoes(text)
        or safety.is_cancel(text)
        or evidence._NEGATIVE_SCOPE.search(text)
        or evidence._VETO.search(text)
        or evidence._GROUP.search(text)
    ):
        raise ValueError(REJECT)
    fields = {}
    if lit.colors:
        raw = [
            w
            for w in lit.colors
            if color_name(w) in PALETTE and w.casefold() in text.casefold()
        ]
        if len({color_name(w) for w in raw}) != 1:
            raise ValueError(REJECT)
        word = max(raw, key=len)
        fields["color"] = text[text.lower().index(word.lower()) :][: len(word)]
    ranks = [
        r.value
        for r in EXTREME_SPATIAL_RELATIONS
        if evidence.selection_attested(text, r.value)
    ]
    if ranks:
        (fields["selection"],) = ranks
    elif not evidence._attests(text.casefold().strip(" ，。,!.！"), "all"):
        # Do not silently drop a second axis or a reference frame.
        raise ValueError(REJECT)
    if not fields:
        raise ValueError(REJECT)
    signals = safety.evidence(text)
    if signals:
        axis = fields.get("selection", "").removesuffix("most")
        if (
            set(signals) != {"R"}
            or axis not in evidence._AXIS
            or safety.evidence(evidence._AXIS[axis].sub(" ", text))
        ):
            raise ValueError(REJECT)
    return fields


class Selection:
    def __init__(self, view, session, pool):
        self.view, self.session, self.pool = view, session, pool
        alias, pointer, _ = pool
        self.rows = _describe(session, pointer)
        self.ids = dict(zip(self.rows, pointer.ids, strict=True))
        self.payload = {
            "pending": "p1",
            "role": "target",
            "pool": alias,
            "members": [dict(member=k, **v) for k, v in self.rows.items()],
        }
        self.schema = protocol.closed(
            {
                "intent": protocol.choice(["choose_candidate"]),
                "member": protocol.choice(self.rows),
            },
            ("intent", "member"),
        )
        self.selected_id = None
        self.fields = {}

    def decode(self, raw):
        self.selected_id, self.fields = None, {}
        protocol.validate(raw, {"anyOf": [self.schema]})
        if _pool(self.view, self.session) != self.pool:
            raise ValueError("context_reference_stale")
        fields = _restriction(self.view.current)
        qualifiers = {color_name(fields["color"])} if "color" in fields else set()
        ranks = {fields["selection"]} if "selection" in fields else set()
        # The handle is not evidence. Independently verify all constraints on
        # the same member, including rank *before* narrowing to its colour.
        matches = [
            k
            for k, row in self.rows.items()
            if qualifiers.issubset(row["colors"]) and ranks.issubset(row["positions"])
        ]
        key = raw["member"]
        if matches != [key]:
            raise ValueError(REJECT)
        kind = self.rows[key]["kind"]
        if any(kind not in names for _, names in self.view.current_terms):
            raise ValueError(REJECT)
        ledger = CURRENT.get()
        if ledger is not None and (
            ledger.source != self.view.current
            or ledger.exclusions
            or ledger.others
            or any(
                "color" not in fields or hex_of(c.key) != hex_of(fields["color"])
                for c in ledger.colors
            )
        ):
            raise ValueError(REJECT)
        self.selected_id, self.fields = self.ids[key], fields
        return {
            "intent": "update",
            "steps": [
                {
                    "id": "p1",
                    "quote": self.view.current,
                    "edit": {"target": dict(fields)},
                }
            ],
        }

    @contextmanager
    def permissions(self):
        if self.selected_id is None:
            raise ValueError(REJECT)
        text = self.view.current
        ledger = CURRENT.get()
        if ledger is not None and ledger.colors:
            _, ptr, op = self.pool
            name = ptr.kinds[ptr.ids.index(self.selected_id)]
            claims = tuple(ColorClaim("target", name, c.key) for c in ledger.colors)
            family = "move" if op in {"translate", "move_relative"} else op
            if ledger.color_claims and (
                ledger.color_claims != claims or ledger.attributed_operation != family
            ):
                raise ValueError(REJECT)
            # Leave evidence on this turn's ledger for verify_assigned_colors
            # *after* prepare. It checks pre-edit name, ID and actual colour.
            ledger.attributed_operation, ledger.color_claims = family, claims
        if not safety.evidence(text):
            yield
            return
        # Only a spatial expression whose entire R signal is subsumed by the
        # attested axis reaches here. Preserve the original quote everywhere.
        original = safety.evidence
        axis = self.fields["selection"].removesuffix("most")

        def spatial_evidence(quote):
            if quote == text and CURRENT.get() is ledger:
                return original(evidence._AXIS[axis].sub(" ", quote))
            return original(quote)

        with patch.object(safety, "evidence", spatial_evidence):
            yield


def offer(view, session):
    """An invalid or stale pool provides no additional C+D capability."""
    try:
        pool = _pool(view, session)
        return Selection(view, session, pool) if pool else None
    except (LookupError, ValueError, TypeError, AttributeError):
        return None
