"""Offline invariants. None of these tests require a live model, Gateway or a robot."""

from types import SimpleNamespace as NS
from copy import deepcopy
from uuid import uuid4

import httpx
import pytest
from paths46 import ROOT, lines, read
from service46 import Lab, World, EMPTY
from robot_agent_brain.contracts.scene import ScenePatch
from robot_agent_brain.errors import BrainError
from robot_agent_brain.web.protocol import StartTask, digest
from judge46 import objmap, value, load
from edit46 import Fence
from ols46 import UNSUPPORTED
from route46 import gate_reason
from seal46 import check


@pytest.fixture(scope="module")
def lab():
    obj = Lab(ROOT / "regression" / "offline" / uuid4().hex)
    yield obj
    obj.close()


def sample():
    return read(ROOT / "ols_policy/inputs.json")[0]["before"]


def test_snapshot():
    check()


def test_complete_metadata(lab):
    policy = lab.colors
    for key, meta in policy.models.items():
        n = int(key.split("/")[-1])
        raw = lab.catalog.responses["model", n]["semantic_properties"]
        assert raw["object_id"] == n
        assert policy.capability(key) is raw.get("recolorable")
        if raw.get("recolorable") is False:
            with pytest.raises(BrainError, match=UNSUPPORTED):
                policy.require(key, 1)
        else:
            policy.require(key, 1)
    assert len(policy.models) == len(
        [k for k in lab.catalog.responses if k[0] == "model" and k[1] is not None]
    )


def test_patch_permissions_are_by_asset_not_scene_id(lab):
    world = World(sample(), lab.colors)
    assert value(objmap(world.world())[8], "MetadataRef")["path"] == "$LIBRARY_SERVER/14"
    change = dict(
        action="upsert_component",
        object_id_in_scene=8,
        component=dict(component_type="MeshRenderer", properties={"forceOverrideColor": "#3366CC"}),
    )
    patch = ScenePatch(
        scene_id=world.scene.scene_id, base_scene_version=world.scene.scene_version, operations=[change]
    )
    with pytest.raises(BrainError, match=UNSUPPORTED):
        lab.colors.patch(world.scene, patch)
    assert world.world() == sample() and not world.calls


def test_patch_cannot_publish_allowed_prefix(lab):
    scene = sample()
    dest = deepcopy(scene)
    entry = deepcopy(objmap(read(ROOT / "primary/edits/records/E001.json")["record"]["after"])[8])
    entry["object_id_in_scene"] = 14
    entry["components"].append(
        dict(component_type="MeshRenderer", properties={"forceOverrideColor": "#116644"})
    )
    dest["objects"].append(entry)
    lab.colors.publication(scene, dest)
    world = World(scene, lab.colors)
    objmap(dest)[8]["components"].append(
        dict(component_type="MeshRenderer", properties={"forceOverrideColor": "#0000FF"})
    )
    assert value(objmap(dest)[8], "MeshRenderer")["forceOverrideColor"] == "#0000FF"
    with pytest.raises(BrainError, match=UNSUPPORTED):
        world.handle(commit_request(scene, dest))
    assert not world.calls and world.world() == scene and world.next_id == 9


def test_unchanged_appearance_does_not_forbid_unrelated_edit(lab):
    scene = read(ROOT / "ols_policy/inputs.json")[8]["before"]
    doc = deepcopy(scene)
    doc["objects"] = [o for o in doc["objects"] if o["object_id_in_scene"] != 9]
    lab.colors.publication(scene, doc)
    value(objmap(doc)[8], "MeshRenderer")["forceOverrideColor"] = "#AABC99"
    with pytest.raises(BrainError, match=UNSUPPORTED):
        lab.colors.publication(scene, doc)


def test_nonmodel_references_are_not_assets(lab):
    doc = deepcopy(sample())
    row = objmap(doc)[8]
    value(row, "MetadataRef")["type"] = "robot"
    row["components"].append(
        dict(component_type="MeshRenderer", properties={"forceOverrideColor": "#AABC99"})
    )
    lab.colors.publication(EMPTY, doc)


def commit_request(before, after):
    expected = dict(
        scene_id=before["scene_id"],
        scene_version=before["scene_version"],
        scene_sub_version=before.get("scene_sub_version", 0),
        sceneDigest=digest(before),
    )
    return httpx.Request(
        "POST",
        "http://127.0.0.1:8168/commitWorld",
        json=dict(scene=after, transactionID="test", expected=expected),
    )


@pytest.mark.parametrize("changed", ["scene_id", "scene_version", "scene_sub_version", "scene_name"])
def test_stale_commit_is_rejected(lab, changed):
    original = sample()
    world = World(original, lab.colors)
    stale = deepcopy(original)
    stale[changed] = stale.get(changed, 0) + 1 if changed != "scene_name" else "stale branch"
    with pytest.raises(ValueError, match="scene_version_conflict"):
        world.handle(commit_request(stale, original))
    assert world.world() == original and not world.calls and world.receipt is None


