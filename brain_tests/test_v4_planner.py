import base64
import json
from io import BytesIO
from types import SimpleNamespace

import pytest
from PIL import Image

from robot_agent_brain.models.qwen_http import QwenHTTPProvider
from robot_agent_brain.models.task_understanding import TaskUnderstandingRequest
from robot_agent_brain.semantics.action_language import robot_arrangement
from robot_agent_brain.v4.catalog import TaskSkillCatalog as Catalog
from robot_agent_brain.v4.truth import restore
from robot_agent_brain.v4.vision import (
    RealVisionProvider,
    SimulationVisionProvider,
    compile_preview,
    plan_schema,
    preview,
)
from robot_agent_brain.web.protocol import PhotoTask, StartTask, digest
from robot_agent_brain.web.task_store import TaskStore


def rgb():
    f = BytesIO()
    Image.new("RGB", (100, 80)).save(f, "PNG")
    return f.getvalue()


def detected():
    return {
        "objects": [
            dict(ref="a", label="甲", kind="tool", bbox_2d=[50, 50, 99, 99]),
            dict(ref="b", label="乙", kind="tool", bbox_2d=[205, 200, 240, 240]),
            dict(ref="c", label="容器", kind="tray", bbox_2d=[300, 300, 950, 900]),
        ]
    }


def skill(name, item=1, step=1, **kwargs):
    return dict(skill=name, arm="arm1", item=item, step=step, **kwargs)


def plan(*ops):
    return dict(status="ready", skills=list(ops))


class Fake:
    def __init__(self, task, points=()):
        self.task, self.points = task, iter(points)
        self.calls = []

    def _call(self, stage, prompt, content, schema, **kw):
        self.calls.append(stage)
        data = json.loads(content[0]["text"])
        assert all(
            s not in str([data, prompt, schema])
            for s in (
                "SENTINEL",
                "asset_catalog",
                "scene_edit",
                "scene_layout",
                "scene_query",
            )
        )
        if stage == "observation_v8":
            return detected()
        if stage == "task_skills":
            return self.task
        return dict(
            observation_id=data["observation"]["observation_id"],
            group_id=data["group_id"],
            placements=[dict(item_id=i, point_xy=pt) for i, pt in next(self.points)],
        )


class LayoutFake(Fake):
    def __init__(self, answers, task=None, legacy_points=()):
        super().__init__(task, legacy_points)
        self.answers = iter(answers)
        self.selections = []

    def _call(self, stage, prompt, content, schema, **kw):
        data = json.loads(content[0]["text"])
        if stage == "placement-1" and "group_id" not in data:
            self.calls.append(stage)
            assert len(content) == 3 and "scene_edit" not in str([prompt, data, schema])
            self.selections.append(data.get("fixed_selection"))
            return next(self.answers)
        return super()._call(stage, prompt, content, schema, **kw)


def batch_points():
    return dict(
        status="layout",
        count=2,
        member_ids=[1, 2],
        support_id=3,
        placements=[
            dict(item_id=2, point_xy=[550, 550]),
            dict(item_id=1, point_xy=[350, 350]),
        ],
    )


@pytest.mark.parametrize("mode", ["real", "sim_vision", "sim_truth"])
def test_direct_layout_observation_order(mode, tmp_path):
    frame = RealVisionProvider(rgb(), 5)
    obs = None
    if mode == "sim_truth":
        obs = dict(
            frame.meta,
            objects=[dict(o, id=i) for i, o in enumerate(detected()["objects"], 1)],
        )
    model = LayoutFake([batch_points()])
    instruction = "请用机械臂把工具摆成一个向右倾斜的构图"
    assert robot_arrangement(instruction)
    folder = tmp_path / "layout"
    out = preview(model, folder, frame, instruction, mode=mode, observation=obs)
    assert model.calls == ([] if obs else ["observation_v8"]) + ["placement-1"]
    assert not out["dispatchable"] and not out["executed"] and out["visual_placement"]
    assert [s["item"] for s in out["task_skills"]] == [2, 1]
    commands = json.loads((folder / "commands.preview.json").read_text())["commands"]
    assert [r["parameters"]["PickUp"]["target"] for r in commands] == [2, 1]
    assert [
        r["parameters"]["PlaceOn"]["placement_2d"]["pixel_xy"] for r in commands
    ] == [[54, 43], [35, 28]]
    assert not (folder / "commands.json").exists()


