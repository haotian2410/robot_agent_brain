"""Batch boundaries: trusted physical snapshots and operation-scoped revisions."""

from copy import deepcopy
from itertools import permutations

import pytest

from brain_tests import test_world_planning as fixtures
from brain_tests.test_world_graph_first import frame
from brain_tests.test_world_planning import Structured, entity, role, task
from robot_agent_brain.world.planning import plan
from robot_agent_brain.world.runtime import graph_bundle
from robot_agent_brain.world.service import SessionWorlds
from robot_agent_brain.world.store import WorldError

snapshot = fixtures.snapshot


class Camera(Structured):
    def __init__(self, order, *steps, names=("parcel", "cup", "stand")):
        super().__init__(*steps)
        self.order = order
        self.calls = []
        self.names = names

    def _call(self, stage, *args, **kw):
        self.calls.append(stage)
        if stage == "inventory":
            return {
                "objects": [
                    {
                        "ref": i,
                        "label": self.names[i - 1],
                        "kind": self.names[i - 1],
                        "bbox_2d": [i * 150, 100, i * 150 + 90, 200],
                    }
                    for i in self.order
                ]
            }
        return super()._call(stage, *args, **kw)


def capture(worlds, folder, model, hands, value, memory=(), **extra):
    return graph_bundle(
        worlds,
        worlds.bind("real", "s"),
        "real",
        model,
        folder,
        lambda: frame(value),
        len(hands),
        "Follow the requested operation",
        memory,
        hand_reader=lambda meta: {
            "observation_id": meta["observation_id"],
            "hands": hands,
            **extra,
        },
    )


def place(i, name):
    return task("PlaceOn", role(name, i, "held"), role("stand", 3))


@pytest.mark.parametrize(
    "order,value", [((1, 2, 3), 50), *((p, 170) for p in permutations([1, 2, 3]))]
)
@pytest.mark.parametrize("names", [("parcel", "cup", "stand"), ("cup", "cup", "stand")])
def test_final_snapshot_replaces_hold_without_empty_frame(
    tmp_path, order, value, names
):
    worlds = SessionWorlds(tmp_path)
    wid = worlds.bind("real", "s")
    a, b = names[:2]
    first = capture(
        worlds,
        tmp_path / "first",
        Camera(
            [1, 2, 3],
            place(1, a),
            task("PickUp", role(b, 2, "specific", constraint="second"), step=2),
            names=names,
        ),
        {"arm1": 1},
        50,
    )
    assert first["predicted"]["hands"] == {"arm1": 2}
    assert worlds.store.snapshot(wid)["robots"]["local"]["hands"] == {"arm1": 1}
    worlds = SessionWorlds(tmp_path)
    second = capture(
        worlds,
        tmp_path / "second",
        Camera(order, place(2, b), names=names),
        {"arm1": order.index(2) + 1},
        value,
        [{"request_id": "first", "world_id": wid, "steps": first["semantic_steps"]}],
    )
    assert [(s["skill"], s["item"]) for s in second["task_skills"]] == [("PlaceOn", 2)]
    snap = worlds.store.snapshot(wid)
    assert snap["robots"]["local"]["hands"] == {"arm1": 2}
    assert len(snap["entities"]) == 3
    assert snap["entities"][0]["state"] == "unverified"
    assert snap["entities"][1]["location"]["relation"] == "held_by"


def revised(
    folder, snap, prior, steps, text="按新顺序执行，其余约束保持不变", **kwargs
):
    before = deepcopy((snap, prior, steps))
    result = plan(
        model=Structured(*steps),
        folder=folder,
        instruction=text,
        snapshot=snap,
        robot_id="r",
        arms=2,
        memory=[{"steps": prior, "goal": "之前的任务", **kwargs}],
        mode="real",
        images=[],
        request_id="new",
        graph_first=True,
    )
    assert before == (snap, prior, steps)
    return result


def batch(snapshot):
    snapshot["entities"] += [
        entity(8, "书本"),
        entity(9, "柜子", open_state="closed"),
        entity(10, "托盘"),
    ]
    return [
        task(relation="left", distance_m=0.1, quantity_text="十厘米"),
        task(
            src=role("书本", 8),
            relation="right",
            step=2,
            distance_m=0.2,
            quantity_text="二十厘米",
        ),
    ]


