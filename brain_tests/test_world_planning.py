"""Detached world planning. No simulator, external model or actuator is used."""

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest
from jsonschema import ValidationError
from PIL import Image

from robot_agent_brain.semantic_context import VISUAL
from robot_agent_brain.world.handoff import validate_handoff
from robot_agent_brain.world.planning import plan


def role(name, eid, selection="unique", **kw):
    return dict(name=name, entity_id=eid, selection=selection, **kw)


def task(name="PickAndPlace", src=None, dst=None, **kwargs):
    step = {"step": 1, "arm": "arm1", "skill": name, "item": src or role("货物", 7)}
    if name not in ("PickUp", "Open", "Close"):
        step.update(target=dst or role("目标架", 12, "any_matching"))
    if name in ("PickAndPlace", "PlaceOn"):
        step.update(relation="on")
    return {**step, **kwargs}


def entity(i, name, **kw):
    return dict(
        entity_id=i,
        label=name,
        kind=name,
        state="confirmed",
        last_observation={
            "local_id": 17,
            "observation_id": "frame",
            "camera_id": 0,
            "bbox_2d": [1, 2, 45, 45],
            "mask_ref": "SECRET",
        },
        **kw,
    )


@pytest.fixture
def snapshot():
    return {
        "world_id": "w",
        "mode": "real",
        "world_revision": 3,
        "entities": [entity(7, "货物"), entity(12, "目标架"), entity(5, "桌面")],
        "robots": {
            "r": {
                "hands": {"arm1": None},
                "observation_id": "frame",
                "camera_id": 0,
                "visible_ids": [7],
                "region_id": "room1",
            }
        },
    }


class Structured:
    def __init__(self, *steps):
        self.steps = steps
        self.data = None

    def _call(self, stage, prompt, content, schema, **kwargs):
        assert stage == "task_skills"
        assert "SECRET" not in str(content)
        self.data = json.loads(content[0]["text"])
        return {"status": "ready", "skills": list(self.steps)}


def run(folder, snap, proposal, arms=1, images=None, memory=None):
    old = deepcopy(snap)
    result = plan(
        model=proposal,
        folder=folder,
        instruction="把货物放到目标架",
        snapshot=snap,
        robot_id="r",
        arms=arms,
        memory=memory or [],
        mode="real",
        images=images or [],
        request_id="x",
    )
    assert snap == old
    assert not result["dispatchable"] and not result["executed"]
    return result


def test_missing_is_not_replaced_or_lifted_to_current_frame(tmp_path, snapshot):
    del snapshot["entities"][1]
    model = Structured(task(dst=role("目标架", 5, "any_matching")))
    out = run(tmp_path, snapshot, model)
    assert all(not r["visible"] and "bbox_2d" not in r for r in model.data["objects"])
    assert out["status"] == "review_required"
    dst = out["handoff"]["commands"][0]["parameters"]["PlaceOn"]
    assert dst["entity_id"] is None and dst["needs_localization"]
    assert dst["target_semantics"]["name"] == "目标架"
    del dst["target_semantics"]
    with pytest.raises(ValidationError):
        validate_handoff(out["handoff"])


@pytest.mark.parametrize(
    "selection,expected", [("specific", "clarify"), ("any_matching", "review_required")]
)
def test_any_vs_definite_target(tmp_path, snapshot, selection, expected):
    snapshot["entities"].append(entity(42, "目标架"))
    out = run(tmp_path, snapshot, Structured(task(dst=role("目标架", None, selection))))
    assert out["status"] == expected
    if expected == "clarify":
        assert "handoff" not in out
    else:
        assert out["task_skills"][0]["target"] is None


def test_previous_support_overrides_invented_id(tmp_path, snapshot):
    snapshot["entities"][0]["previous_location"] = {"target": 5, "relation": "inside"}
    out = run(
        tmp_path, snapshot, Structured(task(dst=role("原处", 12, "previous_location")))
    )
    assert out["task_skills"][0]["target"] == 5
    assert out["task_skills"][0]["relation"] == "inside"


