"""V3.1 changes are addressed by step, role and field rather than by segment."""

from types import SimpleNamespace as Obj

import pytest

from robot_agent_brain.context_v3.contracts import Pending, Pointer, StepOrigin
from robot_agent_brain.context_v3.manifest.diff import compile_plan, decode
from robot_agent_brain.context_v3.manifest.edits import amend_step
from robot_agent_brain.context_v3.manifest.state import ManifestState
from robot_agent_brain.context_v3.manifest.view import View
from robot_agent_brain.contracts.turn import BrainTurn


def old(uid, name, container, index):
    msg = f"place {name} inside {container}"
    turn = BrainTurn.model_validate(
        dict(
            status="accepted",
            instruction=msg,
            turn_kind="robot_task",
            task_intent=dict(
                instruction=msg,
                entities=[
                    dict(entity_id="x", semantic_name=name, category="fruit"),
                    dict(entity_id="y", semantic_name=container, category="container"),
                ],
                operations=[
                    dict(
                        operation_id="op-1",
                        task_type="pick_and_place",
                        source="x",
                        destination="y",
                        placement_target=dict(
                            kind="container_interior", reference="y", relation="inside"
                        ),
                    )
                ],
            ),
        )
    )
    return Pending(
        key=uid,
        instruction=msg,
        route="robot_task",
        canonical=turn.model_dump(mode="json"),
        bindings={"x": [index], "y": [index + 10]},
        origin=StepOrigin(goal_id="g", turn="0", quote=msg, span=(0, len(msg))),
    )


def scene(text, rows=None, *, state=None):
    if rows is None:
        rows = [old("abc", "apple", "basket", 10), old("def", "banana", "tray", 11)]
    state = state or ManifestState(
        owner="owner", revision=1, goal_id="g", state="planned_only"
    )
    ptr = {
        f"r{i}": Pointer(ids=(i + 19,), scene_id=1, kinds=(name,), owner="owner")
        for i, name in enumerate(("basket", "tray", "box"), 1)
    }
    return View(
        text,
        "owner",
        str(state.revision + 1),
        "stamp",
        "{}",
        state,
        {f"p{i}": p for i, p in enumerate(rows, 1)},
        ptr,
        {},
        frozenset(),
    )


def update(v, steps, **extra):
    m = decode(dict(intent="update", steps=steps, **extra), v)
    return compile_plan(v, m)


def apply(v, steps, **extra):
    before = [row.model_dump_json() for row in v.pending]
    plan = update(v, steps, **extra)
    for row in plan.actions:
        amend_step(
            Obj(pipeline=Obj(asset_catalog=Obj(models=[]))), row, plan.view.state
        )
    assert before == [row.model_dump_json() for row in v.pending]
    state = v.state.model_copy(deep=True)
    state.record(plan.revision, v.pending, plan.actions, [])
    return [
        Pending.model_validate_json(row.model_dump_json()) for row in plan.actions
    ], ManifestState.model_validate_json(state.model_dump_json())


def test_change_second_reorder_remove_then_restart():
    v = scene("第二个也改到篮子里")
    rows, state = apply(
        v,
        [
            {"id": "p1"},
            {
                "id": "p2",
                "edit": {"destination": {"ref": "r1", "relation": "inside"}},
                "quote": v.current,
            },
        ],
    )
    assert rows[0] == v.pending[0]
    assert rows[1].bindings == {"x": [11]} and rows[1].grants["destination"].ids == (
        20,
    )
    assert rows[1].canonical["task_intent"]["entities"][1]["semantic_name"] == "basket"
    assert rows[1].origin.revision == 2
    v = scene("交换执行顺序", rows, state=state)
    rows, state = apply(v, [{"id": "p2"}, {"id": "p1"}], quote=v.current)
    assert rows == list(reversed(v.pending))
    v = scene("第二个不用了", rows, state=state)
    rows, state = apply(v, [{"id": "p1"}], removed=[{"id": "p2", "quote": v.current}])
    assert state.retired == {"abc"} and rows[0].key == "def"
    v = scene("change the destination to the box", rows, state=state)
    rows, state = apply(
        v, [{"id": "p1", "quote": v.current, "edit": {"destination": {"ref": "r3"}}}]
    )
    assert rows[0].grants["destination"].ids == (22,)
    v = scene("use the red one", rows, state=state)
    rows, state = apply(
        v, [{"id": "p1", "quote": v.current, "edit": {"source": {"color": "red"}}}]
    )
    v = scene("undo the last destination change", rows, state=state)
    rows, state = apply(
        v, [{"id": "p1", "quote": v.current, "edit": {"destination": {"undo": "last"}}}]
    )
    assert rows[0].grants["destination"].ids == (20,)
    assert rows[0].canonical["task_intent"]["entities"][0]["color"] == "red"
    assert state.retired == {"abc"}


@pytest.mark.parametrize("slot", [0, 1, 2])
def test_insert_anywhere(slot):
    v = scene("还要拿起杯子")
    steps = [{"id": "p1"}, {"id": "p2"}]
    steps.insert(slot, {"id": "n1", "quote": v.current})
    plan = update(v, steps)
    assert plan.actions[slot].instruction == v.current
    assert [p for p in plan.actions if p.key != plan.aliases["n1"]] == list(v.pending)


