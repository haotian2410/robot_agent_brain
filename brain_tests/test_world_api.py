"""Loopback HTTP contract on temporary worlds only, no controller or model service."""

import asyncio
import base64
import json
from io import BytesIO
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from PIL import Image
from pydantic import ValidationError

from robot_agent_brain.world.api import register
from robot_agent_brain.world.service import Settings, Worlds

BRAIN = "test-brain-" + "a" * 24
CTRL = "test-control-" + "b" * 24
SIM = "test-control-" + "c" * 24
OTHER = "test-control-" + "d" * 24


@pytest.fixture
def config(tmp_path):
    cfg = {
        "database": "state.sqlite",
        "graph_first": False,  # Retain explicit V4.13 callback coverage.
        "world_id": "lab",
        "robot_id": "robot",
        "brain_token": BRAIN,
        "controllers": [
            {"token": CTRL, "robot_id": "robot"},
            {"token": OTHER, "robot_id": "second"},
            {"token": SIM, "robot_id": "robot", "sim_session": "session"},
        ],
    }
    path = tmp_path / "config.json"
    path.write_text(json.dumps(cfg))
    return path


def scene(ident=10, version=1):
    return SimpleNamespace(scene_id=ident, scene_version=version)


def bearer(token):
    return {"Authorization": "Bearer " + token}


def serve(worlds, model=None):
    app = web.Application()
    register(app, SimpleNamespace(worlds=worlds, app=SimpleNamespace(provider=model)))
    return TestClient(TestServer(app))


def movement(**kwargs):
    return dict(
        {
            "event_id": "move-1",
            "robot_id": "robot",
            "source": "control",
            "event_type": "navigation_confirmed",
            "base_revision": 0,
            "changes": {"region_id": "destination"},
        },
        **kwargs,
    )


def inventory():
    data = BytesIO()
    Image.new("RGB", (64, 40), "white").save(data, "PNG")
    return {
        "event_id": "inventory",
        "robot_id": "robot",
        "source": "brain",
        "base_revision": 0,
        "image_base64": base64.b64encode(data.getvalue()).decode(),
        "changes": {
            "camera_id": 5,
            "observation_id": "first",
            "region_id": "home",
            "objects": [
                {
                    "local_id": 10,
                    "kind": "part",
                    "label": "零件",
                    "bbox_2d": [20, 40, 90, 80],
                },
                {
                    "local_id": 35,
                    "kind": "support",
                    "label": "工作面",
                    "bbox_2d": [100, 20, 900, 960],
                },
            ],
        },
    }


@pytest.mark.parametrize(
    "changes",
    [
        {"world_id": "sim-private"},
        {"world_id": "bad/name"},
        {"brain_token": CTRL},
        {"brain_token": "short"},
        {"brain_token": " " + BRAIN},
        {
            "controllers": [
                {"token": SIM, "robot_id": "a"},
                {"token": SIM, "robot_id": "b"},
            ]
        },
    ],
)
def test_invalid_workspace_credentials_rejected(config, changes):
    with pytest.raises(ValidationError):
        Settings.model_validate({**json.loads(config.read_text()), **changes})


@pytest.mark.parametrize(
    "next_scene,generation",
    [(scene(11, 3), "g1"), (scene(10, 1), "g1"), (scene(10, 4), "g2")],
)
def test_world_lifetime_and_session_isolation(config, next_scene, generation):
    worlds = Worlds(config)
    real = worlds.bind("real", "session")
    worlds.store.apply(real, movement())
    initial = worlds.bind("sim_vision", "session", scene(10, 2), "g1")
    other = worlds.bind("sim_vision", "second", scene(10, 2), "g1")
    assert len({real, initial, other}) == 3
    assert worlds.bind("sim_vision", "session", scene(10, 3), "g1") == initial
    worlds = Worlds(config)
    assert worlds.bind("real", "different") == real
    assert worlds.store.snapshot(real)["robots"]["robot"]["region_id"] == "destination"
    assert worlds.active("session") == initial
    new = worlds.bind("sim_vision", "session", next_scene, generation)
    assert new not in (initial, real, other)
    assert worlds.store.snapshot(initial)["retired"]
    assert not worlds.store.snapshot(other)["retired"]
    assert worlds.store.snapshot(new)["world_revision"] == 0
    assert worlds.active("second") == other
    with pytest.raises(ValueError, match="invalid_camera_world"):
        worlds.bind("sim_truth", "session", scene())