@pytest.mark.parametrize(
    "reason", ["members_unclear", "insufficient_members", "support_unconfirmed"]
)
def test_no_unverified_layout(reason, tmp_path):
    model = LayoutFake([dict(status=reason)])
    out = preview(
        model, tmp_path / "case", RealVisionProvider(rgb(), 5), "Arrange the tools."
    )
    assert out["status"] == "clarify" and not out["task_skills"]
    assert model.calls == ["observation_v8", "placement-1"]


@pytest.mark.parametrize("point", [[550, 550], [1200, 250], [200, 250]])
def test_direct_layout_retry_cannot_change_members(tmp_path, point):
    bad = batch_points()
    bad["placements"][1]["point_xy"] = point
    frame = RealVisionProvider(rgb(), 5)
    model = LayoutFake([bad, batch_points()])
    preview(model, tmp_path / "ok", frame, "把工具等距排开")
    assert model.calls == ["observation_v8", "placement-1", "placement-1"]
    assert model.selections[-1] == dict(support_id=3, member_ids=[1, 2])
    changed = dict(
        batch_points(),
        member_ids=[1],
        count=1,
        placements=[batch_points()["placements"][1]],
    )
    for i, answer in enumerate([changed, dict(status="standard")]):
        folder = tmp_path / str(i)
        with pytest.raises(ValueError):
            preview(LayoutFake([bad, answer]), folder, frame, "把工具等距排开")
        assert not (folder / "commands.preview.json").exists()


@pytest.mark.parametrize(
    "text", ["用机械臂抓起摆成一排的工具", "Pick up the square block", "把甲放进容器里"]
)
def test_ordinary_action_no_placement_probe(text, tmp_path):
    model = Fake(plan(skill("PickUp")))
    preview(model, tmp_path / "result", RealVisionProvider(rgb(), 5), text)
    assert model.calls == ["observation_v8", "task_skills"]


def test_session_frozen_and_idempotent(tmp_path):
    db = TaskStore(tmp_path / "state")
    s = db.activate("test", runtime_mode="real")
    r = PhotoTask(
        browserID="test",
        sessionID=s,
        clientRequestID="i",
        camera_id=1,
        image_base64="data",
        command="Grab",
    )
    record, fresh = db.submit(r)
    assert fresh
    assert (
        db.submit(r.model_copy(update={"runtime_mode": "real"}))[0]["id"]
        == record["id"]
    )
    with pytest.raises(ValueError, match="runtime_mode_requires_new_session"):
        db.activate("test", s, runtime_mode="sim_truth")
    db.update(
        record["id"],
        "done",
        dict(
            status="ready",
            outcome="plan_ready",
            executed=False,
            task_skills=[skill("PickUp")],
        ),
    )
    db.close()
    db = TaskStore(tmp_path / "state")
    assert db.binding(s)["runtime_mode"] == "real"
    assert db.operation_memory(s, 2)[0]["executed"] is False
    assert "item" not in str(db.operation_memory(s, 2))
    a = db.activate("test")
    assert db.binding(a)["runtime_mode"] == "sim_truth" and not db.operation_memory(
        a, 2
    )
    st = StartTask(
        command="Q",
        scene={},
        browserID="test",
        sessionID=a,
        clientRequestID="i",
        sceneDigest="a" * 64,
    )
    assert "runtime_mode" not in db._payload(st)
    assert digest(db._payload(st)) == digest(
        db._payload(st.model_copy(update={"runtime_mode": "sim_truth"}))
    )
    with pytest.raises(ValueError, match="runtime_mode_requires_new_session"):
        db.submit(st.model_copy(update={"runtime_mode": "real"}))
    db.close()


