"""V4.13 evidence authority, frame assignment and bounded comparison."""

import json
import sqlite3
from io import BytesIO
from types import SimpleNamespace

import pytest
from PIL import Image

from robot_agent_brain.v4.vision import RealVisionProvider
from robot_agent_brain.world.perception import keep_rgb
from robot_agent_brain.world.planning import NeedsClarification, _resolve
from robot_agent_brain.world.runtime import ingest
from robot_agent_brain.world.store import WorldError, WorldStore


def item(i, k="jar", x=100, **kw):
    return {
        "kind": k,
        "label": k,
        "local_id": i,
        "bbox_2d": [x, 100, x + 100, 210],
        **kw,
    }


@pytest.fixture
def world(tmp_path):
    store = WorldStore(tmp_path / "test.db")
    store.ensure("lab")

    def send(event="observation", source="control", **changes):
        rev = store.snapshot("lab")["world_revision"]
        if event == "observation":
            changes.update(observation_id=f"rgb{rev}", camera_id=4)
        return store.apply(
            "lab",
            {
                "event_type": event,
                "source": source,
                "robot_id": "r",
                "base_revision": rev,
                "event_id": f"event{rev}",
                "changes": changes,
            },
        )["bindings"]

    return store, send


def test_authorized_binding_and_stable_kind(world):
    store, send = world
    send(objects=[item(1, "instrument_case", color="red")])
    with pytest.raises(WorldError, match="identity_conflict"):
        send(objects=[item(9, "case", entity_id=1)], source="brain")
    assert send(objects=[item(9, "case", entity_id=1, color="white")]) == {"9": 1}
    e = store.snapshot("lab")["entities"][0]
    assert (e["kind"], e["observed_kind"], e["identity_source"]) == (
        "instrument_case",
        "case",
        "control",
    )
    assert e["color_conflict"] and e["observed_color"] == "white"
    with pytest.raises(NeedsClarification, match="color_unverified"):
        _resolve(
            {
                "selection": "unique",
                "entity_id": 1,
                "name": "instrument_case",
                "constraint": "red instrument case",
            },
            {1: e},
            None,
            parsed=True,
        )
    send("entity_corrected", entity_id=1, attributes={"color": "green"})
    assert not store.snapshot("lab")["entities"][0]["color_conflict"]


def test_color_has_no_identity_vote(world):
    _, send = world
    send(objects=[item(1, color="red", appearance=[255, 255, 255])])
    assert send(
        source="brain", objects=[item(2, color="blue", appearance=[0, 0, 0])]
    ) == {"2": 1}


@pytest.mark.parametrize("swap", [False, True])
def test_mutual_assignment(world, swap):
    store, send = world
    send(objects=[item(1), item(2, x=400)])
    rows = [item(1, x=402), item(8, x=124)]
    assert send(objects=rows[::-1] if swap else rows) == {"1": 2, "8": 1}
    assert send(objects=[item(9, x=122), item(7, x=125)]) == {}
    assert len(store.snapshot("lab")["robots"]["r"]["pending"]) == 2


def test_metric_evidence(world):
    _, send = world

    def p(frame, x):
        return {"pose": {"frame_id": frame, "xyz_m": [x, 0, 0]}}

    send(objects=[item(1, location=p("map", 1))])
    send("view_invalidated")
    assert not send(objects=[item(2, location=p("other", 1))])
    assert send(objects=[item(3, x=600, location=p("map", 1.01))]) == {"3": 1}
    assert not send(objects=[item(4, x=600, location=p("map", 2))])


def test_feedback_is_field_specific_and_recoverable(world):
    store, send = world
    send(
        objects=[
            item(1, location={"relation": "on", "target_local_id": 2}),
            item(2, "bench", 500),
            item(3, "storage", 300),
        ]
    )
    send("grasp_confirmed", arm="arm1", entity_id=1)
    send("navigation_confirmed", region_id="lab2")
    send(
        "placement_confirmed",
        arm="arm1",
        entity_id=1,
        target=3,
        relation="inside",
        pose={"frame_id": "map", "xyz_m": [1, 2, 3]},
    )
    send("mechanism_confirmed", entity_id=3, open_state="open")
    before = store.snapshot("lab")["entities"][0]
    # Recreate an older persisted snapshot without the additional fields.
    with sqlite3.connect(store.path) as db:
        snap = json.loads(db.execute("SELECT state FROM worlds").fetchone()[0])
        for e in snap["entities"]:
            for k in ("location_source", "identity_source", "mechanism_source"):
                e.pop(k, None)
        db.execute("UPDATE worlds SET state=?", (json.dumps(snap),))
    store = WorldStore(store.path)
    assert (
        store.snapshot("lab")["entities"][0]["location_source"] == "placement_confirmed"
    )
    send(
        objects=[
            item(1, entity_id=1),
            item(2, "bench", 500, entity_id=2),
            item(3, "storage", 300, entity_id=3),
        ]
    )
    send(
        objects=[
            item(12, location={"relation": "on", "target_local_id": 7}),
            item(7, "bench", 500),
            item(5, "storage", 300, open_state="closed"),
        ],
        source="brain",
    )
    e, _, support = store.snapshot("lab")["entities"]
    assert (
        e["location"] == before["location"]
        and e["previous_location"] == before["previous_location"]
    )
    assert e["state"] == "confirmed" and support["open_state"] == "open"
    send("entity_corrected", entity_id=1, location={"target": 2, "relation": "on"})
    assert store.snapshot("lab")["entities"][0]["location"]["target"] == 2


