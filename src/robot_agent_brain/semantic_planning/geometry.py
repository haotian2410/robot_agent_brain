"""One extra parameter source for the existing editor, plus postconditions.

Neither locations nor target objects are chosen from words here. In particular a
world point is a singleton candidate, never a hint for a nearest-free search.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from copy import copy, deepcopy
from dataclasses import dataclass

from robot_agent_brain.scene.component_access import SceneIndex
from robot_agent_brain.scene.editor import SceneEditor
from robot_agent_brain.scene.geometry import as_world, world_bounds
from robot_agent_brain.scene.scene_graph import WorldTransform, world_transform
from robot_agent_brain.scene.scene_layout import SceneLayoutPolicy
from robot_agent_brain.web.protocol import validate_web_scene

from .binding import AXIS, objects, props
from .measurements import WorldPoint
from .selection import NewObjectCheck

CURRENT = ContextVar("edit_evidence", default=None)
EPS = 2e-6


@contextmanager
def use_ledger(ledger):
    state = CURRENT.set(ledger)
    try:
        yield ledger
    finally:
        CURRENT.reset(state)


@dataclass(frozen=True)
class ExactLayout(SceneLayoutPolicy):
    point: WorldPoint | None = None

    def surface_candidates(
        self, reference, reference_model, object_model, object_transform=None, **kw
    ):
        if not self.point:
            return super().surface_candidates(
                reference, reference_model, object_model, object_transform, **kw
            )
        if kw.get("region") or kw.get("center_only"):
            raise ValueError("position_scope_conflict")
        pose = self.on_transform(
            reference, reference_model, object_model, object_transform
        )
        a, b = world_bounds(reference_model, as_world(reference))
        pos = [
            c + pose.position[i] - (a[i] + b[i]) / 2
            for i, c in enumerate(self.point.xy)
        ]
        candidate = WorldTransform((*pos, pose.position[2]), pose.linear)
        lo, hi = world_bounds(object_model, candidate)
        for mn, mx in ((a, b), (kw.get("workspace_min"), kw.get("workspace_max"))):
            if mn is None or mx is None:
                continue
            if any(lo[k] < mn[k] - 1e-8 or hi[k] > mx[k] + 1e-8 for k in (0, 1)):
                return []
        return [candidate]


class SemanticEditor(SceneEditor):
    """Apply an explicit point to a private copy, never mutate an app's layout."""

    def edit_result(self, intent, scene, **kw):
        led = CURRENT.get()
        from .choices import require_variant
        from .evidence import ACTIVE

        ctx = ACTIVE.get()
        if ctx:
            require_variant(ctx, intent)
        result = self._result(led, intent, scene, kw)
        if led is not None:
            led.passed_plan = (intent, scene, result)
        return result

    def _result(self, led, intent, scene, kw):
        point = led.metrics.metric.point if led else None
        if not point:
            return super().edit_result(intent, scene, **kw)
        if len(intent.operations) != 1:
            raise ValueError("world_position_needs_single_operation")
        op = intent.operations[0]
        if (
            op.operation not in {"add", "move_relative"}
            or op.placement_offset
            or op.relation not in (None, "on")
        ):
            raise ValueError("world_position_operation_conflict")
        if op.reference not in (None, "table", "tabletop", "default_surface"):
            raise ValueError("world_position_requires_default_surface")
        private = copy(self)
        private.layout = ExactLayout(**vars(self.layout), point=point)
        return super(SemanticEditor, private).edit_result(intent, scene, **kw)

    def _modify(self, edit, matches, reference, scene, *, defaults=None):
        from .evidence import ACTIVE

        ctx = ACTIVE.get()
        if ctx and edit.operation == "update_properties" and "color" in edit.properties:
            idx = SceneIndex(scene)
            for item in matches:
                oid = item.object_id_in_scene
                ctx.engine.binder.colors.require(idx.metadata_ref(oid), oid)
        return super()._modify(edit, matches, reference, scene, defaults=defaults)

    def _validate_transform_bounds(self, identifier, before, candidate, defaults):
        from .support import check_footprint

        super()._validate_transform_bounds(identifier, before, candidate, defaults)
        check_footprint(self, identifier, before, candidate, defaults)


def box(binder, scene, idx, key):
    return world_bounds(
        binder.assets.resolve(idx.metadata_ref(key), "model"),
        world_transform(scene, key),
    )


def mid(bounds):
    return tuple((x + y) / 2 for x, y in zip(*bounds, strict=True))


def empty_check(binder, sc, idx, n):
    low, high = box(binder, sc, idx, n)
    for item in sc.objects:
        key = item.object_id_in_scene
        if n == key:
            continue
        if (
            getattr(idx.transform(key), "parent", None) == n
            or getattr(idx.semantic(key), "support", None) == n
        ):
            raise ValueError("has_dependents")
        if idx.metadata_type(key) == "model":
            a, b = box(binder, sc, idx, key)
            if all(min(high[k], b[k]) - max(low[k], a[k]) > 1e-4 for k in range(3)):
                raise ValueError("occupancy_uncertain")


