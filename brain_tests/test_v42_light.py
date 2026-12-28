"""V4.2 contract tests. No network, live browser or controller required."""

from threading import Event
from types import SimpleNamespace as NS

import pytest
import test_direct_robot_router as original_router
from test_v4_planner import Fake, plan, rgb, skill

from robot_agent_brain.context_v3.manifest import direct, entry
from robot_agent_brain.context_v3.manifest.view import build
from robot_agent_brain.models.route_readout import LABELS
from robot_agent_brain.v4.light import LightPlanner, normalize, parameters
from robot_agent_brain.v4.light_truth import as_turn, verify_compiled
from robot_agent_brain.v4.placement import VisualPlacementPlanner
from robot_agent_brain.v4.task_head import TASK_LABELS, classify, embedding_request
from robot_agent_brain.v4.vision import (
    RealVisionProvider,
    SimulationVisionProvider,
    compile_preview,
    preview,
)
from robot_agent_brain.web.protocol import PhotoTask
from robot_agent_brain.web.task_store import TaskStore

direct_fixture = original_router.case

OBJECTS = [
    dict(id=1, name="ball"),
    dict(id=2, name="bin"),
    dict(id=3, name="drawer", open=[False, True]),
]


@pytest.mark.parametrize("visual", [False, True])
@pytest.mark.parametrize("name", TASK_LABELS)
def test_isolation(visual, name):
    import numpy as np

    seen = []

    def head(labels, winner):
        def scores(x):
            seen.append(x)
            return np.array([[float(k == winner) for k in labels]])

        return NS(scores=scores)

    text = "user message"
    batch = embedding_request("test", [text], visual)
    assert ("场景编辑" in batch["input"][0]) != visual
    assert text in batch["input"][0]
    x = object()
    out = classify(
        x, head(TASK_LABELS, name), 0.2, None if visual else head(LABELS, "scene_edit")
    )
    assert out[0]["task"] == (name if visual else "standard")
    assert seen == [x] * (1 if visual else 2)


@pytest.mark.parametrize("arms", [1, 2])
@pytest.mark.parametrize("task", TASK_LABELS[:-1])
def test_schema_is_skill_scoped(task, arms):
    body = parameters("x", task, OBJECTS, arms, "test")
    assert not body["chat_template_kwargs"]["enable_thinking"]
    assert all(k not in str(body) for k in TASK_LABELS[:-1] if k != task)
    with pytest.raises(ValueError, match="model_abstained"):
        normalize({"status": "fallback"}, task, OBJECTS, arms, "x")


@pytest.mark.parametrize(
    "patch",
    [
        dict(s=True),
        dict(s=0),
        dict(s=23),
        dict(d=1),
        dict(d=3),
        dict(s=[1]),
        dict(arm="arm2"),
        dict(m="visual"),
        dict(layer=1),
        dict(extra=1),
        dict(r="unknown"),
    ],
)
def test_bad_arguments_cannot_compile(patch):
    with pytest.raises(ValueError):
        normalize(
            dict(dict(s=1, d=2, m="relation", r="inside"), **patch),
            "PickAndPlace",
            OBJECTS,
            1,
            "x",
        )


def test_visual_and_relation_both_use_frame_ids():
    obs = [*OBJECTS, dict(id=4, name="storage", support="multiple_surfaces")]
    v = dict(s=1, d=4, m="visual", desc="free space", r="on", layer=2)
    ir = normalize(v, "PickAndPlace", obs, 1, "put on level 2")
    rows, groups, _ = compile_preview(ir, obs, 1)
    assert rows[0]["parameters"]["PlaceOn"]["target"] == 4
    assert groups["position-1"][0][0]["layer"] == 2
    with pytest.raises(ValueError, match="visual_required"):
        normalize(dict(s=1, d=4, m="relation", r="on"), "PickAndPlace", obs, 1, "x")
    turn, bound = as_turn("put on level 2", ir, obs, {1: 70, 4: 40}, 1)
    assert turn.task_intent.entities[1].view_index == 3
    assert bound["skills"][0]["target"] == 40
    assert ir["skills"][0]["target"] == 4


def test_position_evidence():
    p = VisualPlacementPlanner.__new__(VisualPlacementPlanner)
    p.points = []
    p.frame = NS(image=NS(size=(100, 100)))
    p.table = {4: dict(id=4, bbox_2d=[0, 0, 800, 800], support="multiple_surfaces")}
    members = [(dict(item=1, target=4, layer=2), {})]
    xy = dict(item_id=1, point_xy=[200, 350], layer=2)
    for bad in [
        {},
        {"surface_bbox": [0, 0, 800, 800]},
        {"surface_bbox": [0, 0, 300, 300]},
        {"layer": 1},
        {"support_id": 2},
    ]:
        with pytest.raises(ValueError):
            p.verify([{**xy, **bad}], members)
    p.table[4]["surfaces"] = [dict(layer=2, bbox_2d=[150, 300, 250, 400])]
    p.verify([xy], members)
    assert xy["pixel_xy"] == [20, 35]


