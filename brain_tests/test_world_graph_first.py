"""Offline control receipts and request boundaries for shared graph planning."""

from io import BytesIO
from types import SimpleNamespace

import pytest
from PIL import Image

from robot_agent_brain.semantic_context import VISUAL
from robot_agent_brain.v4.vision import RealVisionProvider
from robot_agent_brain.world.api import handle
from robot_agent_brain.world.policy import fulfilled
from robot_agent_brain.world.runtime import graph_bundle
from robot_agent_brain.world.store import WorldError, WorldStore


def frame(value=50):
    buf = BytesIO()
    Image.new("RGB", (150, 90), (value, 70, 100)).save(buf, "PNG")
    return RealVisionProvider(buf.getvalue(), 2)


class Fixture:
    def __init__(self):
        self.calls = []
        self.want_view = False

    def _call(self, stage, *args, **kw):
        self.calls.append(stage)
        if stage == "inventory":
            return {
                "objects": [
                    {
                        "ref": i,
                        "label": k,
                        "kind": k,
                        "bbox_2d": [i * 100, 10, i * 100 + 90, 150],
                        "color": "red",
                    }
                    for i, k in enumerate(["parcel", "stand"], 1)
                ]
            }
        if stage.startswith("placement-"):
            return {"point_xy": [222, 111]}
        assert stage == "task_skills"
        if self.want_view:
            self.want_view = False
            return {"status": "needs_view"}
        return {
            "status": "ready",
            "skills": [
                {
                    "skill": "PickAndPlace",
                    "step": 1,
                    "arm": "arm1",
                    "item": {"name": "parcel", "selection": "unique", "entity_id": 1},
                    "target": {"name": "stand", "selection": "unique", "entity_id": 2},
                    "relation": "visual_placement",
                    "description": "front corner",
                    "group_id": "g",
                }
            ],
        }


@pytest.fixture
def lab(tmp_path):
    db = WorldStore(tmp_path / "state.db")
    db.ensure("w")
    env = SimpleNamespace(
        config=SimpleNamespace(graph_first=True),
        robot_id="r",
        store=db,
        media=tmp_path / "media",
    )
    model = Fixture()

    def run(key, photo=frame, memory=()):
        return graph_bundle(
            env,
            "w",
            "real",
            model,
            tmp_path / key,
            photo,
            1,
            "place parcel in front corner of stand",
            memory,
        )

    return env, model, run


@pytest.mark.parametrize(
    "photo,point", [(frame, True), (lambda: frame(170), False), (None, False)]
)
def test_placement_view_and_passive_state(lab, photo, point):
    env, model, run = lab
    first = run("first")
    assert first["perception"] == "global"
    assert model.calls == ["inventory", "task_skills", "placement-1"]
    s = env.store.snapshot("w")
    model.calls.clear()
    r = run("next", photo)
    p = r["handoff"]["commands"][0]["parameters"]["PlaceOn"]
    assert p["needs_placement"] is not point and ("placement_2d" in p) == point
    assert p["description"] == "front corner"
    assert env.store.snapshot("w") == s
    assert not r["dispatchable"] and not r["executed"]
    with pytest.raises(WorldError, match="placement_request_disabled"):
        handle(
            SimpleNamespace(worlds=env),
            "w",
            "placement",
            {},
            {"robot_id": "r"},
            "control",
            "r",
        )
    assert model.calls == ["task_skills"] + (["placement-1"] if point else [])


def test_one_view_and_no_review_loop(lab):
    _env, model, run = lab
    run("first")
    model.calls.clear()
    model.want_view = True
    r = run("specific")
    assert r["perception"] == "reuse"
    assert model.calls == ["task_skills", "task_skills", "placement-1"]