@pytest.mark.parametrize(
    "reverse,insert,retarget",
    [(r, i, t) for r in (0, 1) for i in (0, 1) for t in (0, 1)],
)
def test_constraints_follow_operations(tmp_path, snapshot, reverse, insert, retarget):
    prior = batch(snapshot)
    new = deepcopy(prior)
    if retarget:
        new[0]["target"] = role("托盘", 10)
    if reverse:
        new.reverse()
    if insert:
        new.insert(0, task("Open", role("柜子", 9)))
    for i, op in enumerate(new, 1):
        op.update(step=i, arm="arm2")
    out = revised(tmp_path, snapshot, prior, new)
    assert [(s["item"], s.get("distance_m")) for s in out["task_skills"]] == [
        (s["item"]["entity_id"], s.get("distance_m")) for s in new
    ], out
    assert [c["depends_on"] for c in out["handoff"]["commands"]] == [[]] + [
        [str(i)] for i in range(1, len(new))
    ]


@pytest.mark.parametrize("value", [50, 170])
def test_final_report_can_disagree_with_prediction_and_swap_arms(tmp_path, value):
    worlds = SessionWorlds(tmp_path)
    wid = worlds.bind("real", "s")
    first = capture(
        worlds,
        tmp_path / "a",
        Camera([1, 2, 3], place(1, "parcel")),
        {"arm1": 1, "arm2": 2},
        50,
    )
    assert first["predicted"]["hands"] == {"arm1": None, "arm2": 2}
    original = worlds.store.prediction(wid, "a")
    out = capture(
        worlds,
        tmp_path / "b",
        Camera([1, 2, 3], place(2, "cup")),
        {"arm1": 2, "arm2": 1},
        value,
    )
    assert out["task_skills"][0]["item"] == 2
    snap = worlds.store.snapshot(wid)
    assert snap["robots"]["local"]["hands"] == {"arm1": 2, "arm2": 1}
    assert [e["location"]["arm"] for e in snap["entities"][:2]] == ["arm2", "arm1"]
    assert worlds.store.prediction(wid, "a") == original


@pytest.mark.parametrize(
    "hands,ids",
    [
        ({"arm1": True}, {}),
        ({"arm1": 1, "arm2": 1}, {}),
        ({"arm2": 1}, {}),
        ({"arm1": 11}, {}),
        ({"arm1": 2}, {"arm1": 1}),
        ({"arm1": 1}, {"arm1": True}),
        ({"arm1": None}, {"arm1": 1}),
    ],
)
def test_bad_report_leaves_no_scene_or_event(tmp_path, hands, ids):
    worlds = SessionWorlds(tmp_path)
    wid = worlds.bind("real", "s")
    capture(
        worlds, tmp_path / "a", Camera([1, 2, 3], place(1, "parcel")), {"arm1": 1}, 50
    )
    before = worlds.store.snapshot(wid)
    with pytest.raises(WorldError, match="invalid_hand_entity"):
        capture(
            worlds,
            tmp_path / "b",
            Camera([1, 2, 3], place(2, "cup")),
            hands,
            170,
            entity_ids=ids,
        )
    assert worlds.store.snapshot(wid) == before
    assert not worlds.store.prediction(wid, "b")
    assert not worlds.store.events(wid, after=before["world_revision"])


def test_released_load_is_not_assumed_placed_and_grip_can_change_again(tmp_path):
    worlds = SessionWorlds(tmp_path)
    wid = worlds.bind("real", "s")
    for n, i in enumerate([1, 2, 1]):
        model = Camera([1, 2, 3], place(i, ("parcel", "cup")[i - 1]))
        out = capture(worlds, tmp_path / str(n), model, {"arm1": i}, 50)
        assert out["task_skills"][0]["item"] == i
        snap = worlds.store.snapshot(wid)
        assert snap["robots"]["local"]["hands"] == {"arm1": i}
        if n:
            assert "target" not in snap["entities"][2 - i]["location"]


def test_switch_with_position_change(tmp_path):
    worlds = SessionWorlds(tmp_path)
    wid = worlds.bind("real", "s")
    capture(
        worlds,
        tmp_path / "a",
        Camera([1, 2, 3], place(1, "parcel"), task("PickUp", role("cup", 2), step=2)),
        {"arm1": 1},
        50,
    )

    class Moved(Camera):
        def _call(self, stage, *args, **kw):
            out = super()._call(stage, *args, **kw)
            if stage == "inventory":
                out["objects"][0]["bbox_2d"] = [600, 410, 695, 519]
            return out

    out = capture(
        worlds, tmp_path / "b", Moved([2, 1, 3], place(2, "cup")), {"arm1": 1}, 170
    )
    assert out["task_skills"][0]["item"] == 2
    assert worlds.store.snapshot(wid)["robots"]["local"]["hands"] == {"arm1": 2}