@pytest.mark.parametrize("task,layer", [("Open", 1), ("Close", 2)])
def test_mechanism_state(task, layer):
    t = normalize(dict(s=3, layer=layer), task, OBJECTS, 1, "x")
    assert compile_preview(t, OBJECTS, 1)[0][0]["parameters"]["layer"] == layer
    for bad in [{}, {"layer": 3}, {"layer": 3 - layer}]:
        with pytest.raises(ValueError):
            normalize(dict(s=3, **bad), task, OBJECTS, 1, "x")


def test_direction_and_units():
    t = "放到左边10厘米"
    values = dict(s=1, d=2, m="relation", r="left", distance_m=0.1)
    ir = normalize(values, "PickAndPlace", OBJECTS, 1, t)
    turn, bound = as_turn(t, ir, OBJECTS, {1: 70, 2: 80}, 1)
    assert (
        turn.task_intent.operations[0].placement_target.offset.measurement.metres == 0.1
    )
    with pytest.raises(ValueError, match="distance"):
        as_turn("放到左边20厘米", ir, OBJECTS, {1: 70, 2: 80}, 1)
    with pytest.raises(ValueError, match="changed"):
        verify_compiled(
            dict(arm="arm1", parameters=dict(PickUp=dict(target=71))), bound
        )


@pytest.mark.parametrize("mode", ["real", "sim_vision"])
@pytest.mark.parametrize("state", ["empty", "pending", "unknown", "busy", "fallback"])
def test_parallel_vision(mode, state, tmp_path):
    start = Event()

    class Camera(RealVisionProvider if mode == "real" else SimulationVisionProvider):
        def evidence(self, *a):
            if state in ("empty", "fallback"):
                assert start.wait(3)
            return super().evidence(*a)

    class Light:
        def probe(self, text, vision):
            assert vision and text == "抓起甲"
            start.set()
            return "PickUp", None

        def fill(self, text, task, objects, arms):
            assert objects[0]["label"] == "甲" and task == "PickUp"
            return (None if state == "fallback" else plan(skill("PickUp"))), None

    camera = Camera(rgb(), 3)
    model = Fake(plan(skill("PickUp")))
    model.light = Light()
    hands = (
        None
        if state == "unknown"
        else dict(
            observation_id=camera.meta["observation_id"],
            hands={"arm1": 1 if state == "busy" else None},
        )
    )
    memory = [dict(goal="继续", executed=False)] if state == "pending" else []
    if memory:
        model.task = dict(user_turn="抓起甲", decision=plan(skill("PickUp")))
    result = preview(
        model,
        tmp_path / "case",
        camera,
        "抓起甲",
        mode=mode,
        memory=memory,
        confirmed_hands=hands,
    )
    assert start.is_set() == (state in ("empty", "fallback"))
    assert ("task_skills" in model.calls) == (state != "empty")
    assert not result["dispatchable"] and not result["executed"]


def test_no_injected_truth(tmp_path):
    f = SimulationVisionProvider(rgb(), 3)
    with pytest.raises(ValueError, match="vision_requires"):
        preview(
            Fake(None), tmp_path / "x", f, "x", mode="sim_vision", observation=f.meta
        )


def test_photo_idempotency():
    data = dict(
        sessionID="A",
        browserID="b",
        clientRequestID="r",
        command="x",
        camera_id=3,
        image_base64="abc",
    )
    assert "new_task" not in TaskStore._payload(PhotoTask(**data))
    assert TaskStore._payload(PhotoTask(**data, new_task=True))["new_task"]


@pytest.mark.parametrize(
    "state", ["empty", "cancelled", "completed", "waiting_user", "planned_only"]
)
@pytest.mark.parametrize("fresh", [True, False])
@pytest.mark.parametrize("guard", ["free", "lease", "holding", "unknown"])
def test_memory_gate(direct_fixture, state, fresh, guard):
    _, s, req, _ = direct_fixture
    req.new_task = fresh
    view = build(s, "A", req.command, "r1", fresh=fresh)
    view.state.state = state
    if guard == "lease":
        s.platform.lease_state = "unknown"
    if guard == "holding":
        s.holding_object = 7
    if guard == "unknown":
        s.arm_states = NS(arms={"left": NS(state_known=False)})
    assert bool(direct.skip_reason(s, req, view)) == (
        guard != "free" or (not fresh and state in {"waiting_user", "planned_only"})
    )


def test_abstention_returns_to_standard_once(direct_fixture):
    svc, s, req, calls = direct_fixture
    provider = svc.app.provider
    provider.light = NS(
        cfg=NS(light_weights="on"),
        probe=lambda *_: ("PickUp", None),
        fill=lambda *a: (
            None,
            ({"reason": "model_abstained", "stage": "task_parameters"}, {}, None),
        ),
    )
    provider.calls = []
    provider._record_evidence = lambda *a: None
    svc.config.light_weights = "on"
    entry.prepare(svc, s, req)
    assert [item[0] for item in calls] == ["CD", "JEV"]
    assert len(provider.calls) == 1 and "direct_turn" not in s.fusion_context