def test_control_support_clue(world):
    _, send = world
    send(objects=[item(1), item(2, "tray", 420)])
    send("grasp_confirmed", entity_id=1, arm="arm1")
    send("placement_confirmed", entity_id=1, arm="arm1", target=2, relation="on")
    assert send(
        objects=[
            item(9, x=700, location={"target_local_id": 5, "relation": "on"}),
            item(5, "tray", 420, entity_id=2),
        ]
    ) == {"5": 2, "9": 1}


def picture(fill):
    data = BytesIO()
    Image.new("RGB", (180, 180), fill).save(data, "PNG")
    return RealVisionProvider(data.getvalue(), 4)


@pytest.mark.parametrize(
    "decision", ["same", "uncertain", "foreign", "failure", "colliding"]
)
def test_review_bounds_and_reuse(tmp_path, world, decision):
    store, send = world
    worlds = SimpleNamespace(media=tmp_path, store=store)
    old = picture("navy")
    send(
        objects=[item(1), item(2, "tin", 400)],
        image_ref=keep_rgb(tmp_path, "lab", old.rgb),
    )

    class Model:
        def __init__(self):
            self.calls = []

        def _call(self, stage, *args, **kwargs):
            self.calls.append(stage)
            if stage == "inventory":
                return {
                    "objects": [
                        {
                            "ref": j,
                            "kind": k,
                            "label": k,
                            "bbox_2d": [x, 100, x + 100, 210],
                        }
                        for j, k, x in ((1, "jar", 600), (2, "tin", 800))
                    ]
                }
            assert stage == "vision_identity"
            if decision == "failure":
                raise RuntimeError("unavailable")
            return {
                "matches": [
                    {
                        "local_id": i,
                        "decision": "uncertain" if decision == "uncertain" else "same",
                        "entity_id": {
                            "foreign": 32,
                            "uncertain": None,
                            "colliding": 1,
                        }.get(decision, i),
                    }
                    for i in (1, 2)
                ]
            }

    m = Model()

    def go(instruction):
        return ingest(
            worlds, "lab", "r", picture("white"), tmp_path, m, "req", instruction
        )[1]["robots"]["r"]

    assert len(go("pick up the pen")["pending"]) == 2
    assert m.calls == ["inventory"]
    state = go("pick up jar and tin")
    assert state["visible_ids"] == ([1, 2] if decision == "same" else [])
    go("pick up jar and tin")
    assert m.calls == ["inventory", "vision_identity"]


def test_pose_or_hand_conflict_cannot_be_overruled_by_review(world):
    store, send = world
    send(
        objects=[
            item(1, location={"pose": {"frame_id": "base", "xyz_m": [1.0, 2.0, 0.0]}})
        ]
    )
    body = {
        "event_id": "later",
        "source": "brain",
        "robot_id": "r",
        "base_revision": 1,
        "event_type": "observation",
        "changes": {
            "camera_id": 4,
            "observation_id": "later",
            "objects": [
                item(
                    2, location={"pose": {"frame_id": "base", "xyz_m": [1.0, 3.0, 0.0]}}
                )
            ],
        },
    }
    with pytest.raises(WorldError, match="identity_conflict"):
        store.apply("lab", body, review={2: 1})
    assert store.snapshot("lab")["world_revision"] == 1
    send("grasp_confirmed", arm="arm1", entity_id=1)
    body["base_revision"] = 2
    with pytest.raises(WorldError, match="identity_conflict"):
        store.apply("lab", body, review={2: 1})
    assert store.snapshot("lab")["robots"]["r"]["hands"] == {"arm1": 1}