def test_verified_held_and_cooperative_roles(tmp_path, snapshot):
    snapshot["robots"]["r"]["hands"] = {"arm1": 7, "arm2": None}
    held = role("货物", 7, "held")
    for skill in ("PlaceOn", "PickAndPlace", "Pour", "PourWater", "HandOver"):
        out = run(tmp_path, snapshot, Structured(task(skill, src=held)), arms=2)
        (op,) = out["handoff"]["commands"]
        assert op["skill_name"] == ("PlaceOn" if skill == "PickAndPlace" else skill)
        assert op["parameters"]["source"]["entity_id"] == 7
    out = run(
        tmp_path, snapshot, Structured(task("PickUp", src=role("桌面", 5))), arms=2
    )
    assert out["reason"] == "hand_occupied" and "handoff" not in out


def test_previous_prediction_cannot_prove_a_hold(tmp_path, snapshot):
    model = Structured(task("PlaceOn"))
    out = run(
        tmp_path, snapshot, model, memory=[{"goal": "拿起货物", "executed": False}]
    )
    assert out["status"] == "clarify" and "handoff" not in out


def test_unknown_grasp_does_not_mean_empty(tmp_path, snapshot):
    out = run(
        tmp_path,
        snapshot,
        Structured(task("PickUp", src=role("球", None)), task(step=2)),
    )
    assert out["reason"] == "held_identity_unresolved"
    assert not out["predicted"]


def test_dependencies_and_unavailable_mechanism(tmp_path, snapshot):
    snapshot["entities"][1]["open_state"] = "closed"
    box = role("目标架", 12)
    fail = run(tmp_path, snapshot, Structured(task(relation="inside")))
    assert fail["reason"] == "open_required"
    out = run(
        tmp_path,
        snapshot,
        Structured(
            task("Open", box),
            task(relation="inside", step=2),
            task("Close", box, step=3),
        ),
    )
    cmds = out["handoff"]["commands"]
    assert [c["depends_on"] for c in cmds] == [[], ["1"], ["2"]]
    assert snapshot["entities"][1]["open_state"] == "closed"
    cmds[0]["depends_on"] = ["1"]
    with pytest.raises(ValueError):
        validate_handoff(out["handoff"])


def test_stanza_missing_uses_history_by_stable_id(tmp_path, snapshot):
    class Fast:
        def parse(self, text, trace, *, visual):
            return {"operation": "PickAndPlace"}, ["token"]

        def ground(self, task, text, tokens, obs, arms, trace, *, visual):
            assert [r["id"] for r in obs["objects"]] == [7]
            trace["robot_slots"] = {
                "missing": {"d": "not_observed"},
                "operands": {"s": {"name": "货物"}, "d": {"name": "目标架"}},
            }
            return {"s": 7, "d": None, "arm": "arm1", "m": "visual", "desc": text}

    token = VISUAL.set(SimpleNamespace(engine=Fast()))
    try:
        out = run(tmp_path, snapshot, None, images=[Image.new("RGB", (8, 8))])
    finally:
        VISUAL.reset(token)
    assert out["light_task"]
    dest = out["handoff"]["commands"][0]["parameters"]["PlaceOn"]
    assert (
        dest["entity_id"] == 12
        and dest["needs_localization"]
        and dest["needs_placement"]
    )
    assert "placement_2d" not in dest


def test_previous_location_requires_an_identified_source(tmp_path, snapshot):
    out = run(
        tmp_path,
        snapshot,
        Structured(
            task(
                src=role("未知", None), dst=role("原来的位置", 12, "previous_location")
            )
        ),
    )
    assert out["reason"] == "previous_location_unconfirmed" and "handoff" not in out


def test_quoted_noun_uses_only_same_reference(tmp_path, snapshot):
    snapshot["entities"][0]["label"] = "易拉罐"
    snapshot["entities"][0]["kind"] = "can"
    memory = [{"steps": [{"item": role("饮料", 7)}], "executed": False}]
    out = run(
        tmp_path,
        snapshot,
        Structured(task(src=role("刚才的饮料", 7, "specific"))),
        memory=memory,
    )
    assert out["handoff"]["commands"][0]["parameters"]["PickUp"]["entity_id"] == 7
    unrelated = run(
        tmp_path,
        snapshot,
        Structured(task(src=role("刚才的饮料", 5, "specific"))),
        memory=memory,
    )
    assert unrelated["reason"] == "specific_reference_unresolved"


def test_multisurface_in_another_room_keeps_intent(tmp_path, snapshot):
    snapshot["entities"][1]["support"] = "multiple_surfaces"
    out = run(tmp_path, snapshot, Structured(task()))
    place = out["handoff"]["commands"][0]["parameters"]["PlaceOn"]
    assert place["description"] == "把货物放到目标架"
    assert place["placement_mode"] == "visual" and place["needs_placement"]
    assert "placement_2d" not in place


