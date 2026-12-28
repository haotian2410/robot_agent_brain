from __future__ import annotations
from ..perf_trace import timed
import math
from pydantic import BaseModel, ConfigDict, Field
from ..contracts.scene import SceneConfig, SceneId
from .component_access import SceneIndex, measured_open
from .scene_graph import world_transform
from ..contracts.turn import SceneQueryIntent
from ..contracts.task_intent import TaskIntent
from ..grounding.semantic_entity_selector import SemanticEntitySelector
from ..contracts.spatial import ResolvedSelectionRelation
from ..grounding.scene_relation_resolver import SceneRelationResolver
from ..asset_name_normalization import canonical_name
from .geometry import world_bounds
from .colors import ALIASES, color_name_of, instance_color_evidence


def _object_state(index, obj, assets):
    """Facts only. A declared joint range is not a measurement."""
    oid = obj.object_id_in_scene
    semantics = index.semantic(oid)
    state = {"support": semantics.support if semantics else None}
    colors = instance_color_evidence(index, obj, assets)
    if colors:
        values, exact = colors
        state["colors"] = [color_name_of(color) or color for color in values]
        state["color_source"] = "instance_override" if exact else "asset_tags"
        if exact:
            state["color_hex"] = values[0]
    component = index.component(oid, "RobotDriver")
    if component and component.properties.get("role") == "passive":
        from ..contracts.scene import ordered_joint_names
        names = ordered_joint_names(component.properties.get("joint_sequence", []))
        if names:
            measured = component.properties.get("now_joint_positions_rad") or {}
            limits = component.properties.get("joint_limits") or {}
            state["joints"] = {name: {"current": measured.get(name), "limits": limits.get(name)}
                               for name in names}
    return state


def state_reply(query, *, english=False):
    translated = {name: key for key, name in ALIASES.items() if key.endswith("色")}
    rows = []
    for oid, state in query.states.items():
        colors = state.get("colors", [])
        facts = []
        if dimensions := state.get("world_extent_m"):
            label = "World bounds (X × Y × Z)" if english else "世界坐标包围盒尺寸（X × Y × Z）"
            facts.append(label + " " + " × ".join(f"{n * 100:.4g}" for n in dimensions) + " cm")
        elif "world_extent_m" in state:
            facts.append("Size unavailable" if english else "缺少尺寸证据")
        if colors:
            values = colors if english else [translated.get(c, c) for c in colors]
            facts.append(("Color " if english else "颜色为") + " / ".join(values))
        elif not state.get("joints"):
            facts.append("Color unknown" if english else "没有已声明的颜色")
        for name, joint in state.get("joints", {}).items():
            value, bounds = joint["current"], joint["limits"]
            if value is None:
                facts.append(name + (" has no reading" if english else " 缺少实测值，无法确定开合"))
                continue
            detail = f"{name} = {value:.4g}"
            if bounds and len(bounds) == 2 and bounds[1] > bounds[0]:
                detail += f" [{bounds[0]:.4g}, {bounds[1]:.4g}]"
                opened = measured_open(value, bounds)
                if opened is True:
                    detail += " (open)" if english else "（已开启）"
                elif opened is False:
                    detail += " (closed)" if english else "（已关闭）"
            facts.append(detail)
        if state.get("support") is not None:
            facts.append(("support #" if english else "支撑对象 #") + str(state["support"]))
        rows.append(f"{query.names.get(oid, '')} (#{oid}) " + (", " if english else "，").join(facts))
    return "\n".join(rows) or ("No matching objects." if english else "没有匹配对象。")

