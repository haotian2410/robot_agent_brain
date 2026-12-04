"""Plan independent tabletop centers and preserve stable member identities."""

from ..contracts.arrangement import LayoutPlan, LayoutSlot
from ..models.layout_planning import LayoutCenterDraft, LayoutCenterRequest
from ..scene.layout_resolver import LayoutResolver, layout_failure
from .layout_planner import expanded_aliases, pattern_yaws, plan_arrangement


def uses_center_planner(spec, instruction, *, live):
    pattern = spec.pattern
    if not live and (spec.source == "replay" or pattern.path):
        return False
    if pattern.kind == "custom":
        if not pattern.description:
            raise ValueError("scene_layout_custom_description_missing")
        return True
    if pattern.kind != "text":
        return False
    if pattern.font == "default":
        return not (
            "默认字体" in instruction or "default font" in instruction.casefold()
        )
    return pattern.font.casefold() not in instruction.casefold()


def validate_layout_assets(spec, catalog):
    if catalog is None:
        return
    category = spec.items.category
    eligible = [
        asset
        for asset in catalog.models
        if (spec.operation == "rearrange" or asset.selectable_for_add)
        and (not category or asset.category == category)
    ]
    if category and not eligible:
        raise layout_failure(
            "scene_layout_category_unavailable",
            "资产目录中没有此类可用模型",
            category="asset_resolution",
            requested_category=category,
        )
    names = {asset.name for asset in eligible}
    selected = set(expanded_aliases(spec))
    if category and not selected <= names:
        raise layout_failure(
            "scene_layout_asset_category_mismatch",
            "布局选材不符合指定类别",
            category="asset_resolution",
            requested_category=category,
            invalid_assets=sorted(selected - names),
        )
    if spec.items.min_distinct and len(selected) < spec.items.min_distinct:
        raise layout_failure(
            "scene_layout_distinct_assets_missing",
            "所选资产种类少于要求",
            category="semantic_protocol",
            required=spec.items.min_distinct,
            selected=sorted(selected),
        )


def bind_slot_names(spec, record, plan):
    if spec.operation in {"rearrange", "replace"}:
        names = list(record.slot_bindings)
        if len(names) != len(plan.slots):
            raise ValueError("scene_layout_instance_count_mismatch")
    elif spec.operation == "append":
        names = []
        i = 0
        while len(names) < len(plan.slots):
            if f"s{i}" not in record.slot_bindings:
                names.append(f"s{i}")
            i += 1
    else:
        return plan
    return plan.model_copy(
        update={
            "slots": [
                s.model_copy(update={"slot_id": name})
                for s, name in zip(plan.slots, names)
            ]
        }
    )


def repair_cells(geometry, count):
    """Offer a small metric coordinate domain after an invalid free-form draft."""
    u_ticks, v_ticks = geometry["suggested_u_ticks"], geometry["suggested_v_ticks"]
    if not count <= len(u_ticks) * len(v_ticks) <= 160:
        return []
    padding = [
        (
            max(slot["size_m"][axis] for slot in geometry["slots"]) / 2
            + geometry["clearance_m"]
        )
        / geometry[span]
        for axis, span in enumerate(("width_m", "depth_m"))
    ]
    allowed = []
    for u in u_ticks:
        for v in v_ticks:
            if any(
                left - padding[0] < u < right + padding[0]
                and back - padding[1] < v < front + padding[1]
                for left, back, right, front in (
                    ob["box"] for ob in geometry["obstacles_uv"]
                )
            ):
                continue
            allowed.append([u, v])
    return allowed if len(allowed) >= count else []


def resolve_layout_candidate(
    pipeline, spec, scene, defaults, record, *, direct, seen_ids, next_id
):
    ids = (
        list(record.slot_bindings.values())
        if spec.operation in {"rearrange", "replace"}
        else None
    )
    options = {
        "defaults": defaults,
        "instance_ids": ids,
        "seen_scene_object_ids": seen_ids,
        "next_scene_object_id": next_id,
    }
    validate_layout_assets(spec, pipeline.asset_catalog)
    if not direct:
        plan = bind_slot_names(
            spec, record, plan_arrangement(spec, font_registry=pipeline.layout_fonts)
        )
        return plan, pipeline.scene_editor.layout_result(spec, plan, scene, **options)
    if not hasattr(pipeline.understanding, "plan_layout_centers"):
        raise ValueError("scene_layout_custom_planner_unavailable")
    geometry = LayoutResolver(editor=pipeline.scene_editor).center_geometry(
        spec, scene, defaults, ids
    )
    count = len(geometry["slots"])
    request = LayoutCenterRequest(
        description=spec.pattern.text or spec.pattern.description,
        requested_count=count,
        geometry=geometry,
    )
    for attempt in range(2):
        draft = LayoutCenterDraft.model_validate(
            pipeline.understanding.plan_layout_centers(request)
        )
        points = draft.centers
        if len(points) != count:
            raise ValueError("scene_layout_count_conflict")
        try:
            if len(set(points)) != count:
                repeats = [i for i, pt in enumerate(points) if pt in points[:i]]
                raise layout_failure(
                    "scene_layout_collision",
                    "候选中心重合",
                    slot_indices=repeats,
                    center_distance_m=0,
                    required_clearance_m=spec.constraints.min_clearance_m,
                )
            slots = [
                LayoutSlot(slot_id=f"s{i}", index=i, u=u, v=v)
                for i, (u, v) in enumerate(points)
            ]
            plan = LayoutPlan(
                arrangement_id=spec.arrangement_id,
                pattern_kind=spec.pattern.kind,
                slots=slots,
                planner_source="qwen_draft",
                planner_revision="qwen-centers-v2",
                orientation_hints=pattern_yaws(
                    spec, points, scale=(geometry["width_m"], geometry["depth_m"])
                ),
            )
            plan = bind_slot_names(spec, record, plan)
            result = pipeline.scene_editor.layout_result(spec, plan, scene, **options)
            result.assumptions.append(f"layout_center_attempts={attempt + 1}")
            return plan, result
        except ValueError as error:
            if str(error) not in {
                "scene_layout_collision",
                "scene_layout_candidate_outside_region",
            }:
                raise
            if attempt:
                error.issue.details["candidate_attempts"] = 2
                raise
            request = request.model_copy(
                update={
                    "correction": {
                        "centers": points,
                        "code": str(error),
                        "available_centers": repair_cells(geometry, count),
                        **error.issue.details,
                    }
                }
            )
