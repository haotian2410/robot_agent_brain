"""No services, external controls or simulator mutations are needed by these tests."""

import json
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

import policy411
import protocol45
import pytest
from grounding.fast.runner import CameraReview
from grounding.review import contract
from grounding.workspace import ROOT
from PIL import Image

from robot_agent_brain.v4 import layout, light, light_truth, placement, truth, vision

TEXT = "把零件放到多层置物架从下数第二层靠右的空位"
OBJECTS = [
    {"id": 1, "name": "part", "kind": "part", "bbox_2d": [0, 0, 50, 70]},
    {
        "id": 2,
        "name": "rack",
        "kind": "rack",
        "bbox_2d": [200, 100, 940, 850],
        "support": "multiple_surfaces",
    },
]
VALUES = {"s": 1, "d": 2, "m": "visual", "desc": TEXT}


@pytest.fixture
def active():
    legacy = placement.VisualPlacementPlanner
    with policy411.activate():
        yield
    assert placement.VisualPlacementPlanner is legacy


def plan(objects=OBJECTS):
    return light.normalize(VALUES, "PickAndPlace", objects, 1, TEXT)


def test_bound_turn_and_light_request(active):
    req = light.parameters(TEXT, "PickAndPlace", OBJECTS, 1, "model", version="P2")
    assert "layer" not in json.dumps(req)
    assert "base_relation" not in json.dumps(vision.plan_schema(2))
    assert "layer" not in json.dumps(layout._schema([1, 2], 1))
    assert "layer" not in json.dumps(truth.visual_schema())
    for extra in ({"layer": 2}, {"r": "inside"}, {"r": "on"}, {"distance_m": 0.3}):
        with pytest.raises(ValueError):
            light.normalize(VALUES | extra, "PickAndPlace", OBJECTS, 1, TEXT)
    tx, bound = light_truth.as_turn(TEXT, plan(), OBJECTS, {1: 5, 2: 15}, 1)
    op = tx.task_intent.operations[0]
    assert op.visual_target.description == TEXT and op.placement_target.relation is None
    assert bound["skills"][0]["target"] == 15


@pytest.mark.parametrize("task", ["Open", "Close"])
def test_layer_is_still_required_for_multilevel_mechanism(active, task):
    obj = [{"id": 1, "kind": "drawer", "open": [False, task == "Close"]}]
    values = {"s": 1, "layer": 2}
    result = light.normalize(values, task, obj, 1, TEXT)
    assert vision.compile_preview(result, obj, 1)[0][0]["parameters"]["layer"] == 2
    with pytest.raises(ValueError):
        light.normalize({"s": 1}, task, obj, 1, TEXT)


@pytest.mark.parametrize(
    "relation", ["inside", "on", "front", "behind", "left", "right"]
)
def test_regular_unchanged(active, relation):
    data = {"s": 1, "d": 2, "m": "relation", "r": relation}
    objs = [OBJECTS[0], {"id": 2, "kind": "item"}]
    cmd, groups, _ = vision.compile_preview(
        light.normalize(data, "PickAndPlace", objs, 1, TEXT), objs, 1
    )
    assert not groups and cmd[0]["parameters"]["PlaceOn"] == {
        "target": 2,
        "relation": relation,
    }


def test_visual_does_not_unlock_a_closed_mechanism(active):
    objs = [OBJECTS[0], dict(OBJECTS[1], open_state="closed")]
    with pytest.raises(ValueError, match="open_required"):
        plan(objs)
    steps = plan()
    steps["skills"].insert(
        0, {"skill": "Open", "item": 2, "step": 1, "arm": "arm1", "layer": 2}
    )
    assert len(vision.compile_preview(steps, objs, 1)[0]) == 2


def test_near_keeps_reference_distinct_from_support(active):
    objs = [
        OBJECTS[0],
        {"id": 2, "kind": "item", "bbox_2d": [500, 500, 550, 550]},
        {"id": 3, "support": "surface", "bbox_2d": [0, 0, 1000, 1000]},
    ]
    obs = {"observation_id": "1", "objects": objs}
    args = {"s": 1, "d": 2, "r": "near", "m": "relation"}
    result = protocol45.compile_one(
        "PickAndPlace", args, obs, 1, "放在旁边", protocol45.mock_clear(obs, 1)
    )
    assert result["reference_id"] == 2 and result["parameters"]["d"] == 3
    assert result["requires_point"] and "r" not in result["parameters"]


