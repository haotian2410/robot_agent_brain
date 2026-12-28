"""Regression checks at public graph, camera and progress boundaries."""

from contextlib import closing
from types import SimpleNamespace

import pytest
from jsonschema import ValidationError

from brain_tests import test_world_planning, test_world_store
from brain_tests.test_camera_main import profile
from brain_tests.test_world_graph_first import Fixture, frame
from brain_tests.test_world_planning import Structured, role, run, task
from brain_tests.test_world_store import apply, obj, observe
from robot_agent_brain.web.protocol import PhotoTask
from robot_agent_brain.web.recovery import recover
from robot_agent_brain.web.task_store import TaskStore
from robot_agent_brain.world.planning import plan
from robot_agent_brain.world.runtime import graph_bundle
from robot_agent_brain.world.service import configure
from robot_agent_brain.world.store import WorldError

snapshot = test_world_planning.snapshot
store = test_world_store.store


@pytest.mark.parametrize("value", [50, 170])
def test_feedback_each_turn(tmp_path, value):
    worlds = configure(profile(tmp_path))
    wid = worlds.bind("real", "a")
    calls = []

    class Camera(Fixture):
        def _call(self, stage, *args, **kwargs):
            result = super()._call(stage, *args, **kwargs)
            if stage == "inventory" and len(calls) == 2:
                result["objects"].reverse()
            return result

    model = Camera()

    def read(meta):
        calls.append(meta["observation_id"])
        return {
            "observation_id": calls[-1],
            "hands": {"arm1": None if len(calls) == 1 else 1 if value == 50 else 2},
        }

    for n, v in enumerate([50, value]):
        result = graph_bundle(
            worlds,
            wid,
            "real",
            model,
            tmp_path / f"req{n}",
            lambda value=v: frame(value),
            1,
            "place parcel on stand",
            [],
            hand_reader=read,
        )
    assert len(calls) == 2
    assert model.calls.count("inventory") == (1 if value == 50 else 2)
    assert worlds.store.snapshot(wid)["robots"]["local"]["hands"] == {"arm1": 1}
    assert result["handoff"]["commands"][0]["skill_name"] == "PlaceOn"
    before = worlds.store.snapshot(wid)
    with pytest.raises(WorldError, match="stale_hand_evidence"):
        graph_bundle(
            worlds,
            wid,
            "real",
            model,
            tmp_path / "bad",
            frame,
            1,
            "place parcel",
            [],
            hand_reader=lambda _: {"observation_id": calls[0], "hands": {"arm1": None}},
        )
    assert worlds.store.snapshot(wid) == before


@pytest.mark.parametrize(
    "op,goal,replacement",
    [
        (
            task(relation="left", quantity_text="十厘米", distance_m=0.1),
            "放在左边十厘米",
            "改为五厘米",
        ),
        (task("Open", quantity_text="30度", angle_deg=30), "打开30度", "改到20度"),
    ],
)
def test_revision_scope(tmp_path, snapshot, op, goal, replacement):
    prior = {"goal": goal, "steps": [op]}

    def attempt(instruction, history):
        return plan(
            model=Structured(dict(op, arm="arm2")),
            folder=tmp_path,
            instruction=instruction,
            snapshot=snapshot,
            robot_id="r",
            arms=2,
            memory=history,
            mode="real",
            images=[],
            request_id="rev",
        )

    assert attempt("改用右手", [prior])["task_skills"] == [
        dict(op, arm="arm2", item=7, **({"target": 12} if "target" in op else {}))
    ]
    for instruction, history in [
        (replacement, [prior]),
        ("改用右手", [dict(prior, completed=True)]),
        ("改用右手", [prior, {"goal": "另一任务", "steps": [task()]}]),
    ]:
        with pytest.raises(ValidationError):
            attempt(instruction, history)


def test_virtual_release(tmp_path, snapshot):
    snapshot["robots"]["r"]["hands"]["arm1"] = 7
    snapshot["entities"][0]["location"] = {
        "relation": "held_by",
        "robot_id": "r",
        "arm": "arm1",
    }
    snapshot["entities"][1]["open_state"] = "closed"
    result = run(
        tmp_path,
        snapshot,
        Structured(
            task("PlaceOn", dst=role("桌面", 5)),
            task("Open", src=role("目标架", 12), step=2),
            task(step=3, relation="inside"),
        ),
    )
    assert [c["skill_name"] for c in result["handoff"]["commands"]] == [
        "PlaceOn",
        "Open",
        "PickAndPlace",
    ]


def test_distinct_new_instance(store):
    observe(store, obj(1, "cup"))
    second = {**obj(2, "cup"), "bbox_2d": [700, 300, 800, 420]}
    assert observe(store, second, obj(1, "cup")) == {"1": 1, "2": 2}
    assert not store.snapshot("home")["robots"]["X"]["pending"]