@pytest.mark.parametrize("mode", ["real", "sim_vision"])
def test_photo_isolation_and_mode(mode, tmp_path):
    model = Fake(plan(skill("PickAndPlace", target=3, relation="inside")))
    frame = SimpleNamespace(camera_id=5, rgb=rgb(), instance_boxes=["SENTINEL"])
    provider = (
        SimulationVisionProvider.from_frame(frame)
        if mode == "sim_vision"
        else RealVisionProvider(frame.rgb, 5)
    )
    out = preview(model, tmp_path / "result", provider, "搬运", mode=mode)
    assert model.calls == ["observation_v8", "task_skills"]
    assert not out["executed"] and not out["dispatchable"]
    assert (
        "item" in out["semantic_steps"][0]
        and "id" not in out["semantic_steps"][0]["item"]
    )
    assert not (tmp_path / "result/commands.json").exists()
    assert out["observation_id"] != RealVisionProvider(rgb(), 5).meta["observation_id"]


def test_notification():
    event = {
        "data": {
            "images": [
                dict(id=5, rgb=dict(data_base64=base64.b64encode(rgb()).decode()))
            ]
        }
    }
    assert RealVisionProvider.notification(event, 5).rgb == rgb()
    with pytest.raises(ValueError):
        RealVisionProvider.notification(event, 9)
    with pytest.raises(ValueError):
        SimulationVisionProvider.from_frame(SimpleNamespace(camera_id=5, rgb=None))


@pytest.mark.parametrize(
    "bad",
    [
        [],
        [(1, [500, 500])],
        [(1, [501, 501]), (2, [500, 500])],
        [(1, [500, 500]), (3, [550, 550])],
        [(1, [280, 280]), (2, [501, 501])],
        [(1, [350, 400]), (2, [990, 1001])],
    ],
)
def test_group_closed_and_only_one_repair(bad, tmp_path):
    ops = [
        skill(
            "PickAndPlace",
            item=i,
            target=3,
            relation="visual_placement",
            description="curve",
            group_id="X",
        )
        for i in (1, 2)
    ]
    good = [(2, [550, 550]), (1, [350, 350])]
    # Mixed requests keep the task graph and its order.
    instruction = "先打开机构，再把工具排成一组"
    model = LayoutFake([dict(status="standard")], plan(*ops), [bad, good])
    frame = RealVisionProvider(rgb(), 5)
    if not bad:
        with pytest.raises(ValueError, match="support_region_unconfirmed"):
            preview(model, tmp_path / "first", frame, instruction)
        return
    result = preview(model, tmp_path / "first", frame, instruction)
    assert (
        model.calls
        == [
            "observation_v8",
            "placement-1",
            "task_skills",
            "placement-1",
            "placement-1",
        ]
        and result["visual_placement"]
    )
    data = json.loads((tmp_path / "first/commands.preview.json").read_text())
    point = data["commands"][0]["parameters"]["PlaceOn"]["placement_2d"]
    assert (
        point["pixel_xy"] == [35, 28]
        and point["observation_id"] == frame.meta["observation_id"]
    )
    with pytest.raises(Exception):
        preview(
            LayoutFake([dict(status="standard")], plan(*ops), [bad, bad]),
            tmp_path / "bad",
            frame,
            instruction,
        )
    assert (
        not (tmp_path / "bad/manifest.json").exists()
        and not (tmp_path / "bad/commands.preview.json").exists()
    )