def make_planner(tmp_path, answers):
    class Stub:
        calls = 0

        def _call(self, stage, prompt, parts, schema, **kwargs):
            assert len(parts) == 3
            payload = json.loads(parts[0]["text"])
            assert payload["instruction"] == TEXT
            assert not any(
                k in parts[0]["text"]
                for k in ('"layer"', '"surfaces"', '"base_relation"', '"inside"')
            )
            self.calls += 1
            return answers.pop(0)

    buf = BytesIO()
    Image.new("RGB", (320, 240)).save(buf, "PNG")
    view = vision.RealVisionProvider(buf.getvalue(), 5)
    obs = dict(
        view.meta,
        objects=[OBJECTS[0], dict(OBJECTS[1], surfaces=[{"layer": 6}]), {"id": 3}],
    )
    return placement.VisualPlacementPlanner(Stub(), tmp_path, view, obs, view.image)


def test_only_point_returned_and_bound_to_frame(active, tmp_path):
    planner = make_planner(tmp_path, [{"point_xy": [53, 900]}])
    rows, groups, _ = vision.compile_preview(plan(), OBJECTS, 1)
    planner.plan(groups, TEXT)
    dest = rows[0]["parameters"]["PlaceOn"]
    assert planner.model.calls == 1
    assert set(dest) == {"target", "placement_2d"}
    assert dest["placement_2d"]["image_sha256"] == planner.frame.meta["image_sha256"]
    assert dest["placement_2d"]["point_xy"] == [53, 900]
    assert dest["placement_2d"]["pixel_xy"] == [17, 215]


@pytest.mark.parametrize("point", [[True, 30], [3, 1001], [3], [], [-1, 3]])
def test_invalid_point(active, point, tmp_path):
    planner = make_planner(tmp_path, [])
    with pytest.raises(ValueError):
        planner.verify(
            [{"item_id": 1, "point_xy": point}], [({"item": 1, "target": 2}, None)]
        )


def test_group_order_identity_and_duplicate_pixel(active, tmp_path):
    points = [
        {"item_id": 3, "point_xy": [400, 500]},
        {"item_id": 1, "point_xy": [700, 900]},
    ]
    planner = make_planner(tmp_path, [{"placements": points}])
    members = [({"item": i, "target": 2}, {}) for i in (1, 3)]
    planner.plan({"set": members}, TEXT)
    assert members[0][1]["placement_2d"]["point_xy"] == [700, 900]
    assert planner.points[0]["item_id"] == 3
    with pytest.raises(ValueError, match="duplicate"):
        planner.verify(points, members)
    planner.observation["observation_id"] = "stale"
    with pytest.raises(ValueError, match="stale"):
        planner.verify(points, members)


@pytest.mark.parametrize("mode", ["real", "sim_vision"])
def test_camera_review_semantics_only(active, tmp_path, mode):
    photo = tmp_path / "frame.png"
    Image.new("RGB", (160, 120)).save(photo)
    logs = []

    def call(payload):
        info = json.loads(payload["messages"][1]["content"][0]["text"])
        assert "layer" not in info["roles"]["d"]
        logs.append(info)
        content = json.dumps(
            {
                k: ([250, 810] if k == "placement_xy" else None)
                for k in info["requested"]
            }
        )
        return {"choices": [{"message": {"content": content}}]}

    obs = [
        {
            "id": 1,
            "kind": "rack",
            "label": "置物架",
            "support": "multiple_surfaces",
            "bbox_2d": [150, 250, 600, 700],
        }
    ]
    with (
        TemporaryDirectory(dir=ROOT / "runtime") as scratch,
        CameraReview(
            "point",
            mode,
            root=Path(scratch),
            recognize=lambda path, local: obs,
            point_call=call,
        ) as cli,
    ):
        cli.heads.probe = lambda text, visual: {
            "single": {"authorized": "PickAndPlace"}
        }
        frame = cli.observe(photo, 1, "camera")
        cli.graph.feedback(
            "init", frame["observation_id"], "success", hands={"arm1": "empty"}
        )
        initial = cli.graph.snapshot()
        entry = cli.turn("把勺子放到置物架第二层", "test")
        assert entry["status"] == "review_required", entry
        assert cli.graph.snapshot() == initial
        assert not entry["dispatchable"] and not entry["executed"]
        assert len(logs) == 1 and logs[0]["instruction"] == entry["task_description"]
        assert contract.check_file(next(cli.dir.rglob("task.review.json"))) == entry
        params = entry["commands"][0]["parameters"]
        assert params["PickUp"]["needs_localization"]
        dest = params["PlaceOn"]
        assert "relation" not in dest and "layer" not in dest["target_semantics"]
        assert dest["placement_2d"]["point_xy"] == [250, 810]
