"""OLS shortcuts select trusted Task templates without a planner or a live controller."""
import json

import pytest

from robot_agent_brain.web.protocol import StartTask
from robot_agent_brain.web.quick_tasks import compile_group, read_preset, validate_sequence
from robot_agent_brain.web.task_store import TaskStore
from robot_agent_brain.adapters.mujoco_textures import texture_view


def request(**fields):
    args = dict(sessionID="a", clientRequestID="b", browserID="c", command="", scene={},
                quickCommandIds=["a"], sceneDigest="1"*64)
    return StartTask(**{**args, **fields})


@pytest.mark.parametrize("fields", [
    {"quickCommandIds":[]}, {"quickCommandIds":["x", "x"]}, {"quickCommandIds":["../x"]},
    {"quickCommandIds":["q"] * 21}, {"command":"text"}, {"runtime_mode":"real"},
    {"commands":[]}, {"change_kind":"platform_rebind"},
])
def test_envelope(fields):
    with pytest.raises(ValueError):
        request(**fields)


def test_fingerprint():
    old = StartTask(
        sessionID="a", clientRequestID="b", browserID="c", command="normal", scene={}, sceneDigest="1"*64)
    assert "quickCommandIds" not in TaskStore._payload(old)
    assert TaskStore._payload(request(runtime_mode="sim_vision"))["quickCommandIds"] == ["a"]


def command(ident, skill, arm, tgt, **kwargs):
    return dict(command_id=ident, skill_name=skill, arm=arm, depends_on=[], parameters=dict(target=tgt, **kwargs))


def template(*rows):
    return dict(schema_version="2.0", commands=list(rows))


def test_multi_select():
    tasks = {key:template(command("p", "PickUp", arm, obj),
                          command("r", "PlaceOn", arm, obj, return_to_pickup="p"))
             for key, arm, obj in [("a", "arm1", 7), ("b", "arm2", 8)]}
    cmds, ids = compile_group(tasks, ["b","a"], {"arm1","arm2"})
    assert list(ids.values()) == ["b","b","a","a"]
    assert cmds[2]["depends_on"] == ["2"]
    assert cmds[3]["parameters"]["return_to_pickup"] == "3"
    validate_sequence(cmds)
    with pytest.raises(ValueError, match="occupied"):
        validate_sequence(cmds, {"arm2":9})
    with pytest.raises(ValueError, match="occupied"):
        validate_sequence([cmds[0],cmds[0]])
    with pytest.raises(ValueError, match="empty"):
        validate_sequence([cmds[1]])
    with pytest.raises(ValueError, match="unsupported"):
        compile_group({"a":template(command("1","Wait","arm1",1))}, ["a"], {"arm1"})


@pytest.mark.parametrize("mode", ["sim_truth","sim_vision"])
def test_preset_identity(tmp_path, mode):
    folder = tmp_path / "scenes/3"
    folder.mkdir(parents=True)
    (folder.parent/"scene_index.json").write_text(json.dumps({"by_id":{"3":"file"}}))
    header = dict(scene_name="test", scene_id=3, scene_version=4)
    live = dict(**header, quick_commands=[dict(id="a", command_zh="拿起", command_en="Pick")],
                objects=[dict(object_id_in_scene=7,object_name_in_scene="a",components=[])],
                scene_config=dict(arms=[dict(arm_name="arm1")]))
    (folder/"file.json").write_text(json.dumps(live))
    req = request(scene=live, runtime_mode=mode)
    with pytest.raises(ValueError, match="quick_file_missing"):
        read_preset(tmp_path, req)
    (folder/"quick_tasks.json").write_text(json.dumps(dict(**header,tasks={"a":template(command("1","PickUp","arm1",7))})))
    assert read_preset(tmp_path, req).label == "Pick"
    req.scene["objects"][0]["object_name_in_scene"]="changed"
    with pytest.raises(ValueError, match="quick_object_mismatch"):
        read_preset(tmp_path, req)


def test_texture_view(tmp_path):
    from PIL import Image
    root = tmp_path/"assets"
    model = root/"models/3"
    model.mkdir(parents=True)
    (model/"a.mtl").write_text("map_Kd texture.jpg\n")
    (model/"a.obj").write_bytes(b"geometry")
    Image.new("RGB",(5,5),"red").save(model/"texture.jpg")
    scene=dict(objects=[dict(components=[dict(component_type="MetadataRef",properties=dict(type="model",path="models/3"))])])
    view = texture_view(root,scene,tmp_path)
    assert (view/"models/3/a.obj").read_bytes()==b"geometry"
    assert (view/"models/3/a.mtl").read_text()=="map_Kd texture.jpg.png\n"
    assert (model/"a.mtl").read_text()=="map_Kd texture.jpg\n"
    with Image.open(model/"texture.jpg") as src, Image.open(view/"models/3/texture.jpg.png") as dst:
        assert src.tobytes()==dst.tobytes()


@pytest.mark.parametrize("mode", ["sim_truth", "sim_vision"])
def test_quick_job_no_visual_or_language_route(tmp_path, mode):
    from types import SimpleNamespace
    from robot_agent_brain.web.service import AgentService
    store = TaskStore(tmp_path / "jobs.db")
    try:
        sid = store.activate("c", runtime_mode=mode)
        req = request(sessionID=sid, language="zh-CN", quickCommandIds=["x", "y"])
        job, fresh = store.submit(req, turn_locale=True)
        assert fresh and job["response_language"] == "zh-CN"
        assert store.submit(req)[1] is False
        with pytest.raises(ValueError, match="idempotency_conflict"):
            store.submit(request(sessionID=sid, language="zh-CN", quickCommandIds=["y","x"]))
        # No app, visual provider, router or model is installed at this boundary.
        stub = SimpleNamespace(tasks=store, _execute_task=lambda i,record: record["payload"]["quickCommandIds"])
        assert AgentService.execute(stub, job["id"]) == ["x","y"]
    finally:
        store.close()


def test_reject_unknown_arm_forward_edge_and_conflicting_selection():
    one=command("1","PickUp","arm1",1)
    with pytest.raises(ValueError,match="arm_invalid"):
        compile_group({"a":template(one)},["a"],{"arm2"})
    with pytest.raises(ValueError,match="dependency"):
        compile_group({"a":template(dict(one,depends_on=["2"]))},["a"],{"arm1"})
    with pytest.raises(ValueError,match="quick_template_invalid"):
        compile_group({"a":template(one)},["a","missing"],{"arm1"})
    with pytest.raises(ValueError,match="quick_same_source"):
        validate_sequence([dict(skill_name="PickAndPlace",arm="arm1",parameters={
            "PickUp":{"target":1},"PlaceOn":{"target":1}})])
