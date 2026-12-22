from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_layout_transaction import setup

from robot_agent_brain.contracts.asset_catalog import AssetCatalogSnapshot, CatalogAsset
from robot_agent_brain.contracts.turn import BrainTurn
from robot_agent_brain.pipeline import BrainPipeline
from robot_agent_brain.planning.layout_centers import validate_layout_assets
from robot_agent_brain.semantics.layout_selection import (
    selection_evidence,
    specialize_items,
)


def catalog():
    return AssetCatalogSnapshot.from_items(
        [
            CatalogAsset(
                asset_key=f"model:{i}",
                name=name,
                display_name_chinese={"apple": "苹果", "banana": "香蕉"}.get(name),
                category=category,
                selectable_for_add=allowed,
            )
            for i, (name, category, allowed) in enumerate(
                [
                    ("apple", "fruit", True),
                    ("banana", "fruit", True),
                    ("tray", "container", True),
                    ("pear", "fruit", False),
                ]
            )
        ],
        [],
    )


@pytest.mark.parametrize(
    "instr,expected",
    [
        ("用一些香蕉摆个心形", {"automatic_quantity": True, "single_asset": "banana"}),
        ("用十个水果摆个 H", {"category": "fruit", "exact_count": 10}),
        (
            "用 8 到 12 个水果摆个心形，至少两种",
            {"category": "fruit", "min_distinct": 2, "count_range": [8, 12]},
        ),
        (
            "把桌上现有的水果排成心形",
            {"category": "fruit", "existing_category_members": True},
        ),
        ("用水果篮摆图案", {}),
        ("把桌上现有的水果排成心形，只用红色的", {"category": "fruit"}),
        (
            "arrange the existing fruits into a symbol",
            {"category": "fruit", "existing_category_members": True},
        ),
        ("用十个苹果摆得分散一些", {"exact_count": 10, "single_asset": "apple"}),
        ("把苹果放到桌面上", {}),
    ],
)
def test_selection_authority(instr, expected):
    assert selection_evidence(instr, catalog()) == expected


def test_compact_and_full_quantity_constraints():
    from robot_agent_brain.models.task_understanding import (
        task_understanding_v3_wire_schema,
    )
    from robot_agent_brain.models.understanding_wire import compact_schema

    for compact, schema in [
        (True, compact_schema()),
        (False, task_understanding_v3_wire_schema()),
    ]:
        specialize_items(
            schema, {"category": "fruit", "automatic_quantity": True}, compact
        )
        items = schema["$defs"]["ArrangementItems"]
        for branch in items.get("anyOf", [items]):
            props = branch["properties"]
            assert props["rc" if compact else "requested_count"]["minimum"] == 2
            assert props["c" if compact else "category"]["const"] == "fruit"


@pytest.mark.parametrize(
    "category,names,distinct,code",
    [
        ("fruit", ["apple", "banana"], 2, None),
        ("fruit", ["apple", "tray"], 1, "category_mismatch"),
        ("fruit", ["pear"], 1, "category_mismatch"),
        ("fruit", ["apple", "apple"], 2, "distinct_assets_missing"),
        ("missing", ["apple"], 1, "category_unavailable"),
    ],
)
def test_category_authority(category, names, distinct, code):
    _, spec, _ = setup()
    data = spec.model_dump()
    data["pattern"] = {"kind": "custom", "description": "symbol"}
    data["items"] = {
        "category": category,
        "min_distinct": distinct,
        "mode": "counts",
        "assets": [{"alias": n, "count": 1} for n in names],
        "requested_count": len(names),
    }
    spec = type(spec).model_validate(data)
    if code:
        with pytest.raises(ValueError, match=code):
            validate_layout_assets(spec, catalog())
    else:
        validate_layout_assets(spec, catalog())


@pytest.mark.parametrize(
    "second,expected",
    [
        ([[0.3, 0.5], [0.7, 0.5]], "success"),
        ([[0.5, 0.5], [0.501, 0.5]], "scene_layout_collision"),
        ([[0.3, 0.5]], "scene_layout_count_conflict"),
    ],
)
def test_metric_repair_and_atomicity(second, expected):
    scene, base, editor = setup()
    data = base.model_dump()
    data.update(
        pattern={"kind": "custom", "description": "two islands"},
        items={"assets": [{"alias": "apple", "count": 2}], "requested_count": 2},
    )
    spec = type(base).model_validate(data)
    requests = []

    def draft(request):
        requests.append(request)
        return {"centers": [[0.49, 0.5], [0.5, 0.5]] if len(requests) == 1 else second}

    pipeline = BrainPipeline(
        SimpleNamespace(plan_layout_centers=draft), editor.assets, scene_editor=editor
    )
    turn = BrainTurn(
        status="accepted",
        turn_kind="scene_layout",
        instruction="two islands",
        arrangement_spec=spec,
    )
    before = deepcopy(scene.raw_document())
    if expected == "success":
        result = pipeline.process_turn("repair", turn, scene)
        assert len(result.scene_patch.operations) == 2
        assert result.layout_plan.planner_revision == "qwen-centers-v2"
    else:
        with pytest.raises(ValueError, match=expected):
            pipeline.process_turn("repair", turn, scene)
    assert len(requests) == 2 and requests[0].correction is None
    assert len(requests[0].geometry["slots"]) == 2
    assert requests[1].correction["conflicts"][0]["axis_edge_gap_m"][0] < 0
    assert scene.raw_document() == before