def test_inconsistent_local_id_requires_confirmation(tmp_path):
    worlds = SessionWorlds(tmp_path)
    capture(
        worlds, tmp_path / "a", Camera([1, 2, 3], place(1, "parcel")), {"arm1": 1}, 50
    )
    # Even a reference object may subsequently be picked up. An independent
    # stable ID confirms it, whereas only reporting its local number is suspect.
    out = capture(
        worlds,
        tmp_path / "b",
        Camera([1, 2, 3], task("PlaceOn", role("stand", 3, "held"), role("cup", 2))),
        {"arm1": 3},
        170,
        entity_ids={"arm1": 3},
    )
    assert out["task_skills"][0]["item"] == 3


def test_stale_frame_during_inventory_does_not_erase_newer_event(tmp_path):
    worlds = SessionWorlds(tmp_path)
    wid = worlds.bind("real", "s")

    class Racing(Camera):
        def _call(self, stage, *args, **kw):
            output = super()._call(stage, *args, **kw)
            if stage == "inventory":
                worlds.store.apply(
                    wid,
                    {
                        "event_id": "external",
                        "event_type": "hands_confirmed",
                        "source": "control",
                        "robot_id": "local",
                        "base_revision": 0,
                        "changes": {"hands": {"arm1": None}},
                    },
                )
            return output

    with pytest.raises(WorldError, match="stale_world_revision"):
        capture(
            worlds,
            tmp_path / "race",
            Racing([1, 2, 3], place(1, "parcel")),
            {"arm1": 1},
            50,
        )
    snap = worlds.store.snapshot(wid)
    assert snap["world_revision"] == 1 and snap["entities"] == []
    assert snap["robots"]["local"]["hands"] == {"arm1": None}


def test_numbers_cannot_be_swapped_dropped_or_copied(tmp_path, snapshot):
    prior = batch(snapshot)
    a, b = prior
    for new in [
        [
            dict(a, quantity_text="二十厘米", distance_m=0.2),
            dict(b, quantity_text="十厘米", distance_m=0.1),
        ],
        [a, {k: v for k, v in b.items() if k not in ("quantity_text", "distance_m")}],
        [a, dict(b, item=role("桌面", 5))],
        [a, b, dict(a, step=3, target=role("托盘", 10))],
        [dict(a, quantity_text="十厘米", distance_m=0.2), b],
        [
            {k: v for k, v in op.items() if k not in ("quantity_text", "distance_m")}
            for op in prior
        ],
    ]:
        result = revised(tmp_path, snapshot, prior, new)
        assert result.get("reason") == "quantity_unconfirmed", (result, new)
        assert not result.get("handoff") and not result["predicted"]


def test_two_operations_with_same_step_and_same_source(tmp_path, snapshot):
    a, b = batch(snapshot)
    b = dict(b, item=a["item"], step=1)
    out = revised(tmp_path, snapshot, [a, b], [b, a])
    assert [r["distance_m"] for r in out["task_skills"]] == [0.2, 0.1]
    # Same object, same destination, same relation. The measurements
    # themselves must never be used to guess which operation was meant.
    b = dict(b, relation=a["relation"])
    assert (
        revised(tmp_path, snapshot, [a, b], [b, a])["reason"] == "quantity_unconfirmed"
    )
    out = revised(
        tmp_path,
        snapshot,
        [a, b],
        [dict(b, prior_operation="2"), dict(a, prior_operation="1")],
    )
    assert [r["distance_m"] for r in out["task_skills"]] == [0.2, 0.1]
    assert "prior_operation" not in str(out)
    assert (
        revised(
            tmp_path,
            snapshot,
            [a, b],
            [dict(b, prior_operation="2"), dict(a, prior_operation="2")],
        )["status"]
        == "clarify"
    )


def test_bound_role_survives_renumbering_and_pick_to_place(tmp_path, snapshot):
    a, b = batch(snapshot)
    snapshot["robots"]["r"]["hands"] = {"arm1": 7, "arm2": None}
    snapshot["entities"][0]["location"] = {
        "relation": "held_by",
        "arm": "arm1",
        "robot_id": "r",
    }
    result = revised(
        tmp_path,
        snapshot,
        [a, b],
        [
            dict(b, step=1, item=role("书本", None), arm="arm2"),
            dict(a, step=2, skill="PlaceOn", item=role("货物", 7, "held")),
        ],
    )
    assert [
        (r["skill"], r["item"], r["distance_m"]) for r in result["task_skills"]
    ] == [("PickAndPlace", 8, 0.2), ("PlaceOn", 7, 0.1)]