@pytest.mark.parametrize(
    "case",
    [
        [{"id": "p1"}],
        [{"id": "p1"}, {"id": "p1"}],
        [{"id": "p1"}, {"id": "p2"}, {"id": "p3"}],
        [{"id": "p1"}, {"id": "p2", "instruction": "delete it"}],
        [
            {"id": "p1"},
            {"id": "p2", "edit": {"destination": {"command": "delete"}}, "quote": "go"},
        ],
        [
            {"id": "p1"},
            {"id": "p2", "edit": {"source": {"color": "red"}}, "quote": "go"},
        ],
        [
            {"id": "n1", "quote": "go", "refs": {"source": "n2.source"}},
            {"id": "p1"},
            {"id": "p2"},
        ],
        [{"id": "p2"}, {"id": "p1"}],
        [{"id": "p1"}, {"id": "p2", "quote": "go", "edit": {"source": {"count": 50}}}],
    ],
)
def test_no_drop_fabrication_or_invalid_reference(case):
    with pytest.raises(ValueError):
        update(scene("go"), case, quote="go")


def test_producer_before_consumer_and_order_is_not_a_new_permission():
    v = scene("交换执行顺序")
    v.pending[1].depends_on["source"] = "abc"
    with pytest.raises(ValueError, match="dependency"):
        update(v, [{"id": "p2"}, {"id": "p1"}], quote=v.current)
    with pytest.raises(ValueError):
        update(
            v, [{"id": "p1"}, {"id": "p2"}], removed=[{"id": "p1", "quote": v.current}]
        )
    v = scene("把前两个都删除")
    with pytest.raises(ValueError):
        update(v, [{"id": "p1"}], removed=[{"id": "p2", "quote": v.current}])


@pytest.mark.parametrize(
    "text",
    [
        "the first one",
        "Use the first pear.",
        "I meant the first",
        "Do the first task.",
        "Switch to the first one.",
        "Swap the onions and the oranges.",
        "Reverse the order of the products.",
        "Reorder these containers.",
        "先选第三个",
        "把它换成第二件",
        "换第一个",
        "优先选第二个",
        "调换位置",
        "对调桌上的两个物体",
        "顺序不调整",
        "不调整执行次序",
        "不要重新排列步骤顺序",
        "保持次序，改成红色",
        "Switch their execution order and remove the bowl.",
        "Change their order?",
        "调整步骤顺序吗",
        "调整顺序？",
    ],
)
def test_ordinal_or_new_action_is_not_permission_to_reactivate_by_permutation(text):
    # The model could propose a structurally valid swap for a selection reply.
    # A permutation would reactivate *both* earlier motion proposals.
    view = scene(text)
    before = [r.model_dump_json() for r in view.pending]
    with pytest.raises(ValueError, match="context_reuse_not_authorized"):
        update(view, [{"id": "p2"}, {"id": "p1"}], quote=text)
    assert before == [r.model_dump_json() for r in view.pending]
    assert not view.state.revisions


@pytest.mark.parametrize(
    "text",
    [
        "Switch their execution order.",
        "Change the sequence of the steps.",
        "Change their order to 2, then 1.",
        "The second task first.",
        "调整执行次序",
        "执行次序调整为二、一",
        "重新排列执行顺序，二在前，一在后",
        "调换这两个任务",
    ],
)
def test_schedule_evidence_permits_proposed_order_without_rebinding(text):
    view = scene(text)
    plan = update(view, [{"id": "p2"}, {"id": "p1"}], quote=text)
    assert plan.actions == list(reversed(view.pending))


def test_change_only_axis_then_distance_and_preserve_basis():
    v = scene("放到右侧")

    def revise(v, role, delta):
        return apply(
            v, [{"id": "p1", "quote": v.current, "edit": {role: delta}}, {"id": "p2"}]
        )

    rows, state = revise(v, "destination", dict(relation="right_of"))
    for phrase, metres in [("5厘米", 0.05), ("70 mm", 0.07), ("7 cm", 0.07)]:
        rows, state = revise(
            scene(phrase, rows, state=state), "destination", dict(distance=phrase)
        )
        obj = BrainTurn.model_validate(rows[0].canonical).task_intent.operations[0]
        assert (
            obj.placement_target.relation == "right_of"
            and obj.placement_target.reference == "y"
        )
        assert obj.placement_target.offset.measurement.metres == pytest.approx(metres)
        assert rows[0].bindings == v.pending[0].bindings
    with pytest.raises(ValueError):
        revise(
            scene("目标里面", rows, state=state), "destination", dict(relation="inside")
        )


def test_quantity_is_not_a_selector_or_a_pool_size():
    rows = state = None
    for text, delta in [
        ("其中一个", dict(count=1)),
        ("最左边的", dict(selection="leftmost")),
        ("全部", dict(selection="all")),
    ]:
        v = scene(text, rows, state=state)
        rows, state = apply(
            v, [{"id": "p1", "quote": text, "edit": {"source": delta}}, {"id": "p2"}]
        )
        payload = rows[0].canonical["task_intent"]
        assert payload["entities"][0]["all_available"] == (text == "全部")
        assert bool(payload["spatial_relations"]) == (text == "最左边的")


def test_fresh_goal_cannot_become_a_pointer_to_a_previous_entity():
    v = scene("delete it")
    with pytest.raises(ValueError):
        decode(
            {
                "intent": "new_task",
                "steps": [{"id": "n1", "quote": v.current, "refs": {"target": "r1"}}],
            },
            v,
        )