@pytest.mark.parametrize("point", [[True, 0], ["0.3", 0], [0, 1.1], [float("nan"), 0]])
def test_centers_are_finite_json_numbers(point):
    from robot_agent_brain.models.layout_planning import LayoutCenterDraft

    with pytest.raises(ValueError):
        LayoutCenterDraft.model_validate({"centers": [point]})


def test_authorized_mixed_range_validates_both_member_counts_before_planning():
    scene, base, editor = setup()
    data = base.model_dump()
    data.update(
        pattern={"kind": "custom", "description": "two strokes"},
        items={
            "mode": "counts",
            "category": "fruit",
            "min_distinct": 2,
            "count_mode": "auto",
            "auto_count": True,
            "requested_count": 8,
            "min_count": 8,
            "max_count": 12,
            "assets": [{"alias": "apple", "count": 5}, {"alias": "banana", "count": 3}],
        },
    )
    spec = type(base).model_validate(data)
    requests = []

    def plan(request):
        requests.append(request)
        return {
            "centers": [[u, v] for v in (0.3, 0.7) for u in (0.16, 0.38, 0.60, 0.82)]
        }

    pipeline = BrainPipeline(
        SimpleNamespace(plan_layout_centers=plan), editor.assets, scene_editor=editor
    )
    pipeline.asset_catalog = catalog()
    turn = BrainTurn(
        status="accepted",
        turn_kind="scene_layout",
        instruction="用8到12个水果摆成两笔，至少两种",
        arrangement_spec=spec,
    )
    result = pipeline.process_turn("range", turn, scene)
    assert (
        list(result.layout_resolution.slot_assets.values())
        == ["apple"] * 5 + ["banana"] * 3
    )
    assert len(requests) == 1 and requests[0].requested_count == 8
    invalid = spec.model_copy(
        update={"items": spec.items.model_copy(update={"max_count": 13})}
    )
    with pytest.raises(ValueError, match="count_bounds_mismatch"):
        pipeline.process_turn(
            "wrong-range", turn.model_copy(update={"arrangement_spec": invalid}), scene
        )
    assert len(requests) == 1


@pytest.mark.parametrize("compact", [False, True])
def test_rearrangement_never_invents_count_bounds(compact):
    from robot_agent_brain.models.task_understanding import (
        task_understanding_v3_wire_schema,
    )
    from robot_agent_brain.models.understanding_wire import compact_schema

    schema = compact_schema() if compact else task_understanding_v3_wire_schema()
    specialize_items(
        schema, {"category": "fruit", "existing_category_members": True}, compact
    )
    items = schema["$defs"]["ArrangementItems"]
    for branch in items.get("anyOf", [items]):
        props = branch["properties"]
        assert props["ql" if compact else "min_count"] == {"type": "null"}
        assert props["qu" if compact else "max_count"] == {"type": "null"}
    members = schema["$defs"]["ArrangementSpec"]["properties"][
        "mb" if compact else "members"
    ]
    assert (
        members["items"]["properties"]["co" if compact else "category_only"]["const"]
        is True
    )


def test_a_duplicate_draft_asks_only_for_free_cells_without_altering_the_existing_slots():
    from robot_agent_brain.models.layout_planning import LayoutCenterRequest, duplicate_center_repair
    cells = [[x / 10, 0.5] for x in range(1, 7)]
    repeated = [cells[0], cells[1], cells[1], cells[0], cells[2]]
    request = LayoutCenterRequest(description="several strokes", requested_count=5, geometry={},
        correction=dict(available_centers=cells, centers=repeated, slot_indices=[2, 3], center_distance_m=0))
    indices, free, apply = duplicate_center_repair(request)
    assert indices == [2, 3] and free == cells[3:]
    result = apply({"composition": "new strokes", "centers": [free[2], free[0]]})
    assert result.model_dump(mode="json")["centers"] == [cells[i] for i in (0, 1, 5, 3, 2)]
    assert request.correction["centers"] == repeated
    for wrong in ([free[0]], [free[1], free[1]], [cells[0], free[0]], [free[1], [0.99, 0.99]]):
        with pytest.raises(ValueError, match="correction_invalid"):
            apply({"composition": "x", "centers": wrong})
    for change in (dict(slot_indices=[2]), dict(center_distance_m=.06),
                   dict(available_centers=cells[1:]), dict(available_centers=cells[:3])):
        variant = request.model_copy(update={"correction": {**request.correction, **change}})
        assert duplicate_center_repair(variant) is None


def test_repair_cells_exclude_obstacles_and_fall_back_when_sparse():
    from robot_agent_brain.planning.layout_centers import repair_cells

    geometry = {
        "suggested_u_ticks": [0.2, 0.5, 0.8],
        "suggested_v_ticks": [0.3, 0.7],
        "width_m": 1.5,
        "depth_m": 0.75,
        "clearance_m": 0.01,
        "slots": [{"size_m": [0.1, 0.1]}, {"size_m": [0.12, 0.2]}],
        "obstacles_uv": [{"id": 38, "box": [0.48, 0.1, 0.52, 0.9]}],
    }
    assert repair_cells(geometry, 2) == [[0.2, 0.3], [0.2, 0.7], [0.8, 0.3], [0.8, 0.7]]
    assert repair_cells(geometry, 5) == []