@pytest.mark.parametrize("state", ["closed", "open", "unknown"])
def test_mechanism_and_held(state):
    obs = [dict(id=1), dict(id=2), dict(id=3, kind="drawer", open_state=state)]
    put = skill("PickAndPlace", target=3, relation="inside")
    rows, _, predicted = compile_preview(
        plan(skill("Open", 3), put, skill("Close", 3)), obs, 1
    )
    assert len(rows) == (2 if state == "open" else 3)
    assert predicted["open_state"][3] == "closed" and obs[2]["open_state"] == state
    if state != "open":
        with pytest.raises(ValueError, match="open_required"):
            compile_preview(plan(put), obs, 1)
    else:
        rows, _, _ = compile_preview(plan(put), obs, 1, {"arm1": 1})
        assert rows[0]["skill_name"] == "PlaceOn"


def test_catalog_arm_state():
    assert {s.name for s in Catalog.available(2)} == set(Catalog.by_name)
    assert "PourWater" not in str(plan_schema(1))
    obs = [dict(id=1), dict(id=2)]
    rows, _, pred = compile_preview(plan(skill("Pour", target=2)), obs, 1, {"arm1": 1})
    assert len(rows) == 1 and pred["hands"]["arm1"] == 1
    with pytest.raises(ValueError, match="hand_occupied"):
        compile_preview(plan(skill("PickUp", 2)), obs, 1, {"arm1": 1})


def test_v4_wire_roundtrip():
    model = QwenHTTPProvider(
        "http://127.0.0.1:8080/v1",
        "test",
        fusion_router_url="http://localhost:8100/v1",
        live_catalog=False,
    )
    req = TaskUnderstandingRequest(
        instruction="把苹果放到托盘里", route_hint="robot_task", step_references={}
    )
    req._v4 = {"arms": 1, "hands": {}}
    draft = model.build_understanding_request(req)
    assert "PickAndPlace" in str(draft.schema)
    assert "scene_context" not in draft.content and "asset_catalog" not in draft.content
    raw = dict(
        v="u.roles.v15",
        s="accepted",
        k="robot_task",
        e=[
            dict(id="a", n="apple", c="object", al=["苹果"], ct=1),
            dict(id="b", n="tray", c="container", al=["托盘"], ct=1),
        ],
        o=[
            dict(
                op="PickAndPlace",
                sr="a",
                ds="b",
                pt=dict(ki="container_interior", rl="inside"),
                dp=[],
            )
        ],
    )
    restored, _, _ = restore(raw, draft.schema, req._v4)
    assert (
        restored["o"][0]["op"] == "pick_and_place"
        and raw["o"][0]["op"] == "PickAndPlace"
    )


@pytest.mark.parametrize(
    "phrase,expected",
    [
        ("用机械臂把已有香蕉摆成S型", True),
        ("让机器人把饮料整齐摆到货架上", True),
        ("把香蕉摆成S型", False),
        ("用十个苹果摆一个心形", False),
        ("把香蕉移动到苹果左边", False),
        ("把香蕉放进篮子里", False),
        ("不要用机械臂把苹果排成一排", False),
    ],
)
def test_visual_actor(phrase, expected):
    assert bool(robot_arrangement(phrase)) == expected


def test_preview_only_restart_does_not_quarantine(tmp_path):
    db = TaskStore(tmp_path / "state")
    s = db.activate("photo", runtime_mode="real")
    task = PhotoTask(
        browserID="photo",
        sessionID=s,
        clientRequestID="x",
        camera_id=1,
        image_base64="data",
        command="Grab",
    )
    record, _ = db.submit(task)
    db.close()
    db = TaskStore(tmp_path / "state")
    assert not db.binding(s)["uncertain"]
    assert db.get(record["id"])["result"]["executed"] is False
    assert db.activate("photo", s) == s
    db.close()


