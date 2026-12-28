"""Bind one parsed edit to immutable evidence. Preview and fence the exact write set."""

from __future__ import annotations

import copy
import time
from dataclasses import dataclass

from robot_agent_brain.context_v3.edit_authority import check_effects
from robot_agent_brain.contracts.turn import BrainTurn, SceneEditPlan
from robot_agent_brain.scene.colors import instance_color_evidence
from robot_agent_brain.scene.component_access import SceneIndex
from robot_agent_brain.scene.scene_graph import world_transform
from robot_agent_brain.scene.scene_manager import SceneManager
from robot_agent_brain.web.protocol import validate_web_scene

from .capabilities import ColorPolicy
from .parser import Abstain
from .util import ms

RANK = {
    "leftmost": (0, -1),
    "rightmost": (0, 1),
    "frontmost": (1, 1),
    "backmost": (1, -1),
}
AXIS = {"left_of": (0, -1), "right_of": (0, 1), "front_of": (1, 1), "behind": (1, -1)}


class MultipleMatches(Abstain):
    """A complete selector matched more than one current scene instance."""

    def __init__(self, matches):
        super().__init__("grounding_ambiguous")
        self.matches = matches


def objects(doc):
    return {r["object_id_in_scene"]: r for r in doc["objects"]}


def props(row, kind):
    return next(
        (c["properties"] for c in row["components"] if c["component_type"] == kind), {}
    )


def unpainted(row):
    r = copy.deepcopy(row)
    props(r, "MeshRenderer").pop("forceOverrideColor", None)
    r["components"] = [
        c
        for c in r["components"]
        if c["component_type"] != "MeshRenderer" or c["properties"]
    ]
    return r


@dataclass
class Fence:
    """Check the actual outgoing world *before* the temporary Gateway accepts a write."""

    base: dict
    operation: str
    asset: str
    target: int | None
    color: str | None
    reference: int | None
    placement: str | None
    expected_pose: dict | None = None
    verified: bool = False

    def __call__(self, before, after):
        old = objects(before) or objects(self.base)
        new = objects(after)
        added = set(new) - set(old)
        removed = set(old) - set(new)
        changed = {n for n in old.keys() & new.keys() if old[n] != new[n]}
        op = self.operation
        if len(added) != int(op == "add") or removed != (
            {self.target} if op == "remove" else set()
        ):
            raise ValueError("scope_membership")
        if changed - ({self.target} if op == "update_properties" else set()):
            raise ValueError("scope_neighbor")
        if op == "remove":
            if props(old[self.target], "MetadataRef").get("path") != self.asset:
                raise ValueError("stale_remove")
        else:
            n = next(iter(added)) if added else self.target
            row = new[n]
            if props(row, "MetadataRef").get("path") != self.asset:
                raise ValueError("scope_asset")
            if (
                self.color
                and props(row, "MeshRenderer").get("forceOverrideColor") != self.color
            ):
                raise ValueError("scope_color")
            if op == "update_properties" and unpainted(old[n]) != unpainted(row):
                raise ValueError("scope_change")
            if op == "add":
                pose = props(row, "Transform")
                if self.expected_pose is not None and pose != self.expected_pose:
                    raise ValueError("placement_changed")
                self.expected_pose = copy.deepcopy(pose)
                if self.placement in AXIS:
                    i, d = AXIS[self.placement]
                    sc = validate_web_scene(after)
                    if (
                        world_transform(sc, n).position[i]
                        - world_transform(sc, self.reference).position[i]
                    ) * d <= 0:
                        raise ValueError("scope_relation")
        self.verified = True