def test_no_capture_after_proven_completion(lab):
    env, model, run = lab
    r = run("first")
    model.calls.clear()
    for i, (name, change) in enumerate(
        [
            ("grasp_confirmed", {"entity_id": 1, "arm": "arm1"}),
            (
                "placement_confirmed",
                {"entity_id": 1, "arm": "arm1", "target": 2, "relation": "on"},
            ),
        ]
    ):
        env.store.apply(
            "w",
            {
                "event_id": str(i),
                "source": "control",
                "robot_id": "r",
                "command_id": "1",
                "request_id": "first",
                "base_revision": i + 1,
                "event_type": name,
                "changes": change,
            },
        )

    class Engine:
        def parse(self, *args, **kw):
            return {"operation": "PickUp"}, [1]

        def ground(self, task, text, tokens, obs, arms, trace, **kw):
            assert all("bbox_2d" not in o for o in obs["objects"])
            trace["robot_slots"] = {
                "missing": {},
                "operands": {"s": {"name": "parcel"}},
            }
            return {"s": 1, "arm": "arm1"}

    token = VISUAL.set(SimpleNamespace(engine=Engine()))
    try:
        result = graph_bundle(
            env,
            "w",
            "real",
            model,
            env.media.parent / "q",
            lambda: pytest.fail("camera"),
            1,
            "Pick up parcel",
            [{"world_id": "w", "request_id": "first", "steps": r["semantic_steps"]}],
        )
        assert result["light_task"] and not model.calls
        assert result["task_skills"][0]["item"] == 1
    finally:
        VISUAL.reset(token)


@pytest.mark.parametrize(
    "effect", ["execution_failed", "navigation_confirmed", "grasp_confirmed"]
)
def test_partial_effect_not_completion(effect):
    assert not fulfilled(
        {
            "steps": [
                {
                    "skill": "PickAndPlace",
                    "arm": "arm1",
                    "item": {"entity_id": 1},
                    "target": {"entity_id": 2},
                }
            ],
            "control_feedback": [
                {
                    "command_id": "1",
                    "event_type": effect,
                    "changes": {"entity_id": 1, "arm": "arm1"},
                }
            ],
        }
    )


def test_batch_must_defer_points_on_changed_surface():
    from robot_agent_brain.world.policy import stable_placements

    commands = [
        {"command_id": "1", "skill_name": "Open", "parameters": {"entity_id": 5}},
        {
            "command_id": "2",
            "skill_name": "PickAndPlace",
            "parameters": {
                "PickUp": {"entity_id": 2},
                "PlaceOn": {"entity_id": 5, "placement_mode": "visual"},
            },
        },
    ]
    assert list(stable_placements(commands)) == commands[:1]
    assert list(stable_placements(commands[1:])) == commands[1:]


def test_control_http_does_not_wake_brain(tmp_path):
    import asyncio
    import json

    from brain_tests.test_world_api import CTRL, bearer, inventory, movement, serve
    from robot_agent_brain.world.service import Worlds

    path = tmp_path / "enable.json"
    path.write_text(
        json.dumps(
            {
                "graph_first": True,
                "world_id": "lab",
                "robot_id": "robot",
                "database": "private.sqlite",
                "brain_token": "a" * 42,
                "controllers": [{"robot_id": "robot", "token": CTRL}],
            }
        )
    )

    async def check():
        model = Fixture()
        async with serve(Worlds(path), model) as client:
            for endpoint, body, status in [
                ("observations", dict(inventory(), source="control"), 200),
                ("events", movement(base_revision=1), 200),
                ("placement", {"robot_id": "robot"}, 409),
            ]:
                response = await client.post(
                    "/worlds/lab/" + endpoint, headers=bearer(CTRL), json=body
                )
                assert response.status == status, await response.text()
            assert not model.calls

    asyncio.run(check())
    assert Worlds(path).store.snapshot("lab")["world_revision"] == 2


def test_completion_checks_requested_relation():
    turn = {
        "steps": [
            {
                "skill": "PickAndPlace",
                "arm": "arm1",
                "item": {"entity_id": 1},
                "target": {"entity_id": 2},
                "relation": "inside",
            }
        ],
        "control_feedback": [
            {
                "event_type": "placement_confirmed",
                "command_id": "1",
                "changes": {
                    "entity_id": 1,
                    "arm": "arm1",
                    "target": 2,
                    "relation": "on",
                },
            }
        ],
    }
    assert not fulfilled(turn)
    turn["control_feedback"][0]["changes"]["relation"] = "inside"
    assert fulfilled(turn)