def test_frame_bound_holding_and_reuse(tmp_path):
    frame = RealVisionProvider(rgb(), 5)
    model = Fake(plan(skill("PickAndPlace", target=3, relation="inside")))
    with pytest.raises(ValueError, match="stale_hand_evidence"):
        preview(
            model,
            tmp_path / "old",
            frame,
            "put",
            confirmed_hands={"observation_id": "old", "hands": {"arm1": 1}},
        )
    preview(
        model,
        tmp_path / "new",
        frame,
        "put",
        confirmed_hands={
            "observation_id": frame.meta["observation_id"],
            "hands": {"arm1": 1},
        },
    )
    data = json.loads((tmp_path / "new" / "commands.preview.json").read_text())
    assert [r["skill_name"] for r in data["commands"]] == ["PlaceOn"]
    assert not data["executed"] and not data["dispatchable"]


@pytest.mark.parametrize(
    "hands,skills",
    [
        ({}, ["PickUp", "PickUp", "Pour"]),
        ({"arm1": 1}, ["PickUp", "Pour"]),
        ({"arm1": 1, "arm2": 2}, ["Pour"]),
    ],
)
def test_pour_reuses_hands(hands, skills):
    rows, _, pred = compile_preview(
        plan(skill("PourWater", target=2)), [dict(id=1), dict(id=2)], 2, hands
    )
    assert [r["skill_name"] for r in rows] == skills
    assert pred["hands"] == {"arm1": 1, "arm2": 2}
    assert all(r["source_step"] == 1 for r in rows)


def test_open_without_measured_state():
    rows, _, state = compile_preview(
        plan(skill("Open", 1)), [dict(id=1, kind="cabinet")], 1
    )
    assert len(rows) == 1 and state["open_state"][1] == "open"
    assert all(
        not x.control_mapping(mode, 2)
        for x in Catalog.entries
        for mode in ("real", "sim_vision")
    )


def test_memory_revision_schema_tracks_current_turn(tmp_path):
    class Conversation(Fake):
        def _call(self, stage, prompt, content, schema, **kw):
            if stage == "task_skills":
                assert (
                    schema["properties"]["user_turn"]["const"]
                    == "Cancel the pending plan"
                )
                return {
                    "user_turn": "Cancel the pending plan",
                    "decision": {"status": "cancel", "skills": []},
                }
            return super()._call(stage, prompt, content, schema, **kw)

    result = preview(
        Conversation(None),
        tmp_path / "turn",
        RealVisionProvider(rgb(), 5),
        "Cancel the pending plan",
        memory=[{"goal": "Move a tool", "executed": False}],
    )
    assert result["status"] == "cancel" and not result["task_skills"]
    assert not (tmp_path / "turn" / "commands.json").exists()


def test_truth_role_specific_grammar():
    model = QwenHTTPProvider(
        "http://127.0.0.1:8080/v1",
        "test",
        fusion_router_url="http://localhost:8100/v1",
        live_catalog=False,
    )
    req = TaskUnderstandingRequest(
        instruction="放进容器",
        route_hint="robot_task",
        step_references={},
        preserve_omissions=True,
    )
    req._v4 = {"arms": 1, "hands": {"single": "tool"}}
    schema = model.build_understanding_request(req).schema
    choices = schema["$defs"]["RobotOperationWire"]["anyOf"]
    places = [
        br for br in choices if "PlaceOn" in br["properties"]["op"].get("enum", [])
    ]
    assert len(places) == 1 and {"t", "ds"} <= set(places[0]["required"])
    assert "layer" not in places[0]["properties"]


def test_legacy_camera_scene_does_not_require_scene_config(monkeypatch):
    from robot_agent_brain.v4 import truth

    monkeypatch.setattr(
        truth, "SceneIndex", lambda scene: SimpleNamespace(arm_root_ids=lambda: {2})
    )
    assert truth.scene_arm_count(SimpleNamespace(raw_document=lambda: {})) == 1
    assert (
        truth.scene_arm_count(
            SimpleNamespace(raw_document=lambda: {"scene_config": {"arm_count": 2}})
        )
        == 2
    )