def test_api_permissions_are_bound_to_principal_and_generation(config):
    async def scenario():
        worlds = Worlds(config)
        sim = worlds.bind("sim_vision", "session", scene(), "before")
        other = worlds.bind("sim_vision", "second", scene(), "before")
        async with serve(worlds) as client:
            for token, path, status in [
                ("wrong", "lab", 401),
                (CTRL, "lab", 200),
                (OTHER, "lab", 200),
                (BRAIN, "lab", 200),
                (BRAIN, sim, 200),
                (BRAIN, "unknown", 403),
                (CTRL, sim, 403),
                (SIM, "lab", 403),
                (SIM, sim, 200),
                (SIM, other, 403),
            ]:
                response = await client.get("/worlds/" + path, headers=bearer(token))
                assert response.status == status
            for token, payload, reason in [
                (CTRL, movement(source="brain"), "source_denied"),
                (BRAIN, movement(), "source_denied"),
                (OTHER, movement(), "robot_denied"),
            ]:
                response = await client.post(
                    "/worlds/lab/events", headers=bearer(token), json=payload
                )
                assert (
                    response.status == 403
                    and (await response.json())["error"] == reason
                )
            assert (
                await client.post(
                    "/worlds/lab/events", headers=bearer(SIM), json=movement()
                )
            ).status == 403
            assert (
                await client.post(
                    f"/worlds/{sim}/events", headers=bearer(SIM), json=movement()
                )
            ).status == 200
            assert worlds.store.snapshot("lab")["world_revision"] == 0
            new = worlds.bind("sim_vision", "session", scene(), "after")
            for token in (BRAIN, SIM):
                assert (
                    await client.get(f"/worlds/{sim}", headers=bearer(token))
                ).status == 403
                assert (
                    await client.get(f"/worlds/{new}", headers=bearer(token))
                ).status == 200
            assert (
                await client.post(
                    f"/worlds/{sim}/events", headers=bearer(SIM), json=movement()
                )
            ).status == 403

    asyncio.run(scenario())


def test_api_read_write_idempotency_and_filters(config):
    async def scenario():
        worlds = Worlds(config)
        async with serve(worlds) as client:
            observations = "/worlds/lab/observations"
            events = "/worlds/lab/events"
            for duplicate in (False, True):
                response = await client.post(
                    observations, headers=bearer(BRAIN), json=inventory()
                )
                receipt = await response.json()
                assert response.status == 200 and receipt["duplicate"] == duplicate
                assert receipt["bindings"] == {"10": 1, "35": 2}
            modified = inventory()
            modified["changes"]["region_id"] = "other"
            response = await client.post(
                observations, headers=bearer(BRAIN), json=modified
            )
            assert (
                response.status == 409
                and (await response.json())["error"] == "event_conflict"
            )

            async def move(ident):
                return await client.post(
                    events,
                    headers=bearer(CTRL),
                    json=movement(event_id=ident, base_revision=1),
                )

            results = await asyncio.gather(move("a"), move("b"))
            assert sorted(r.status for r in results) == [200, 409]
            for resp in results:
                if resp.status == 409:
                    assert (await resp.json())["error"] == "stale_world_revision"
            response = await client.get(
                events + "?after=1&limit=1", headers=bearer(CTRL)
            )
            (row,) = (await response.json())["events"]
            assert (
                row["world_revision"] == 2
                and row["event_type"] == "navigation_confirmed"
            )
            assert row["after"]["robots"]["robot"]["observation_id"] is None
            for query, ids in [
                ("entity_id=1", [1]),
                ("kind=support", [2]),
                ("entity_id=1,2&region_id=home", [1, 2]),
                ("region_id=destination", []),
            ]:
                response = await client.get(
                    "/worlds/lab/entities?" + query, headers=bearer(CTRL)
                )
                assert [
                    e["entity_id"] for e in (await response.json())["entities"]
                ] == ids
            assert worlds.store.snapshot("lab")["world_revision"] == 2

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "action,invalid",
    [
        ("events", {"event_type": "observation"}),
        ("events", {"event_type": "unrecognized"}),
        ("events", {"base_revision": -1}),
        ("events", {"sequence": True}),
        ("events", {"changes": {"region_id": "home", "unknown": True}}),
        ("observations", {"image_base64": "not base64!"}),
        ("observations", {"image_base64": base64.b64encode(b"bad image").decode()}),
        ("observations", {"changes": {"camera_id": 2, "image_size": [5, 5]}}),
        ("observations", {"event_type": "placement_confirmed"}),
    ],
)
def test_api_invalid_write_is_atomic(config, action, invalid):
    async def scenario():
        worlds = Worlds(config)
        entry, token = (
            (inventory(), BRAIN) if action == "observations" else (movement(), CTRL)
        )
        async with serve(worlds) as client:
            response = await client.post(
                "/worlds/lab/" + action,
                json={**entry, **invalid},
                headers=bearer(token),
            )
            assert response.status == 422
            assert worlds.store.snapshot("lab")["world_revision"] == 0
            assert worlds.store.events("lab") == []

    asyncio.run(scenario())