def test_unproven_specific_id_and_cross_world_memory(tmp_path, snapshot):
    snapshot["entities"].append(entity(42, "目标架"))
    model = Structured(task(dst=role("目标架", 12, "specific")))
    out = run(
        tmp_path,
        snapshot,
        model,
        memory=[{"world_id": "other", "steps": [{"target": role("目标架", 12)}]}],
    )
    assert out["reason"] == "specific_reference_unresolved"
    assert model.data["operation_memory"] == []


def test_unrelated_regions_not_sent(tmp_path, snapshot):
    snapshot["entities"].append(entity(42, "秘密物品"))
    model = Structured(task())
    run(tmp_path, snapshot, model)
    assert {r["entity_id"] for r in model.data["objects"]} == {7, 12}


@pytest.mark.parametrize("standalone", [True, False])
@pytest.mark.parametrize("field", ["group_id", "description", "layer"])
def test_no_visual_fields_on_relation(tmp_path, snapshot, standalone, field):
    token = VISUAL.set(None if standalone else SimpleNamespace(engine=None))
    try:
        with pytest.raises(ValidationError):
            run(
                tmp_path,
                snapshot,
                Structured(task(**{field: 1 if field == "layer" else "extra"})),
            )
    finally:
        VISUAL.reset(token)


def test_grounded_current_instance_outranks_unqualified_peer(tmp_path, snapshot):
    for n, opened in [(12, "open"), (31, "closed")]:
        snapshot["entities"].append(entity(n + 100, "drawer", open_state=opened))
        snapshot["robots"]["r"]["visible_ids"].append(n + 100)

    class Fast:
        def parse(self, text, trace, *, visual):
            return {"operation": "PickAndPlace"}, ["token"]

        def ground(self, task, text, tokens, obs, arms, trace, *, visual):
            trace["robot_slots"] = {
                "missing": {},
                "operands": {"s": {"name": "货物"}, "d": {"name": "drawer"}},
            }
            return {"s": 7, "d": 112, "arm": "arm1", "m": "relation", "r": "inside"}

    token = VISUAL.set(SimpleNamespace(engine=Fast()))
    try:
        out = run(tmp_path, snapshot, None, images=[Image.new("RGB", (8, 8))])
    finally:
        VISUAL.reset(token)
    assert out["light_task"]
    dest = out["handoff"]["commands"][0]["parameters"]["PlaceOn"]
    assert dest["entity_id"] == 112 and dest["relation"] == "inside"


def test_clarification_keeps_goal_outside_camera(tmp_path, snapshot):
    proposal = Structured(
        task(dst=role("目标架", None, "any_matching", constraint="目标架"))
    )
    result = plan(
        model=proposal,
        folder=tmp_path,
        instruction="是的。",
        snapshot=snapshot,
        robot_id="r",
        arms=1,
        memory=[
            {"goal": "把货物放到目标架", "question": "是这个货物吗？", "steps": []}
        ],
        mode="real",
        images=[Image.new("RGB", (4, 4))],
        request_id="continued",
    )
    assert {row["entity_id"] for row in proposal.data["objects"]} == {7, 12}
    assert result["handoff"]["commands"][0]["parameters"]["PlaceOn"]["entity_id"] == 12


def test_quantities_require_literal_unit_evidence(tmp_path, snapshot):
    from jsonschema import Draft202012Validator

    from robot_agent_brain.world.planning import _schema

    extra = task(quantity_text="五厘米", distance_m=0.05)
    proposal = {"status": "ready", "skills": [extra]}
    assert not Draft202012Validator(_schema(1, "放到参照物左侧")).is_valid(proposal)
    instruction = "放到参照物左侧五厘米"
    Draft202012Validator(_schema(1, instruction)).validate(proposal)
    for distance in (0.05, 0.5):
        result = plan(
            model=Structured(
                task(relation="left", quantity_text="五厘米", distance_m=distance)
            ),
            folder=tmp_path,
            instruction=instruction,
            snapshot=snapshot,
            robot_id="r",
            arms=1,
            memory=[],
            mode="real",
            images=[],
            request_id="measure",
        )
        if distance == 0.05:
            assert (
                result["handoff"]["commands"][0]["parameters"]["PlaceOn"]["distance_m"]
                == 0.05
            )
        else:
            assert result["reason"] == "quantity_unconfirmed"