@pytest.mark.parametrize("wrong", ["changed_neighbor", "wrong_delete", "extra_delete"])
def test_fence_blocks_excess_writes(wrong):
    original = read(ROOT / "ols_policy/inputs.json")[8]["before"]
    after = deepcopy(original)
    old = objmap(original)
    if wrong == "changed_neighbor":
        value(objmap(after)[8], "Transform")["position"][0] += 0.01
    drop = {"wrong_delete": {8}, "extra_delete": {8, 9}, "changed_neighbor": {9}}[wrong]
    after["objects"] = [r for i, r in objmap(after).items() if i not in drop]
    f = Fence(original, "remove", value(old[9], "MetadataRef")["path"], 9, None, None, None)
    with pytest.raises(ValueError, match="scope_"):
        f(original, after)
    assert not f.verified


def test_session_queue_and_request_identity(lab):
    sid = lab.start()
    req = StartTask(
        command="Delete this object",
        browserID="b",
        sessionID=sid,
        clientRequestID=uuid4().hex,
        scene=EMPTY,
        sceneDigest=digest(EMPTY),
    )
    first, fresh = lab.svc.tasks.submit(req)
    assert fresh
    retry, again = lab.svc.tasks.submit(req)
    assert not again and first["id"] == retry["id"]
    with pytest.raises(ValueError, match="idempotency_conflict"):
        lab.svc.tasks.submit(req.model_copy(update={"command": "Create an object"}))
    with pytest.raises(ValueError, match="task_busy"):
        lab.svc.tasks.submit(req.model_copy(update={"clientRequestID": uuid4().hex}))
    assert not lab.world.calls and lab.world.world() == EMPTY


def clean():
    session = NS(
        sync_state="synchronized",
        platform=NS(),
        pending_step_ledger=False,
        pending_conversation_turn_id=None,
        pending_execution_request=False,
        fusion_context={},
        robot_setup=None,
        arm_states=None,
        holding_object=None,
        holding_by_arm={},
        conversation_memory=NS(
            pending_context=None,
            unresolved_chain=None,
            goals=NS(has_proposal=False, queued_goals=[], lifecycle="done", remaining=[]),
        ),
    )
    view = NS(
        current="添加一个物品",
        blocked=False,
        pending=None,
        state=NS(state="done", blocked=False, unresolved=False),
    )
    req = NS(runtime_mode="sim_truth", new_task=False)
    return session, req, view


@pytest.mark.parametrize("mode", ["real", "sim_vision"])
def test_mode_gate(mode):
    s, q, v = clean()
    q.runtime_mode = mode
    with pytest.raises(ValueError, match="sim_truth_only"):
        gate_reason(s, q, v)


def test_pending_new_task_and_holding():
    s, q, v = clean()
    assert gate_reason(s, q, v) is None
    v.pending = True
    assert gate_reason(s, q, v) == "pending_goal"
    q.new_task = True
    assert gate_reason(s, q, v) is None
    s.holding_object = 1
    assert gate_reason(s, q, v) == "occupied_or_unknown"
    s.holding_object = None
    s.robot_setup = NS(mode="single")
    assert gate_reason(s, q, v) == "unknown_hands"
    s.arm_states = NS(arms={"single": NS(state_known=False)})
    assert gate_reason(s, q, v) == "occupied_or_unknown"


@pytest.mark.parametrize("unsafe", ["lease", "recovery", "unsynchronized", "reconcile", "unknown"])
def test_no_bypass_of_pending_execution(unsafe):
    s, q, v = clean()
    q.new_task = True
    if unsafe == "lease":
        s.platform.lease_state = "granted"
    if unsafe == "unknown":
        s.platform.lease_uncertain = True
    if unsafe == "recovery":
        s.pending_execution_request = True
    if unsafe == "reconcile":
        s.execution_reconciliation = True
    if unsafe == "unsynchronized":
        s.sync_state = "conflict"
    assert gate_reason(s, q, v) == "unverified"


@pytest.mark.parametrize("url", ["/updateTraj", "/get2DAABB", "/captureScene"])
def test_no_camera_or_controller(url):
    with pytest.raises(AssertionError, match="No movement"):
        World(EMPTY).handle(httpx.Request("POST", "http://127.0.0.1:8168" + url))


def test_real_records():
    for row in lines(ROOT / "inputs/edits.jsonl"):
        r = load(ROOT / "primary/edits/records" / (row["id"] + ".json"))
        tr = r["route"]
        assert tr["attempts"] == 1 and r["retry_checked"] and not r["result"].get("executed")
        assert r["commits"] <= 1
        if tr["lane"] == "edit":
            assert r["commits"] == 1 and not r["model_calls"] and tr["gate"]["embedding_calls"] == 1
            assert len(tr["plan"]["operations"]) == 1
        elif not r["commits"]:
            assert r["before"] == r["after"]