def test_api_rejects_bad_envelopes_and_pagination(config):
    async def scenario():
        async with serve(Worlds(config)) as client:
            for path in (
                "events?limit=0",
                "events?limit=1001",
                "events?after=-2",
                "entities?entity_id=bad",
            ):
                response = await client.get("/worlds/lab/" + path, headers=bearer(CTRL))
                assert response.status == 422
            for raw in ("null", "[]", "not-json"):
                response = await client.post(
                    "/worlds/lab/events", headers=bearer(CTRL), data=raw
                )
                assert response.status == 422

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "change", ["none", "wrong_id", "navigation", "revision", "retire"]
)
def test_placement_checks_current_frame_before_and_after_model(config, change):
    async def scenario():
        worlds = Worlds(config)
        wid = worlds.bind("sim_vision", "session", scene(), "first")

        class Proposal:
            calls = 0

            def _call(self, stage, prompt, content, schema, **kw):
                self.calls += 1
                if change == "revision":
                    worlds.store.apply(wid, movement(base_revision=1))
                if change == "retire":
                    worlds.bind("sim_vision", "session", scene(), "replacement")
                return {"point_xy": [700, 500]}

        model = Proposal()
        async with serve(worlds, model) as client:
            response = await client.post(
                f"/worlds/{wid}/observations", headers=bearer(BRAIN), json=inventory()
            )
            assert response.status == 200
            if change == "navigation":
                worlds.store.apply(wid, movement(base_revision=1))
            body = {
                "robot_id": "robot",
                "observation_id": "old" if change == "wrong_id" else "first",
                "base_revision": worlds.store.snapshot(wid)["world_revision"],
                "instruction": "放到工作面空闲区域",
                "members": [{"item_id": 1, "support_id": 2}],
            }
            r = await client.post(
                f"/worlds/{wid}/placement", headers=bearer(SIM), json=body
            )
            data = await r.json()
            assert model.calls == int(change not in ("wrong_id", "navigation"))
            if change == "none":
                assert (
                    r.status == 200
                    and not data["executed"]
                    and not data["dispatchable"]
                )
                (point,) = data["placements"]
                assert point["observation_id"] == "first" and point["pixel_xy"] == [
                    44,
                    20,
                ]
                assert worlds.store.snapshot(wid)["world_revision"] == 1
            else:
                assert r.status == 409 and data == {"error": "stale_view"}

    asyncio.run(scenario())


def test_partial_image_invalidates_entire_observation(config):
    async def scenario():
        worlds = Worlds(config)
        sample = inventory()
        content = base64.b64decode(sample["image_base64"])[:64]
        sample["image_base64"] = base64.b64encode(content).decode()
        async with serve(worlds) as client:
            resp = await client.post(
                "/worlds/lab/observations", headers=bearer(BRAIN), json=sample
            )
            assert resp.status == 422
            assert worlds.store.snapshot("lab")["world_revision"] == 0

    asyncio.run(scenario())