class Binder:
    def __init__(self, app, names):
        self.app = app
        self.names = names
        self.editor = app.pipeline.scene_editor
        self.assets = self.editor.assets
        self.defaults = app.defaults
        self.table = app.bootstrapper.template_scene
        self.colors = ColorPolicy(app.config.asset_library_root)

    def new(self, role):
        options = self.names.options(role.name, creating=True)
        eligible = [
            x for x in options if x.selectable_for_add and x.asset_type == "model"
        ]
        if len(eligible) != 1:
            defaults = self.editor.default_scene_edit_assets
            eligible = [x for x in eligible if defaults.get(x.name) == x.metadata_ref]
        if len(eligible) != 1:
            raise Abstain(
                "no_default_asset" if options else "add_requires_catalog_name"
            )
        return eligible[0]

    def table_support(self, sc, index, item):
        key = item.object_id_in_scene
        table = self.editor._default_surface_id(sc, self.defaults)
        return (
            getattr(index.semantic(key), "support", None) == table
            or self.editor._facts(self.defaults).infer_support(item, sc) == table
        )

    def candidates(self, sc, index, role, reference=None, relation=None):
        """Filter the whole set before deciding uniqueness.

        Match the normal selection policy. An untagged sibling supplies no
        positive colour evidence. Never let it mask a verified instance, or
        allow a request with no verified match to select an unknown one.
        """
        allowed = {asset.metadata_ref: asset for asset in self.names.options(role.name)}
        if not allowed:
            raise Abstain("unknown_catalog_sense")
        if relation is not None and relation not in AXIS:
            raise Abstain("relative_selection_not_unique")
        matches = {}
        unknown_color = False
        for obj in index.semantic_objects():
            n = obj.object_id_in_scene
            ref = index.metadata_ref(n)
            if (
                n == reference
                or ref not in allowed
                or index.metadata_type(n) != "model"
                or ref == self.editor.table_metadata_ref
                or self.assets.resolve(ref, "model").is_table
            ):
                continue
            if role.table and not self.table_support(sc, index, obj):
                continue
            if relation is not None:
                axis, sign = AXIS[relation]
                delta = (
                    world_transform(sc, n).position[axis]
                    - world_transform(sc, reference).position[axis]
                )
                if sign * delta <= 1e-5:
                    continue
            if role.color:
                evidence = instance_color_evidence(index, obj, self.assets)
                if not evidence:
                    unknown_color = True
                    continue
                if not any(
                    value[: len(role.color)] == role.color for value in evidence[0]
                ):
                    continue
            matches[n] = allowed[ref]
        if not matches:
            raise Abstain(
                "unknown_color_evidence" if unknown_color else "grounding_missing"
            )
        return matches

    def bind(self, sc, index, role, reference=None, relation=None):
        if reference is not None and relation not in AXIS:
            raise Abstain("relative_selection_not_unique")
        matches = self.candidates(sc, index, role, reference, relation)
        if role.selection:
            if role.selection not in RANK:
                raise Abstain("selection_unresolved")
            if len(matches) > 1:
                i, d = RANK[role.selection]
                ranks = sorted(
                    (world_transform(sc, n).position[i] * d, n) for n in matches
                )
                if ranks[-1][0] - ranks[-2][0] < 1e-5:
                    raise Abstain("selection_tie")
                n = ranks[-1][1]
                return n, matches[n]
        if len(matches) != 1:
            raise MultipleMatches(matches)
        return next(iter(matches.items()))

    def compile(self, slots, text, scene, trace):
        t = time.perf_counter()
        op = slots.operation
        sc = scene if scene is not None and scene.objects else self.table
        if sc is None:
            raise Abstain("platform_required")
        index = SceneIndex(sc)
        ref = None

        def entity(name, asset, n=None):
            return {
                "entity_id": name,
                "category": "object",
                "semantic_name": asset.name,
                "scene_object_ids": [n] if n is not None else [],
            }

        entities = []
        choices = []
        target = None
        meta = {"operation_id": "op-1", "operation": op, "target": "focus"}
        if slots.reference:
            ref, anchor = self.bind(sc, index, slots.reference)
            if op == "add":
                entities.append(entity("anchor", anchor, ref))
        color = slots.paint
        if op == "add":
            asset = self.new(slots.target)
            color = slots.target.color
            choices.append({"entity_id": "focus", "asset_key": asset.asset_key})
            meta["placement_goal"] = {
                "reference": "anchor" if ref is not None else "table",
                "relation": slots.relation,
                "region": slots.region,
            }
        else:
            target, asset = self.bind(sc, index, slots.target, ref, slots.relation)
        entities.insert(0, entity("focus", asset, target))
        if color:
            trace["recolorable"] = self.colors.capability(asset.metadata_ref)
            trace.update(
                binding_ms=ms(t),
                binding={
                    "asset": asset.metadata_ref,
                    "target": target,
                    "reference": ref,
                },
            )
            self.colors.require(asset.metadata_ref, target)
            meta["properties"] = {"color": color}
        plan = SceneEditPlan(
            entities=entities, operations=[meta], asset_choices=choices
        )
        turn = BrainTurn(
            protocol_version="task_understanding.v3.1",
            status="accepted",
            turn_kind="scene_edit",
            instruction=text,
            asset_catalog_revision=self.names.revision,
            scene_edit=plan,
        )
        check_effects(turn, text)
        trace.update(
            binding_ms=ms(t),
            binding={"asset": asset.metadata_ref, "target": target, "reference": ref},
            plan=plan.model_dump(mode="json", exclude_none=True),
        )
        return (
            sc,
            turn,
            Fence(
                sc.raw_document(),
                op,
                asset.metadata_ref,
                target,
                color,
                ref,
                slots.relation,
            ),
        )

    def preview(self, sc, turn, fence, trace, *, next_id=None):
        t = time.perf_counter()
        try:
            options = {"next_scene_object_id": next_id} if next_id else {}
            res = self.editor.edit_result(
                turn.scene_edit, sc, defaults=self.defaults, **options
            )
            after = SceneManager(sc, **options).apply_patch(res.patch).raw_document()
            fence(sc.raw_document(), after)
            trace.update(
                added=res.created_object_ids,
                removed=res.deleted_object_ids,
                focus=res.focus_object_ids,
                assumptions=res.assumptions,
            )
            fence.verified = False
            return after
        finally:
            trace["preview_ms"] = ms(t)