def position_reply(query, *, english=False):
    zh = {"left":"左侧", "right":"右侧", "front":"前侧", "back":"后侧", "center":"中间"}
    rows = []
    for oid, xyz in query.positions.items():
        name = query.names.get(oid) or ("Object" if english else "物体")
        regions = query.table_regions.get(oid, ())
        location = ""
        if regions:
            location = ("on the " + " ".join(regions) + " of the table, " if english
                        else "位于桌面" + "、".join(zh[side] for side in regions) + "，")
        if query.reference_object_id is not None and query.reference_position is not None:
            ref = query.reference_object_id
            ref_name = query.names.get(ref, "") + f" (#{ref})"
            sides = [labels[int(delta > 0)] for axis, labels in
                     enumerate((("left", "right"), ("back", "front")))
                     if abs(delta := xyz[axis] - query.reference_position[axis]) > 1e-5]
            if english:
                relation = " and ".join({"left": "left of", "right": "right of", "front": "in front of",
                                         "back": "behind"}[side] for side in sides) or "aligned horizontally with"
                location = f"is {relation} {ref_name}, "
            else:
                relation = "、".join(zh[side] for side in sides) or "相同水平位置"
                location = f"位于{ref_name}的{relation}，"
            dz = xyz[2] - query.reference_position[2]
            if abs(dz) > 1e-5:
                location += (f"{abs(dz):.4g} m {'higher' if dz > 0 else 'lower'}, " if english
                             else f"位置比它{'高' if dz > 0 else '低'} {abs(dz):.4g} 米，")
            else:
                location += "at the same height, " if english else "两者位置等高，"
        coordinates = ", ".join(f"{v:.4g}" for v in xyz)
        rows.append(f"{name} (#{oid}) {location}(X, Y, Z) = ({coordinates}) m")
    return "\n".join(rows) or ("No matching objects." if english else "没有符合条件的物体。")


class SceneQueryResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query_type: str
    count: int | None = None
    exists: bool | None = None
    object_ids: list[SceneId] = Field(default_factory=list)
    # JSON object keys are strings on the wire; values retain numeric IDs.
    positions: dict[int, tuple[float, float, float]] = Field(default_factory=dict)
    table_regions: dict[int, list[str]] = Field(default_factory=dict)
    states: dict[int, dict] = Field(default_factory=dict)
    names: dict[int, str] = Field(default_factory=dict)
    distances_m: dict[int, float] = Field(default_factory=dict)
    reference_object_id: SceneId | None = None
    reference_position: tuple[float, float, float] | None = None
    relation_holds: bool | None = None
    reply: str | None = None
    evidence_source: str = "scene"
    near_distance_m: float | None = None