@pytest.mark.parametrize("kind", ["drawer", "cabinet", "tray"])
def test_omitted_state(tmp_path, snapshot, kind):
    snapshot["entities"][1]["kind"] = kind
    out = run(tmp_path, snapshot, Structured(task(relation="inside")))
    commands = out["handoff"]["commands"]
    assert [c["skill_name"] for c in commands] == (
        ["Open"] if kind != "tray" else []
    ) + ["PickAndPlace"]
    if kind != "tray":
        assert commands[1]["depends_on"] == ["1"]


def test_transport_tree(store):
    box = obj(1, "box")
    cup = obj(2, "cup", location={"relation": "inside", "target_local_id": 1})
    nested = obj(
        3, "lid", location={"relation": "on", "target_local_id": 2, "nav_ref": "old"}
    )
    neighbor = obj(4, "plate", location={"relation": "left", "target_local_id": 1})
    observe(store, box, cup, nested, neighbor, region_id="kitchen")
    apply(store, "grasp_confirmed", arm="arm1", entity_id=1)
    apply(store, "navigation_confirmed", region_id="study")
    locations = [x["location"] for x in store.snapshot("home")["entities"]]
    assert [loc["region_id"] for loc in locations] == ["study"] * 3 + ["kitchen"]
    assert not locations[2].get("nav_ref")
    assert observe(store, dict(box, entity_id=1), cup) == {"1": 1, "2": 2}
    assert len(store.snapshot("home")["entities"]) == 4


@pytest.mark.parametrize("failed", [False, True])
def test_receipts_on_demand(tmp_path, failed):
    worlds = configure(profile(tmp_path))
    db = tmp_path / "tasks.db"
    with closing(TaskStore(db)) as tasks:
        sid = tasks.activate("test", runtime_mode="real")
    wid = worlds.bind("real", sid)
    result = graph_bundle(
        worlds,
        wid,
        "real",
        Fixture(),
        tmp_path / "request",
        frame,
        1,
        "place parcel on stand",
        [],
    )
    with closing(TaskStore(db)) as tasks:
        row, created = tasks.submit(
            PhotoTask(
                browserID="test",
                sessionID=sid,
                clientRequestID="plan",
                camera_id=2,
                image_base64="data",
                command="place parcel on stand",
            )
        )
        assert created and tasks.update(
            row["id"], "done", dict(result, outcome="plan_ready")
        )

    def status():
        snap = worlds.store.snapshot(wid)
        with closing(TaskStore(db)) as tasks:
            _, answer = recover(
                SimpleNamespace(worlds=worlds, tasks=tasks),
                {
                    "session": sid,
                    "id": row["id"] + 1,
                    "payload": {"command": "任务完成了吗"},
                    "response_language": "zh-CN",
                },
                "real",
            )
        assert worlds.store.snapshot(wid) == snap
        assert not answer["executed"] and not answer["dispatchable"]
        if answer["recovery"]["state"] == "control_completed":
            assert "尚未验收" in answer["reply"]
        return answer["recovery"]["state"]

    def event(kind, **changes):
        worlds.store.apply(
            wid,
            {
                "source": "control",
                "robot_id": "local",
                "request_id": "request",
                "command_id": "1",
                "event_id": kind,
                "base_revision": worlds.store.snapshot(wid)["world_revision"],
                "event_type": kind,
                "changes": changes,
            },
        )

    assert status() == "planned_only"
    event("grasp_confirmed", entity_id=1, arm="arm1")
    assert status() == "control_partial"
    if failed:
        event("execution_failed", reason="failed")
        assert status() == "control_failed"
    else:
        event("placement_confirmed", entity_id=1, arm="arm1", relation="on", target=2)
        assert status() == "control_completed"


def test_regrasp_supersedes_predicted_location(tmp_path, snapshot):
    out = run(tmp_path, snapshot, Structured(task(), task("PickUp", step=2)))
    assert out["predicted"]["hands"] == {"arm1": 7}
    assert out["predicted"]["locations"] == {}


def test_open_once_before_two_transfers(tmp_path, snapshot):
    snapshot["entities"][1]["kind"] = "抽屉"
    snapshot["entities"][2] = test_world_planning.entity(5, "文具")
    out = run(
        tmp_path,
        snapshot,
        Structured(
            task(relation="inside"),
            task(src=role("文具", 5), relation="inside", step=2),
        ),
    )
    assert [c["skill_name"] for c in out["handoff"]["commands"]] == [
        "Open",
        "PickAndPlace",
        "PickAndPlace",
    ]


def test_overlapping_second_detection_stays_pending(store):
    observe(store, obj(1, "cup"))
    uncertain = {**obj(2, "cup"), "bbox_2d": [65, 30, 125, 90]}
    assert observe(store, uncertain, obj(1, "cup")) == {"1": 1}
    assert store.snapshot("home")["robots"]["X"]["pending"][0]["local_id"] == 2
