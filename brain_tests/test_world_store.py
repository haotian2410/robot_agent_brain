"""No external models or devices; exercise persisted domain transitions."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from jsonschema import Draft202012Validator

from robot_agent_brain.world.store import (
    WorldError,
    WorldEvent,
    WorldSnapshot,
    WorldStore,
)


def obj(local=7, kind="container", **extra):
    return dict(
        local_id=local, label=kind, kind=kind, bbox_2d=[10, 30, 70, 90], **extra
    )


@pytest.fixture
def store(tmp_path):
    graph = WorldStore(tmp_path / "world.db")
    graph.ensure("home")
    return graph


def apply(store, event_type, *, robot="X", **changes):
    rev = store.snapshot("home")["world_revision"]
    packet = {
        "source": "control",
        "robot_id": robot,
        "event_id": f"e-{rev}",
        "base_revision": rev,
        "event_type": event_type,
        "changes": changes,
    }
    Draft202012Validator(WorldEvent.json_schema()).validate(packet)
    res = store.apply("home", packet)
    Draft202012Validator(WorldSnapshot.model_json_schema()).validate(
        store.snapshot("home")
    )
    return res


def observe(store, *objects, **options):
    return apply(
        store,
        "observation",
        camera_id=1,
        objects=list(objects),
        observation_id=f"obs-{store.snapshot('home')['world_revision']}",
        **options,
    )["bindings"]


def test_partial_success_history_return_and_view_expiry(store):
    links = observe(
        store,
        obj(mask_ref="mask", location={"relation": "on", "target_local_id": 2}),
        obj(2, "table"),
        region_id="kitchen",
        image_ref="rgb",
    )
    assert links == {"7": 1, "2": 2}
    before = store.snapshot("home")
    prediction = {"world_revision": 1, "projected": [{"entity_id": 1, "held_by": "X"}]}
    store.predict("home", "q", prediction)
    assert before == store.snapshot("home")
    apply(store, "grasp_confirmed", arm="arm1", entity_id=1)
    apply(store, "execution_failed", reason="navigation_failed")
    assert store.snapshot("home")["robots"]["X"]["hands"] == {"arm1": 1}
    apply(store, "navigation_confirmed", region_id="study")
    view = store.snapshot("home")["robots"]["X"]
    assert view["observation_id"] is None and not view["visible_ids"]
    assert observe(store, obj(7, "rack")) == {"7": 3}
    apply(
        store, "placement_confirmed", entity_id=1, arm="arm1", target=3, relation="on"
    )
    fresh = WorldStore(store.path)
    state = fresh.snapshot("home")
    entity = state["entities"][0]
    assert entity["previous_location"] == {
        "relation": "on",
        "target": 2,
        "region_id": "kitchen",
    }
    assert entity["location"] == {"relation": "on", "target": 3, "region_id": "study"}
    assert state["robots"]["X"]["hands"] == {"arm1": None}
    assert fresh.prediction("home", "q") == prediction
    assert (
        fresh.events("home", after=1, limit=1)[0]["before"]["entities"][0][
            "last_observation"
        ]["mask_ref"]
        == "mask"
    )
    assert fresh.events("home")[-1]["after"]["entities"] == [entity]


def test_no_cross_robot_holding_or_current_frame_confusion(store):
    observe(store, obj())
    observe(store, obj(2, entity_id=1), robot="Y")
    snap = store.snapshot("home")
    assert not snap["robots"]["X"]["visible_ids"]
    assert snap["robots"]["Y"]["visible_ids"] == [1]
    assert snap["entities"][0]["last_observation"]["robot_id"] == "Y"
    apply(store, "hands_confirmed", robot="Y", hands={"arm1": 1, "arm2": None})
    with pytest.raises(WorldError, match="held_by_other_robot"):
        apply(store, "hands_confirmed", hands={"arm2": 1})
    apply(store, "execution_failed", robot="Y", arm="arm1")
    snap = store.snapshot("home")
    assert snap["entities"][0]["state"] == "unverified"
    assert snap["robots"]["Y"]["hands"] == {"arm2": None}


def test_visibility_not_identity_and_no_recycled_ids(store):
    observe(store, obj(), obj(8))
    assert observe(store, obj(2)) == {}
    assert store.snapshot("home")["robots"]["X"]["pending"][0]["candidates"] == [1, 2]
    assert observe(store, obj(2, entity_id=2)) == {"2": 2}
    apply(store, "entity_removed", entity_id=2)
    assert observe(store, obj(1, "new")) == {"1": 3}
    with pytest.raises(WorldError, match="entity_unavailable"):
        observe(store, obj(1, entity_id=2))
    apply(
        store,
        "entity_corrected",
        entity_id=3,
        reassign_to=1,
        label="confirmed",
        reason="operator",
    )
    state = store.snapshot("home")
    assert state["entities"][0]["label"] == "confirmed"
    assert state["entities"][2]["state"] == "removed"
    assert state["entities"][2]["corrected_to"] == 1
    assert [r["entity_id"] for r in store.events("home")[-1]["before"]["entities"]] == [
        1,
        3,
    ]


def test_static_projection_and_attribute_preservation(store):
    observe(
        store,
        obj(
            aliases=["alias"],
            color="white",
            support="surface",
            attributes={"serial": "x"},
        ),
    )
    assert observe(store, obj(3, color="white")) == {"3": 1}
    row = store.snapshot("home")["entities"][0]
    assert row["aliases"] == ["alias"] and row["attributes"] == {
        "serial": "x",
        "color": "white",
    }
    apply(store, "view_invalidated")
    assert observe(store, obj(3, color="white")) == {}
    assert observe(store, obj(9, color="white", entity_id=1)) == {"9": 1}
    assert observe(store) == {}
    snap = store.snapshot("home")
    assert snap["entities"][0]["last_observation"]["local_id"] == 9
    assert snap["robots"]["X"]["visible_ids"] == []


def test_scope_archive_and_stale_prediction(store):
    store.ensure("other", "sim_vision")
    observe(store, obj())
    store.retire("other")
    assert store.snapshot("other")["retired"]
    with pytest.raises(WorldError, match="world_retired"):
        store.predict("other", "q", {})
    with pytest.raises(WorldError, match="stale_prediction"):
        store.predict("home", "q", {"world_revision": 0})
    assert not store.prediction("home", "q")
    with pytest.raises(WorldError, match="persistent_workspace"):
        store.retire("home")


def test_transactional_validation(store):
    observe(store, obj())
    before = store.snapshot("home")
    for invalid in (
        {"changes": {"arm": "arm1", "entity_id": True}},
        {"source": "untrusted"},
        {"raw_image": "not_allowed"},
        {"base_revision": False},
    ):
        packet = {
            "source": "brain",
            "event_id": "bad",
            "robot_id": "X",
            "base_revision": 1,
            "event_type": "grasp_confirmed",
            "changes": {"arm": "arm1", "entity_id": 1},
        }
        with pytest.raises(WorldError, match="invalid_world_event"):
            store.apply("home", packet | invalid)
    with pytest.raises(WorldError, match="identity_conflict"):
        # An unverified Brain claim cannot relabel an existing instance.
        store.apply(
            "home",
            {
                "event_type": "observation",
                "event_id": "conflict",
                "robot_id": "X",
                "source": "brain",
                "base_revision": 1,
                "changes": {
                    "camera_id": 1,
                    "observation_id": "conflict",
                    "objects": [obj(3, "new"), obj(9, "different", entity_id=1)],
                },
            },
        )
    with pytest.raises(WorldError, match="invalid_location_cycle"):
        observe(
            store,
            obj(2, "y", location={"target_local_id": 3, "relation": "inside"})
            | {"bbox_2d": [100, 100, 150, 140]},
            obj(3, "z", location={"target_local_id": 2, "relation": "on"})
            | {"bbox_2d": [90, 90, 170, 200]},
        )
    assert before == store.snapshot("home") and len(store.events("home")) == 1


def test_single_effect_under_competing_writers(store):
    observe(store, obj())
    packet = {
        "source": "control",
        "event_id": "grasp",
        "robot_id": "X",
        "base_revision": 1,
        "event_type": "grasp_confirmed",
        "changes": {"arm": "arm1", "entity_id": 1},
        "sequence": 3,
    }
    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(
            pool.map(lambda _: WorldStore(store.path).apply("home", packet), range(8))
        )
    assert sum(not r["duplicate"] for r in results) == 1
    assert len(store.events("home")) == 2
    with pytest.raises(WorldError, match="event_conflict"):
        store.apply("home", dict(packet, robot_id="Y"))
    with pytest.raises(WorldError, match="stale_world_revision"):
        store.apply("home", dict(packet, event_id="later"))
    with pytest.raises(WorldError, match="stale_sequence"):
        store.apply("home", dict(packet, event_id="later", base_revision=2))


def test_reuse_does_not_resolve_pending_or_reuse_changed_rgb(store):
    observe(store, obj(), obj(8))
    assert not observe(store, obj(4), image_ref="rgb")
    pending = store.snapshot("home")["robots"]["X"]["pending"]
    assert pending
    assert not observe(store, image_ref="rgb", reuse=True)
    assert store.snapshot("home")["robots"]["X"]["pending"] == pending
    with pytest.raises(WorldError, match="stale_view"):
        observe(store, image_ref="new", reuse=True)


def test_control_history_projection_bound_to_requests(store):
    observe(store, obj())

    def send(source, req, n):
        return store.apply(
            "home",
            {
                "base_revision": n,
                "source": source,
                "event_id": f"e{n}",
                "request_id": req,
                "command_id": "1",
                "robot_id": "R",
                "event_type": "navigation_confirmed",
                "changes": {"region_id": "x"},
            },
        )

    send("control", "task1", 1)
    send("brain", "task1", 2)
    send("control", "task2", 3)
    send("control", "task1", 4)
    assert [e["world_revision"] for e in store.command_events("home", ["task1"])] == [
        2,
        5,
    ]
    assert not store.command_events("home", [])


def test_changed_identity_at_same_footprint_needs_review(store):
    observe(store, obj(1, "first"))
    assert observe(store, obj(3, "unrelated")) == {}
    snap = store.snapshot("home")
    assert len(snap["entities"]) == 1 and snap["entities"][0]["state"] == "unverified"
    assert snap["robots"]["X"]["pending"][0]["local_id"] == 3
