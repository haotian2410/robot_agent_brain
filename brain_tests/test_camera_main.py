"""Check default routing, isolation and retained V4 camera features."""

from types import SimpleNamespace

import pytest

from brain_tests.test_world_graph_first import Fixture, frame
from robot_agent_brain.v4.vision import SimulationVisionProvider
from robot_agent_brain.world.runtime import graph_bundle
from robot_agent_brain.world.service import configure


def profile(path, **kw):
    return SimpleNamespace(output_dir=path, semantic_bundle=path / "semantic", **kw)


def test_default_camera_workspace(tmp_path):
    cfg = profile(tmp_path)
    memory = configure(cfg)
    assert not memory.private_api and memory.config.graph_first
    first = memory.bind("real", "a")
    assert configure(cfg).bind("real", "a") == first != memory.bind("real", "b")
    scene = SimpleNamespace(scene_id=3, scene_version=1)
    sim = memory.bind("sim_vision", "a", scene)
    assert first != sim == configure(cfg).bind("sim_vision", "a", scene)
    assert sim != memory.bind("sim_vision", "a", scene, "reset")
    assert memory.store.snapshot(sim)["retired"]
    assert configure(profile(tmp_path, camera_graph_enabled=False)) is None
    assert configure(SimpleNamespace(output_dir=tmp_path)) is None


@pytest.mark.parametrize("mode", ["sim_vision", "real"])
def test_direct_layout_stable_id_order(mode, tmp_path):
    class Layout(Fixture):
        def _call(self, stage, *args, **kwargs):
            if stage == "inventory":
                r = super()._call(stage, *args, **kwargs)
                r["objects"].append(
                    {
                        "ref": 33,
                        "label": "parcel",
                        "kind": "parcel",
                        "bbox_2d": [400, 150, 550, 300],
                    }
                )
                return r
            self.calls.append(stage)
            assert stage == "placement-1"
            return {
                "status": "layout",
                "support_id": 2,
                "count": 2,
                "member_ids": [1, 3],
                "placements": [
                    {"item_id": 3, "point_xy": [234, 69]},
                    {"item_id": 1, "point_xy": [259, 84]},
                ],
            }

    worlds = configure(profile(tmp_path))
    wid = worlds.bind(mode, "a", SimpleNamespace(scene_id=3, scene_version=1))
    model = Layout()

    def source():
        return (
            SimulationVisionProvider.from_frame(
                SimpleNamespace(camera_id="5", rgb=frame().rgb)
            )
            if mode == "sim_vision"
            else frame()
        )

    r = graph_bundle(
        worlds, wid, mode, model, tmp_path / "request", source, 1, "把包裹排成一排", []
    )
    assert model.calls == ["inventory", "placement-1"] and r["direct_layout"]
    assert [
        x["parameters"]["PickUp"]["entity_id"] for x in r["handoff"]["commands"]
    ] == [3, 1]
    assert all(
        x["parameters"]["PlaceOn"]["placement_2d"]["observation_id"]
        == r["observation_id"]
        for x in r["handoff"]["commands"]
    )
    assert not r["executed"] and not r["dispatchable"]


def test_trusted_frame_hands(tmp_path):
    worlds = configure(profile(tmp_path))
    wid = worlds.bind("real", "a")
    r = graph_bundle(
        worlds,
        wid,
        "real",
        Fixture(),
        tmp_path / "request",
        frame,
        1,
        "place parcel on stand",
        [],
        hand_reader=lambda meta: {
            "observation_id": meta["observation_id"],
            "hands": {"arm1": 1},
        },
    )
    assert r["handoff"]["commands"][0]["skill_name"] == "PlaceOn"
    assert worlds.store.snapshot(wid)["robots"]["local"]["hands"] == {"arm1": 1}