def test_visual_drift_does_not_rename_entity_or_create_alias(world):
    store, send = world
    send(objects=[item(1, "utensil_box", aliases=["toolcase"])])
    assert not send(objects=[item(5, "box")], source="brain")
    snap = store.snapshot("lab")
    assert snap["robots"]["r"]["pending"][0]["candidates"] == [1]
    assert send(objects=[item(6, "toolcase", entity_id=1)]) == {"6": 1}
    assert send(objects=[item(9, "box", entity_id=1)]) == {"9": 1}
    e = store.snapshot("lab")["entities"][0]
    assert e["observed_kind"] == "box"
    assert e["kind"] == "utensil_box" and e["aliases"] == ["toolcase"]


def test_authorized_binding_never_reuses_removed_entity(world):
    store, send = world
    send(objects=[item(1)])
    send("entity_removed", entity_id=1)
    with pytest.raises(WorldError, match="entity_unavailable"):
        send(objects=[item(3, "box", entity_id=1)])
    assert send(objects=[item(5)]) == {"5": 2}
    with pytest.raises(WorldError, match="duplicate_entity_id"):
        send(objects=[item(7, entity_id=2), item(9, entity_id=2)])
    assert store.snapshot("lab")["robots"]["r"]["visible_ids"] == [2]


def test_changed_support_name_defers_without_assigning_new_id(world):
    store, send = world
    send(objects=[item(2, "box"), item(4, "stand", 350, support="surface")])
    send("grasp_confirmed", arm="arm1", entity_id=1)
    send("placement_confirmed", arm="arm1", entity_id=1, relation="on", target=2)
    result = send(
        objects=[
            item(11, "package", 520, location={"relation": "on", "target_local_id": 8}),
            item(8, "counter", 350, support="surface"),
        ],
        source="brain",
    )
    assert "11" not in result
    state = store.snapshot("lab")
    assert state["robots"]["r"]["pending"][0]["candidates"] == [1]
    assert state["entities"][0]["location"]["target"] == 2


def test_displaced_object_with_changed_kind_is_only_a_candidate(world):
    store, send = world

    def cart(i, k, x):
        return item(i, k, x, location={"relation": "on", "target_local_id": 3})

    support = item(3, "surface", 650, support="surface")
    send(objects=[cart(4, "odd_shape", 100), support])
    assert send(objects=[cart(8, "packaging", 380), support], source="brain") == {
        "3": 2
    }
    assert store.snapshot("lab")["robots"]["r"]["pending"][0]["candidates"] == [1]


def test_pronoun_uses_only_the_relevant_focus(tmp_path, world):
    from robot_agent_brain.world.review import compare

    store, send = world
    old = picture("navy")
    send(
        objects=[item(1), item(2, "carton", 400)],
        image_ref=keep_rgb(tmp_path, "lab", old.rgb),
    )
    snapshot = store.snapshot("lab")
    raw = {
        "camera_id": 4,
        "observation_id": "new",
        "objects": [item(1, x=620), item(2, "carton", 810)],
    }
    memory = [{"steps": [{"item": {"entity_id": 1}, "target": {"entity_id": 2}}]}]

    class Check:
        def _call(self, stage, *args, **kwargs):
            assert stage == "vision_identity"
            return {"matches": [{"local_id": 1, "entity_id": 1, "decision": "same"}]}

    args = (Check(), tmp_path, picture("black").image, tmp_path, snapshot, "r", raw)
    assert compare(*args, "拿起其他物体", memory) == {}
    assert not (tmp_path / "identity_candidates.json").exists()
    assert compare(*args, "把它放回去", memory) == {1: 1}
    assert [
        o["local_id"]
        for o in json.loads((tmp_path / "identity_candidates.json").read_text())
    ] == [1]


@pytest.mark.parametrize(
    "prior,current,decision,reason",
    [
        ([item(1)], [item(8, bbox_2d=[110, 120, 140, 155])], 1, "partial_extent"),
        ([item(1), item(2, "other", 600)], [item(8, x=602)], 1, "competing_geometry"),
        (
            [item(1), item(2, x=310)],
            [item(8, x=620), item(9, x=800)],
            1,
            "ambiguous_peers",
        ),
    ],
)
def test_review_does_not_override_frame_contradictions(
    world, prior, current, decision, reason
):
    store, send = world
    send(objects=prior)
    data = store.apply(
        "lab",
        {
            "source": "brain",
            "robot_id": "r",
            "event_id": "new",
            "base_revision": 1,
            "event_type": "observation",
            "changes": {"observation_id": "t", "camera_id": 4, "objects": current},
        },
        review={8: decision},
    )
    assert not data["bindings"]
    row = store.snapshot("lab")["robots"]["r"]["pending"][0]
    assert row["reviewed"] and row["reason"] == reason
    assert send(objects=[dict(current[0], entity_id=decision)]) == {"8": decision}
