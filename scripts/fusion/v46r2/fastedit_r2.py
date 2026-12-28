"""Isolated sim_truth edit revision. Reuses the V4.6 robot planner, guards, editor and atomic ledger."""

from __future__ import annotations
import math
from dataclasses import dataclass
import time

from edit46 import Binder, AXIS, RANK, Fence, objects
from paths46 import ROOT, MODEL, LABELS_EDIT, ms, read, digest
from robot_agent_brain.models.route_readout import RouteReadout
from robot_agent_brain.scene.component_access import SceneIndex
from robot_agent_brain.scene.geometry import world_bounds
from robot_agent_brain.scene.scene_graph import world_transform
from robot_agent_brain.scene.colors import instance_color_evidence
from robot_agent_brain.web.protocol import validate_web_scene
from runtime46 import Engine
from roles_r2 import extract, Abstain


class ObjectBinder(Binder):
    """A work surface is a user constraint or placement input, not a lookup key."""

    def bind(self, sc, index, role, reference=None, relation=None):
        if role.table:
            # Keep support inference for an explicit "on the table" qualifier.
            return super().bind(sc, index, role, reference, relation)
        allowed = {a.metadata_ref: a for a in self.names.options(role.name)}
        if not allowed:
            raise Abstain("unknown_catalog_sense")
        if reference is not None and relation not in AXIS:
            raise Abstain("relative_selection_not_unique")
        candidates = {}
        for obj in index.semantic_objects():
            n = obj.object_id_in_scene
            ref = index.metadata_ref(n)
            if (
                n == reference
                or ref not in allowed
                or index.metadata_type(n) != "model"
            ):
                continue
            if (
                ref == self.editor.table_metadata_ref
                or self.assets.resolve(ref, "model").is_table
            ):
                continue
            if role.color:
                evidence = instance_color_evidence(index, obj, self.assets)
                if not evidence:
                    raise Abstain("unknown_color_evidence")
                if not any(
                    value[: len(role.color)] == role.color for value in evidence[0]
                ):
                    continue
            if reference is not None:
                axis, d = AXIS[relation]
                if (
                    d
                    * (
                        world_transform(sc, n).position[axis]
                        - world_transform(sc, reference).position[axis]
                    )
                    <= 1e-5
                ):
                    continue
            candidates[n] = allowed[ref]
        if not candidates:
            raise Abstain("grounding_missing")
        if role.selection:
            if role.selection not in RANK:
                raise Abstain("selection_unresolved")
            if len(candidates) > 1:
                axis, d = RANK[role.selection]
                pairs = sorted(
                    (world_transform(sc, n).position[axis] * d, n) for n in candidates
                )
                if pairs[-1][0] - pairs[-2][0] < 1e-5:
                    raise Abstain("selection_tie")
                n = pairs[-1][1]
                return n, candidates[n]
        if len(candidates) != 1:
            raise Abstain("grounding_ambiguous")
        return next(iter(candidates.items()))


@dataclass
class NewObjectCheck:
    """Verify requested initial conditions against the preview and the outgoing patch."""

    base: Fence
    binder: ObjectBinder
    initial_state: str | None
    region: str | None
    verified: bool = False

    def __call__(self, before, after):
        self.verified = False
        self.base(before, after)
        old = objects(before) or objects(self.base.base)
        (n,) = set(objects(after)) - old.keys()
        sc = validate_web_scene(after)
        idx = SceneIndex(sc)

        def bounds(key):
            return world_bounds(
                self.binder.assets.resolve(idx.metadata_ref(key), "model"),
                world_transform(sc, key),
            )

        lo, hi = bounds(n)
        if self.initial_state:
            # Scene emptiness only: no child, supported item or overlapping
            # movable instance. Do not infer liquid levels or internal physics.
            for obj in sc.objects:
                key = obj.object_id_in_scene
                if key == n:
                    continue
                if (
                    getattr(idx.transform(key), "parent", None) == n
                    or getattr(idx.semantic(key), "support", None) == n
                ):
                    raise ValueError("occupied_initial_state")
                if idx.metadata_type(key) != "model":
                    continue
                low, high = bounds(key)
                if all(
                    min(high[a], hi[a]) - max(low[a], lo[a]) > 1e-4 for a in range(3)
                ):
                    raise ValueError("initial_state_unproven")
        if self.region:
            tbl = self.binder.editor._default_surface_id(sc, self.binder.defaults)
            left, right = bounds(tbl)
            dx, dy = ((lo[k] + hi[k] - left[k] - right[k]) / 2 for k in (0, 1))
            signed = {"left": -dx, "right": dx, "front": dy, "back": -dy, "half": 1}
            ok = (
                math.hypot(dx, dy) <= 0.002
                if self.region == "center"
                else all(signed.get(t, -1) > 1e-6 for t in self.region.split("_"))
            )
            if not ok:
                raise ValueError("placement_region_unmet")
        self.verified = True


class Revised(Engine):
    """Independent experiment entry. The dials are for factorial preflight comparisons."""

    def __init__(self, app, *, new_head=True, new_arguments=True):
        super().__init__(app)
        self.new_arguments = new_arguments
        if new_head:
            path = ROOT / "round2/training/edit.npz"
            if digest(path.read_bytes()) != read(path.with_suffix(".json"))["sha256"]:
                raise ValueError("incorrect edit readout hash")
            self.heads.edit = RouteReadout(path, MODEL, labels=LABELS_EDIT)
        if new_arguments:
            self.binder = ObjectBinder(app, self.names)

    def edit(self, text, operation, tokens, scene, trace, next_id=None):
        if not self.new_arguments:
            return super().edit(text, operation, tokens, scene, trace, next_id)
        started = time.perf_counter()
        try:
            slots = extract(operation, text, tokens, self.names, trace)
            trace["slots"] = slots.public()
        finally:
            trace["semantic_ms"] += ms(started)
        if slots.initial_state:
            target = self.binder.new(slots.target)
            # Only empty, initially placeable containers are supported. Existing
            # instances and untyped assets cannot inherit this default.
            if not (
                slots.operation == "add"
                and slots.initial_state == "empty"
                and target.can_place
                and target.category == "container"
            ):
                raise Abstain("initial_state_not_supported")
        sc, turn, fence = self.binder.compile(slots, text, scene, trace)
        if slots.initial_state or slots.region:
            fence = NewObjectCheck(
                fence, self.binder, slots.initial_state, slots.region
            )
        doc = self.binder.preview(
            sc, turn, fence, trace, next_id=next_id if scene.objects else None
        )
        if slots.initial_state:
            trace["verified_initial_state"] = slots.initial_state
        return turn, fence, doc