def test_template_hash_and_confusion_are_independent():
    import numpy as np

    from robot_agent_brain.v4.task_head import template_sha

    assert template_sha(False) != template_sha(True)
    candidate = NS(scores=lambda x: np.array([[0.53, 0.49, 0, 0, -0.2]]))
    assert classify(None, candidate, 0.2)[0]["task"] == "standard"


def test_service_unavailable_falls_back(monkeypatch):
    import httpx

    def broken(*args, **kwargs):
        raise httpx.ConnectError("service down")

    monkeypatch.setattr(httpx.Client, "post", broken)
    cfg = NS(
        light_url="http://127.0.0.1:8110/v1",
        light_weights=None,
        light_visual_weights=None,
        light_model="test",
    )
    light = LightPlanner(cfg, None)
    proposal, (log, _, _) = light.fill("attempt", "PickUp", OBJECTS, 1)
    assert proposal is None and log["error"] == "ConnectError"


def test_compiler_preserves_direction_and_angle():
    ir = normalize(
        dict(s=1, d=2, r="front", m="relation"), "PickAndPlace", OBJECTS, 1, "move"
    )
    with pytest.raises(ValueError, match="light_relation_changed"):
        verify_compiled(
            dict(
                arm="arm1",
                parameters=dict(
                    PickUp=dict(target=1), PlaceOn=dict(target=2, relation="right")
                ),
            ),
            ir,
        )
    with pytest.raises(ValueError, match="mechanism_not_observed"):
        normalize(dict(s=1), "Open", OBJECTS, 1, "open")


def test_camera_version_is_not_a_hint(monkeypatch):
    from robot_agent_brain.v4 import runtime

    scene = NS(scene_id=1, scene_version=8, scene_sub_version=3)
    monkeypatch.setattr(
        runtime,
        "rgb_frame",
        lambda *a, **kw: NS(scene_id=1, scene_version=8, scene_sub_version=2),
    )
    with pytest.raises(ValueError, match="stale_projection"):
        runtime.projected_frame(NS(platform=None, scene=scene))


def test_full_model_visual_field_never_becomes_an_ordinary_placement():
    from robot_agent_brain.contracts.task_intent import Operation
    from robot_agent_brain.v4.compiler import compile_single
    from robot_agent_brain.v4.truth import restore, visual_schema
    from robot_agent_brain.v4.vision import array, obj

    spec = dict(group_id="g", description="on the second shelf", layer=2)
    branch = obj(
        dict(op={"const": "PickAndPlace"}, visual_target=visual_schema()), "op"
    )
    schema = obj(dict(o=array(branch)), "o")
    targets = {}
    raw, _, _ = restore(
        dict(o=[dict(op="PickAndPlace", visual_target=spec)]),
        schema,
        {},
        visual_targets=targets,
    )
    assert targets == {1: spec} and raw["o"] == [{"op": "pick_and_place"}]
    op = Operation(
        operation_id="op-1",
        task_type="pick_and_place",
        source="a",
        destination="b",
        placement_target=dict(kind="support_surface", reference="b", relation="on"),
        visual_target=targets[1],
    )
    with pytest.raises(ValueError, match="visual_preview_only"):
        compile_single("req", NS(operations=[op]), None, None)


def test_revised_role_drops_old_local_index_and_preserves_other_roles():
    from robot_agent_brain.context_v3.manifest.edits import _clear_choice
    from robot_agent_brain.contracts.task_intent import TaskEntity

    source = TaskEntity(entity_id="a", category="object", scene_object_ids=[17], view_index=0)
    dest = TaskEntity(entity_id="b", category="object", scene_object_ids=[18], view_index=1)
    p = NS(bindings={"a": [17], "b": [18]}, roles={}, unresolved=None, origin=NS(groups={}))
    _clear_choice(p, "source", source)
    assert source.view_index is None and not source.scene_object_ids
    assert dest.view_index == 1 and dest.scene_object_ids == [18]
    assert p.bindings == {"b": [18]}


def test_reference_is_not_evidence_of_holding():
    from robot_agent_brain.v4.truth import project
    schema = {"$defs": {"RobotOperationWire": {"anyOf": []}}}
    facts = {"arms": 1, "hands": {}}
    prompt, data, _ = project("", {"step_references": {"source": "bound"}}, schema, facts)
    assert "已绑定引用只说明对象身份" in prompt and "PickAndPlace" in prompt
    assert data["observation"]["hands"] == {}
    ordinary, _, _ = project("", {}, schema, facts)
    assert "已绑定引用只说明对象身份" not in ordinary