def test_agent_middleware_limits_control_token_to_world_routes(config):
    from unittest.mock import AsyncMock, Mock

    from robot_agent_brain.web.service import create_http_app

    async def scenario():
        # The middleware is real. No production supervisor, OLS or model startup.
        service = Mock(worlds=Worlds(config))
        service.app.sessions = {}
        service.tasks.queued.return_value = []
        service.supervisor.close = AsyncMock()
        service.config.reliability.request_timeout = 2
        service.config.execution_enabled = False
        service.runtime_info.return_value = {
            "operation_only": True,
            "runtime_mode": "real",
        }
        async with TestClient(TestServer(create_http_app(service))) as client:
            for token in (None, CTRL):
                response = await client.get(
                    "/brainCapabilities", headers=bearer(token) if token else {}
                )
                assert response.status == 401
            response = await client.get("/brainCapabilities", headers=bearer(BRAIN))
            assert response.status == 200
            assert "world_task/1" in (await response.json())["capabilities"]
            response = await client.post(
                "/worlds/lab/events", json=movement(), headers=bearer(CTRL)
            )
            assert response.status == 200
            response = await client.get("/worlds/lab", headers=bearer(BRAIN))
            assert (await response.json())["world_revision"] == 1

    asyncio.run(scenario())


def test_local_crop_reprojects_and_retains_untouched_identity(config, tmp_path):
    from robot_agent_brain.v4.vision import RealVisionProvider
    from robot_agent_brain.world.runtime import ingest

    worlds = Worlds(config)
    calls = []

    class Detector:
        def _call(self, stage, prompt, content, schema, **kw):
            calls.append(stage)
            if stage == "inventory":
                return {
                    "objects": [
                        {
                            "ref": 2,
                            "kind": "worktop",
                            "label": "工作面",
                            "support": "surface",
                            "bbox_2d": [0, 0, 1000, 1000],
                        }
                    ]
                }
            assert stage == "inventory_local"
            return {
                "objects": [
                    {
                        "ref": 3,
                        "kind": "component",
                        "label": "零件",
                        "bbox_2d": [200, 200, 800, 800],
                    }
                ]
            }

    image = Image.new("RGB", (300, 300), "white")

    def read(idx):
        data = BytesIO()
        image.save(data, "PNG")
        return ingest(
            worlds,
            "lab",
            "robot",
            RealVisionProvider(data.getvalue(), 1),
            tmp_path,
            Detector(),
            str(idx),
        )

    assert read(1)[0] == "global"
    image.paste((25, 25, 25), (50, 50, 75, 75))
    route, snap = read(2)
    assert route == "local"
    assert len(snap["entities"]) == 2 and snap["entities"][0]["entity_id"] == 1
    x, y, u, v = snap["entities"][1]["last_observation"]["bbox_2d"]
    assert 100 < x < u < 300 and 100 < y < v < 300
    route, static = read(3)
    assert route == "reuse" and calls == ["inventory", "inventory_local"]
    assert static["robots"]["robot"]["visible_ids"] == [1, 2]


def test_media_failure_cannot_publish_a_partial_view(config):
    worlds = Worlds(config)
    body = inventory()
    body.pop("image_base64")
    body["event_type"] = "observation"

    def failed():
        raise OSError("no space")

    with pytest.raises(OSError):
        worlds.store.apply("lab", body, persist_image=failed)
    assert worlds.store.snapshot("lab")["world_revision"] == 0


def test_no_camera_requires_explicit_request():
    from robot_agent_brain.web.protocol import PhotoTask, WorldPhotoTask

    data = {
        "sessionID": "s",
        "clientRequestID": "x",
        "browserID": "b",
        "command": "继续",
    }
    with pytest.raises(ValidationError):
        WorldPhotoTask(**data)
    photo = dict(data, image_base64="abc", camera_id=1)
    assert PhotoTask(**photo).model_dump() == WorldPhotoTask(**photo).model_dump()
    assert WorldPhotoTask(**data, graph_only=True).graph_only
    with pytest.raises(ValidationError):
        WorldPhotoTask(**photo, graph_only=True)
    with pytest.raises(ValidationError):
        WorldPhotoTask(**photo, observation_revision=1)