def test_angles_and_distances_on_reordered_actions(tmp_path, snapshot):
    a, b = batch(snapshot)
    opening = task("Open", role("柜子", 9), step=3, angle_deg=40, quantity_text="40度")
    result = revised(
        tmp_path,
        snapshot,
        [a, b, opening],
        [
            dict(opening, step=1),
            dict(b, step=2, distance_m=0.15, quantity_text="十五厘米"),
            dict(a, step=3),
        ],
        "先打开机构，然后反过来摆放，书本改为十五厘米。",
    )
    assert [s.get("distance_m", s.get("angle_deg")) for s in result["task_skills"]] == [
        40,
        0.15,
        0.1,
    ]


@pytest.mark.parametrize("replacement", [None, 0.05])
def test_answer_preserves_only_linked_revision_across_restart(
    tmp_path, snapshot, replacement
):
    from contextlib import closing

    from robot_agent_brain.web.protocol import PhotoTask
    from robot_agent_brain.web.task_store import TaskStore

    a, b = batch(snapshot)
    if replacement:
        a2 = dict(a, quantity_text="五厘米", distance_m=replacement)
    else:
        a2 = a
    text = "先摆放书本，保持原来的位置，其他不变" + (
        "，货物距离改为五厘米" if replacement else ""
    )
    base = [a, b]
    modified = [dict(b, step=1), dict(a2, step=2)]
    draft = [
        dict(modified[0], target=role("原来的位置", None, "previous_location")),
        modified[1],
    ]
    question = revised(tmp_path, snapshot, base, draft, text, request_id="validated")
    assert question["reason"] == "previous_location_unconfirmed"
    assert question["revision_of"] == "validated" and question["semantic_steps"] == []
    with closing(TaskStore(tmp_path / "tasks")) as store:
        sid = store.activate("test", runtime_mode="real")
        for cmd, result in [
            (
                "原计划",
                {
                    "status": "ready",
                    "semantic_steps": base,
                    "request_id": "validated",
                    "world_id": "w",
                },
            ),
            (text, question),
        ]:
            req = PhotoTask(
                browserID="test",
                sessionID=sid,
                clientRequestID=result["request_id"],
                camera_id=5,
                image_base64="data",
                command=cmd,
            )
            row, _ = store.submit(req)
            assert store.update(row["id"], "done", result, terminal=True)
    with closing(TaskStore(tmp_path / "tasks")) as store:
        memory = store.operation_memory(sid, row["id"] + 1)
    assert memory[-1]["revision_of"] == "validated"

    def answer(steps, history):
        return plan(
            model=Structured(*steps),
            folder=tmp_path,
            instruction="指的是上一个计划里的位置",
            snapshot=snapshot,
            robot_id="r",
            arms=2,
            memory=history,
            mode="real",
            images=[],
            request_id="answered",
        )

    result = answer(modified, memory)
    assert [s["distance_m"] for s in result["task_skills"]] == [0.2, replacement or 0.1]
    assert (
        answer(
            [
                {
                    k: v
                    for k, v in op.items()
                    if k not in ("distance_m", "quantity_text")
                }
                for op in modified
            ],
            memory,
        )["status"]
        == "clarify"
    )
    from jsonschema import ValidationError

    for old in [
        dict(memory[0], completed=True),
        dict(memory[0], request_id="other"),
        dict(memory[0], world_id="other"),
    ]:
        with pytest.raises(ValidationError):
            answer(modified, [old, memory[1]])


def test_multiple_distance_edits_need_full_response(tmp_path, snapshot):
    a, b = batch(snapshot)
    model = Structured(
        dict(a, distance_m=0.06, quantity_text="六厘米"),
        dict(b, distance_m=0.08, quantity_text="八厘米"),
    )
    result = plan(
        model=model,
        folder=tmp_path,
        instruction="两步分别改成六厘米和八厘米",
        snapshot=snapshot,
        robot_id="r",
        arms=1,
        memory=[{"steps": [a, b]}],
        mode="real",
        images=[],
        request_id="both",
    )
    assert "revision_options" not in model.data
    assert [op["distance_m"] for op in result["task_skills"]] == [0.06, 0.08]