class SceneQueryEngine:
    def __init__(self, *, aliases=None, category_aliases=None, assets=None, near_distance_m=.2,
                 include_extents=False):
        self.assets = assets
        self.aliases = aliases or {}
        self.category_aliases = category_aliases or {}
        self.near_distance_m = near_distance_m
        self.include_extents = include_extents

    @timed("scene.query", component="brain.scene")
    def query(self, intent: SceneQueryIntent, scene: SceneConfig, dialogue=None) -> SceneQueryResult:
        if scene is None:
            raise ValueError("scene_required")
        task = TaskIntent(instruction="query", entities=intent.entities, operations=[], spatial_relations=intent.relations)
        overrides = dialogue.bindings(task, scene, aliases=self.aliases, assets=self.assets) if dialogue else {}
        selector = SemanticEntitySelector(aliases=self.aliases, category_aliases=self.category_aliases, assets=self.assets)
        items = selector.select(
            intent.target, intent.entities, intent.relations, scene, bindings_override=overrides,
            query_members=intent.query_type in {"selection", "count", "existence"})
        index = SceneIndex(scene)
        # Count/existence queries may scope the candidate set to an
        # environment reference such as ``table``/``桌面``. The wire
        # contract deliberately keeps that reference outside ``entities``;
        # resolve it against the current scene and use the explicit semantic
        # support relation instead of silently counting objects on every
        # surface. This also works for verified containers whose contents
        # carry ``support=<container id>``.
        if intent.query_type in {"count", "existence"} and intent.reference is not None:
            reference_items = selector.select(
                intent.reference, intent.entities, intent.relations, scene,
                bindings_override=overrides)
            reference = self._unique(reference_items, intent.reference)
            reference_id = reference.object_id_in_scene
            items = [obj for obj in items
                     if obj.object_id_in_scene != reference_id
                     and index.semantic(obj.object_id_in_scene) is not None
                     and index.semantic(obj.object_id_in_scene).support == reference_id]
        if intent.evidence_source == "image":
            # Image requests are dispatched by the pipeline, never silently answered as if seen.
            raise ValueError("query_visual_evidence_required")
        distances, reference_id, holds, reply = {}, None, None, None
        label = lambda obj: f"{obj.object_name_in_scene}（#{obj.object_id_in_scene}）"
        if intent.query_type == "neighbors":
            reference = self._unique(items, intent.target)
            reference_id = reference.object_id_in_scene
            lo, hi = self._bounds(reference, scene, index)
            support = index.semantic(reference_id).support
            items = []
            for obj in index.semantic_objects():
                oid = obj.object_id_in_scene
                semantic = index.semantic(oid)
                if (oid == reference_id or index.metadata_type(oid) == "robot"
                        or index.component(oid, "Camera") or index.component(oid, "RobotAttachment")
                        or semantic.category.casefold() in {"robot", "camera", "light", "table", "platform"}
                        or canonical_name(semantic.semantic_name) in {"table", "work_table", "robot_pedestal"}):
                    continue
                if semantic.support == reference_id or support == oid:
                    continue
                if support is not None and semantic.support is not None and support != semantic.support:
                    continue
                low, high = self._bounds(obj, scene, index)
                # Overlapping footprints are not evidence of "beside" (inside/above differ).
                if all(min(hi[i], high[i]) - max(lo[i], low[i]) > 1e-9 for i in (0, 1)):
                    continue
                if low[2] > hi[2] + 1e-9 or lo[2] > high[2] + 1e-9:
                    continue
                distance = math.hypot(*(max(lo[i] - high[i], low[i] - hi[i], 0) for i in (0, 1)))
                if distance <= self.near_distance_m + 1e-9:
                    items.append(obj)
                    distances[oid] = distance
            items.sort(key=lambda obj: (distances[obj.object_id_in_scene], obj.object_id_in_scene))
            reply = (f"按桌面投影边界间距 {self.near_distance_m * 100:g} 厘米以内查询，{label(reference)}旁边"
                     + ("有：" + "、".join(label(o) for o in items) + "。" if items else "没有匹配物体。"))
        elif intent.query_type == "relation":
            subject = self._unique(items, intent.target)
            reference = self._unique(selector.select(intent.reference, intent.entities, intent.relations, scene,
                                      bindings_override=overrides), intent.reference)
            reference_id = reference.object_id_in_scene
            if reference_id == subject.object_id_in_scene:
                raise ValueError("query_subject_reference_same")
            holds = bool(SceneRelationResolver(self.assets).resolve([subject], [ResolvedSelectionRelation(
                relation=intent.predicate, reference_object_id=reference_id)], scene))
            wording = {"left_of": "左边", "right_of": "右边", "front_of": "前方", "behind": "后方",
                       "above": "上方", "below": "下方", "on": "支撑面上"}[intent.predicate]
            reply = f"{'是' if holds else '否'}，按场景世界坐标，{label(subject)}{'在' if holds else '不在'}{label(reference)}的{wording}。"
        elif intent.query_type == "selection":
            spatial = next((r for r in intent.relations if r.subject == intent.target and r.relation.value in {"near", "nearest", "farthest"}), None)
            if spatial:
                reference = self._unique(selector.select(spatial.reference, intent.entities, intent.relations, scene,
                                          bindings_override=overrides), spatial.reference)
                reference_id = reference.object_id_in_scene
                origin = world_transform(scene, reference_id).position[:2]
                distances = {o.object_id_in_scene: math.dist(world_transform(scene, o.object_id_in_scene).position[:2], origin) for o in items}
            reply = ("匹配对象：" + "、".join(label(o) + (f"，水平中心距离 {distances[o.object_id_in_scene]:.3f} 米" if distances else "") for o in items)
                     + ("（并列）" if len(items) > 1 else "") + "。") if items else "没有匹配对象。"
        ids = [item.object_id_in_scene for item in items]
        result = SceneQueryResult(
            query_type=intent.query_type,
            names={obj.object_id_in_scene: obj.object_name_in_scene for obj in items},
            distances_m=distances, reference_object_id=reference_id, relation_holds=holds, reply=reply,
            near_distance_m=self.near_distance_m if intent.query_type == "neighbors" else None,
            count=len(items) if intent.query_type == "count" else None,
            exists=bool(items) if intent.query_type == "existence" else None,
            object_ids=ids,
            positions={i: world_transform(scene, i).position for i in ids}
            if intent.query_type == "position" else {},
            states={o.object_id_in_scene: _object_state(index, o, self.assets) for o in items}
            if intent.query_type == "state" else {})
        if intent.query_type == "state":
            if self.include_extents:
                for obj in items:
                    # Use the selected instance, including its actual pose
                    # and scale, never unit dimensions or a catalog default.
                    extent = None
                    try:
                        lo, hi = self._bounds(obj, scene, index)
                        delta = [b - a for a, b in zip(lo, hi, strict=True)]
                        if len(delta) == 3 and all(math.isfinite(n) and n >= 0 for n in delta):
                            extent = delta
                    except (LookupError, ValueError, AttributeError):
                        pass
                    result.states[obj.object_id_in_scene]["world_extent_m"] = extent
            result.reply = state_reply(result)
        elif intent.query_type == "position":
            if intent.reference is not None:
                reference = self._unique(selector.select(intent.reference, intent.entities, intent.relations, scene,
                                          bindings_override=overrides), intent.reference)
                ref = reference.object_id_in_scene
                if ref in ids:
                    raise ValueError("query_subject_reference_same")
                result.reference_object_id = ref
                result.reference_position = world_transform(scene, ref).position
                result.names[ref] = reference.object_name_in_scene
            for obj in items:
                region = self._table_region(obj, scene, index)
                if region:
                    result.table_regions[obj.object_id_in_scene] = region
            result.reply = position_reply(result)
        return result

    def _table_region(self, obj, scene, index):
        """Describe a table side only for a verified table support in this scene."""
        if not self.assets:
            return None
        try:
            support = getattr(index.semantic(obj.object_id_in_scene), "support", None)
            if support is None:
                return None
            surface = index.object(support)
            if canonical_name(index.semantic(support).semantic_name, self.aliases) != "table":
                return None
            table = self._bounds(surface, scene, index)
            member = self._bounds(obj, scene, index)
        except (LookupError, ValueError, AttributeError):
            return None  # the actual world transform can still be reported
        sides = []
        for axis, labels in enumerate((("left", "right"), ("back", "front"))):
            lo, hi = table[0][axis], table[1][axis]
            center = (member[0][axis] + member[1][axis]) / 2
            if not lo <= center <= hi or hi <= lo:
                return None
            delta = center - (lo + hi) / 2
            if abs(delta) > 1e-5:
                sides.append(labels[int(delta > 0)])
        return sides or ["center"]

    @staticmethod
    def _unique(items, entity):
        if len(items) != 1:
            raise ValueError("query_reference_ambiguous: " + entity + "; 候选：" +
                             ", ".join(f"{o.object_name_in_scene} #{o.object_id_in_scene}" for o in items))
        return items[0]

    def _bounds(self, obj, scene, index):
        if self.assets is None or index.metadata_ref(obj.object_id_in_scene) is None:
            raise ValueError("query_geometry_evidence_missing")
        ref, kind = index.metadata_ref(obj.object_id_in_scene), index.metadata_type(obj.object_id_in_scene)
        asset = self.assets.resolve(ref, kind) if kind else self.assets.resolve(ref)
        return world_bounds(asset, world_transform(scene, obj.object_id_in_scene))
