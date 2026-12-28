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


@pytest.mark.parametrize("hands", [(1, 1), (None, 1, 1)])
def test_continuous_hand_feedback(tmp_path, hands):
    worlds = configure(profile(tmp_path))
    wid = worlds.bind("real", "session")
    model = Fixture()
    for i, local in enumerate(hands):
        result = graph_bundle(
            worlds,
            wid,
            "real",
            model,
            tmp_path / f"p{i}",
            frame,
            1,
            "place parcel on stand",
            [],
            hand_reader=lambda meta, local=local: {
                "observation_id": meta["observation_id"],
                "hands": {"arm1": local},
            },
        )
        assert result["task_skills"][0]["skill"] == (
            "PlaceOn" if local else "PickAndPlace"
        )
        assert worlds.store.snapshot(wid)["robots"]["local"]["hands"]["arm1"] == local
    assert "vision_identity" not in model.calls
    assert model.calls.count("inventory") == 1


@pytest.mark.parametrize("kind", ["distance_m", "angle_deg"])
def test_batch_revision_quantity(tmp_path, snapshot, kind):
    unit = "厘米" if kind == "distance_m" else "度"

    def measured(i, n):
        step = task(
            "Open" if kind == "angle_deg" else "PickAndPlace",
            src=role("货物", 7) if i == 1 else role("物件", 5),
            step=i,
        )
        if kind == "distance_m":
            step["relation"] = "left" if i == 1 else "right"
        return dict(
            step,
            quantity_text=f"{n}{unit}",
            **{kind: n / 100 if kind == "distance_m" else n},
        )

    snapshot["entities"][2] = test_world_planning.entity(5, "物件")
    prior = [measured(1, 10), measured(2, 20)]

    def revise(*steps):
        return plan(
            model=Structured(*steps),
            folder=tmp_path,
            instruction=f"只把第一步改成5{unit}，第二步不变",
            snapshot=snapshot,
            robot_id="r",
            arms=1,
            memory=[{"goal": f"10{unit}和20{unit}", "steps": prior}],
            mode="real",
            images=[],
            request_id="revision",
        )

    out = revise(measured(1, 5), prior[1])
    assert [s[kind] for s in out["semantic_steps"]] == [
        measured(1, 5)[kind],
        prior[1][kind],
    ]
    assert revise(measured(1, 5), measured(2, 10))["status"] == "clarify"
    assert revise(*prior)["status"] == "clarify"
    dropped = {k: v for k, v in prior[1].items() if k not in (kind, "quantity_text")}
    assert revise(measured(1, 5), dropped)["reason"] == "quantity_unconfirmed"


@pytest.mark.parametrize("state", [None, "closed", "unknown"])
def test_visual_placement_does_not_imply_access(tmp_path, snapshot, state):
    surface = snapshot["entities"][1]
    surface.update(kind="cabinet", support="multiple_surfaces")
    if state:
        surface["open_state"] = state
    for op in (
        task(
            relation="visual_placement",
            description="外部顶面靠右，不要打开",
            group_id="g",
        ),
        task(relation="on"),
    ):
        result = run(tmp_path, snapshot, Structured(op))
        assert [row["skill_name"] for row in result["handoff"]["commands"]] == [
            "PickAndPlace"
        ]
        assert result["predicted"]["open_state"] == {}
        assert result["requires_control_review"]


def test_held_feedback_after_renumbering(tmp_path):
    worlds = configure(profile(tmp_path))
    wid = worlds.bind("real", "session")

    class Changed(Fixture):
        def _call(self, stage, *args, **kw):
            data = super()._call(stage, *args, **kw)
            if stage == "inventory":
                data["objects"].reverse()
            return data

    def turn(key, model, value, local):
        return graph_bundle(
            worlds,
            wid,
            "real",
            model,
            tmp_path / key,
            lambda: frame(value),
            1,
            "place parcel on stand",
            [],
            hand_reader=lambda meta: {
                "observation_id": meta["observation_id"],
                "hands": {"arm1": local},
            },
        )

    turn("first", Fixture(), 50, 1)
    for value, local in [(170, 1), (170, 99), (50, 2)]:
        before = worlds.store.snapshot(wid)
        with pytest.raises(WorldError, match="invalid_hand_entity"):
            turn(f"invalid-{local}", Changed(), value, local)
        assert worlds.store.snapshot(wid) == before
    result = turn("second", Changed(), 170, 2)
    assert result["task_skills"][0]["skill"] == "PlaceOn"
    assert result["task_skills"][0]["item"] == 1
    assert worlds.store.snapshot(wid)["robots"]["local"]["hands"] == {"arm1": 1}


def test_access_preserved_when_promoted_to_visual(tmp_path, snapshot):
    snapshot["entities"][1].update(kind="drawer", support="compartments")
    out = run(tmp_path, snapshot, Structured(task(relation="inside")))
    assert [row["skill_name"] for row in out["handoff"]["commands"]] == [
        "Open",
        "PickAndPlace",
    ]
    assert out["visual_placement"]


@pytest.mark.parametrize("feedback", [False, True])
def test_local_update_requires_untouched_batch(tmp_path, snapshot, feedback):
    prior = [
        task(relation="left", quantity_text="10cm", distance_m=0.1),
        task(relation="right", step=2, quantity_text="20cm", distance_m=0.2),
    ]

    class Revision:
        def _call(self, stage, prompt, content, schema, **kwargs):
            import json

            assert stage == "task_skills"
            options = json.loads(content[0]["text"]).get("revision_options")
            if feedback:
                assert not options
                return {"status": "clarify", "question": "确认剩余步骤？", "skills": []}
            chosen = next(o for o in options if o["operation"]["step"] == 2)
            return {"status": "revise_quantity", "edit_id": chosen["edit_id"]}

    history = {"goal": "10cm, 20cm", "steps": prior}
    if feedback:
        history["control_feedback"] = [{"event_type": "grasp_confirmed"}]
    result = plan(
        model=Revision(),
        folder=tmp_path,
        instruction="Only change the second distance to 5cm.",
        snapshot=snapshot,
        robot_id="r",
        arms=1,
        memory=[history],
        mode="real",
        images=[],
        request_id="rev",
    )
    if feedback:
        assert result["status"] == "clarify"
    else:
        assert [s["distance_m"] for s in result["semantic_steps"]] == [0.1, 0.05]
    assert prior[1]["distance_m"] == 0.2


def test_camera_preview_checks_only_explicit_interior():
    from robot_agent_brain.semantic_context import VISUAL
    from robot_agent_brain.v4.vision import compile_preview

    token = VISUAL.set(SimpleNamespace(engine=None))
    try:
        objects = [{"id": 1}, {"id": 2, "kind": "cabinet", "open_state": "closed"}]
        move = task(
            src=1,
            dst=2,
            relation="visual_placement",
            description="outer corner",
            group_id="g",
        )
        rows, _, _ = compile_preview({"status": "ready", "skills": [move]}, objects, 1)
        assert [r["skill_name"] for r in rows] == ["PickAndPlace"]
        with pytest.raises(ValueError, match="open_required"):
            compile_preview(
                {"status": "ready", "skills": [task(src=1, dst=2, relation="inside")]},
                objects,
                1,
            )
    finally:
        VISUAL.reset(token)