def require_xy(a, b, issue):
    if any(abs(a[k] - b[k]) > EPS for k in (0, 1)):
        raise ValueError(issue)


def check_metric(
    binder, before, after, n, reference, metric, relation=None, delta=None
):
    sc = validate_web_scene(after)
    idx = SceneIndex(sc)
    b = box(binder, sc, idx, n)
    center = mid(b)
    if metric.point:
        require_xy(center, metric.point.xy, "requested_world_point_lost")
        return
    if delta:
        prior = validate_web_scene(before)
        orig = list(mid(box(binder, prior, SceneIndex(prior), n)))
        axis, sign = {
            "left": (0, -1),
            "right": (0, 1),
            "front": (1, 1),
            "back": (1, -1),
        }[delta]
        orig[axis] += sign * metric.measured(metric.length, "distance_m").metres
        require_xy(center, orig, "displacement_changed")
        return
    if reference is None:
        if metric.touching or metric.length:
            raise ValueError("landing_reference_lost")
        return
    a = box(binder, sc, idx, reference)
    ref = mid(a)
    gaps = [max(b[0][i] - a[1][i], a[0][i] - b[1][i]) for i in range(2)]
    if relation in AXIS:
        axis, d = AXIS[relation]
        if (center[axis] - ref[axis]) * d <= EPS:
            raise ValueError("wrong_side")
    if metric.touching and abs(max(gaps)) > EPS:
        raise ValueError("contact_lost")
    if metric.length:
        if metric.basis is None:
            raise ValueError("basis_not_explicit")
        axis, d = (
            AXIS[relation]
            if relation in AXIS
            else (max(range(2), key=lambda k: abs(center[k] - ref[k])), None)
        )
        dist = (
            abs(center[axis] - ref[axis])
            if metric.basis == "center_to_center"
            else gaps[axis]
        )
        length = metric.measured(metric.length, "placement_offset").metres
        if abs(dist - length) > EPS or abs(center[1 - axis] - ref[1 - axis]) > EPS:
            raise ValueError("specified_offset_lost")


def unchanged_except_position(before, after, n):
    old, new = objects(before), objects(after)
    if old.keys() != new.keys() or any(old[k] != new[k] for k in old if k != n):
        raise ValueError("movement_scope")
    a, b = deepcopy(old[n]), deepcopy(new[n])
    for row in (a, b):
        transform = props(row, "Transform")
        transform.pop("position")
        # The native editor can normalize an equivalent quaternion or scale.
        # Compare the resulting linear transforms instead of the encodings.
        transform.pop("quaternion_xyzw", None)
        transform.pop("scale", None)
    if a != b:
        raise ValueError("movement_non_position_property")
    p, q = (world_transform(validate_web_scene(doc), n) for doc in (before, after))
    if any(
        abs(p.linear[i][j] - q.linear[i][j]) > 1e-9 for i in range(3) for j in range(3)
    ):
        raise ValueError("movement_rotation_or_scale")


@dataclass
class GeometryCheck:
    binder: object
    base: object
    fields: object
    expected_pose: dict | None = None
    verified: bool = False

    def __call__(self, before, after):
        self.verified = False
        s = self.fields
        moved = s.operation == "move"
        if moved:
            n = self.base.target
            unchanged_except_position(before, after, n)
            pose = props(objects(after)[n], "Transform")
            if self.expected_pose is not None and self.expected_pose != pose:
                raise ValueError("movement_preview_changed")
            self.expected_pose = deepcopy(pose)
        else:
            if s.initial_state or s.region:
                NewObjectCheck(self.base, self.binder, s.initial_state, s.region)(
                    before, after
                )
            else:
                self.base(before, after)
            (n,) = (
                set(objects(after))
                - (objects(before) or objects(self.base.base)).keys()
            )
        sc = validate_web_scene(after)
        idx = SceneIndex(sc)
        table = self.binder.editor._default_surface_id(sc, self.binder.defaults)
        area = box(self.binder, sc, idx, table)
        item = box(self.binder, sc, idx, n)
        if (moved or s.metric.point) and (
            abs(item[0][2] - area[1][2])
            > self.binder.defaults.support_contact_tolerance_m + EPS
            or any(
                item[0][i] < area[0][i] - EPS or item[1][i] > area[1][i] + EPS
                for i in (0, 1)
            )
        ):
            raise ValueError("not_supported_by_table")
        if moved and s.region:
            xy = mid(item)
            org = mid(area)
            dx, dy = xy[0] - org[0], xy[1] - org[1]
            distances = {
                "left": -dx,
                "right": dx,
                "front": dy,
                "back": -dy,
                "half": 1.0,
            }
            if s.region == "center":
                require_xy(xy, org, "center_missed")
            elif not all(distances.get(axis, -1) > EPS for axis in s.region.split("_")):
                raise ValueError("placement_region_unmet")
        check_metric(
            self.binder,
            before,
            after,
            n,
            self.base.reference,
            s.metric,
            s.relation,
            s.displacement,
        )
        self.verified = True
