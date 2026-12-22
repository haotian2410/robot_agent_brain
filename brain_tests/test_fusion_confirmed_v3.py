"""Confirmed prior facts, restart, and the real V3 plan-only path. No network."""
from copy import deepcopy
import json

import httpx
import pytest

from scripts.fusion import confirmed_v3 as replay
from test_component_runtime import object_
from test_native_dual_arm_assignment import scene as dual_scene


def read(path):
    return json.loads(path.read_text())


@pytest.fixture
def presets(tmp_path, dual_scene):
    """Small versions of the two public preset shapes, also usable outside a run folder."""
    def item(oid, name, category="graspable", support=1):
        row = object_(oid, name, category, support=support, position=(oid / 100, 0, .6)).model_dump(mode="json")
        row["object_name_in_scene"] = name
        row["components"].append({"component_type": "MetadataRef",
                                  "properties": {"type": "model", "path": f"$LIBRARY_SERVER/{oid}"}})
        return row
    for key in ("03", "06"):
        doc = {"scene_schema_version": 1, "scene_id": int(key), "scene_version": 1,
               "scene_name": key, "objects": [item(1, "table", "surface", None)]}
        if key == "06":
            original = dual_scene.raw_document()
            doc["scene_config"] = original["scene_config"]
            doc["objects"].extend(o for o in original["objects"] if o["object_id_in_scene"] in (2, 3))
            doc["objects"].extend([item(10, "bottle", "articulated_object"), item(15, "mug"),
                                   item(13, "gripper", "end_effector")])
        else:
            original = dual_scene.raw_document()
            doc["scene_config"] = {"arm_count": 1, "arms": original["scene_config"]["arms"][:1]}
            doc["objects"].extend(o for o in original["objects"] if o["object_id_in_scene"] == 2)
            doc["objects"].extend([item(7, "apple"), item(8, "banana"),
                                   item(12, "basket", "placement"), item(13, "tray", "placement")])
        (tmp_path / f"{key}.json").write_text(json.dumps(doc))
    return tmp_path


def invoke(presets, out, *args):
    return replay.main(["--presets", str(presets), "--out", str(out), *args])


@pytest.mark.parametrize("key", [*replay.CORE, "C06-explicit"])
def test_confirmed_resume_after_disk_restart(key, presets, tmp_path, monkeypatch):
    def no_socket(*args, **kwargs):
        pytest.fail("Unexpected network transport")
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", no_socket)
    case = replay.CASES[key]
    out = tmp_path / "run"
    assert invoke(presets, out, "--stub", "--case", key) == 0
    summary = read(out / "summary.json")
    assert summary["mode"] == "stub" and summary["totals"] == {"passed": 1}
    owner = key + "-01"
    folder = out / owner
    prior = read(folder / "initial_state.json")
    row = read(folder / "result.json")
    final = read(folder / "sessions" / owner / "session_state.json")
    assert prior["revision"] == 1 and final["revision"] == 2
    assert prior["scene"] == final["scene"]
    assert prior["execution_checkpoint"] == final["execution_checkpoint"]
    assert prior["holding_by_arm"] == final["holding_by_arm"]
    assert not final["dispatched_requests"] and not final["pending_execution_request"]
    assert row["before"]["completed_steps"] == [case.previous] and not row["before"]["remaining_steps"]
    assert row["response"]["outcome"] == "plan_ready" and row["response"]["executed"] is False
    assert row["fixture"]["scene_digest"] != row["fixture"]["preset_digest"]
    stages = [c["stage"] for c in row["calls"]]
    assert stages == ["context_decomposition", "decision_router", "task_understanding"] + (
        [] if case.pour else ["skill_planning"])
    diagnostic, = (folder / "diagnostics/task_understanding").glob("*.json")
    payload = json.loads(read(diagnostic)["request"]["messages"][-1]["content"])
    assert payload == {"instruction": row["turn"]["instruction"],
                       "step_references": dict.fromkeys(row["grants"], "bound")}
    pending, = final["conversation_memory"]["pending_context"]
    assert pending["instruction"] != case.previous
    commands = row["response"]["plan"]["commands"]
    if case.pour:
        assert prior["holding_by_arm"] == {"arm1": None, "arm2": 15}
        assert row["before"]["holding"] == {"arm1": "empty", "arm2": "mug"}
        assert row["turn"]["held_roles"] == ["d"]
        pick, pour, put = commands
        assert pick["parameters"]["target"] == 10 and put["arm"] == "arm1"
        assert (pour["parameters"]["source"], pour["parameters"]["target"]) == (10, 15)
        assert (pour["pouring_arm"], pour["receiving_arm"]) == ("arm1", "arm2")
        pick["parameters"]["target"] = 15
        assert "wrong_held_arm_or_pour" in replay.check_plan(case, row)
    else:
        transfer, = commands
        params = transfer["parameters"]
        assert (params["PickUp"]["target"], params["PlaceOn"]["target"]) == case.expected
        assert row["fixture"]["support"] == 12
        replayed = deepcopy(transfer)
        replayed["parameters"]["PickUp"]["target"] = case.previous_object
        replayed["parameters"]["PlaceOn"]["target"] = 12
        commands.insert(0, replayed)
        assert "unexpected_transfer_sequence" in replay.check_plan(case, row)
    row["grants"] = {}
    assert "missing_or_wrong_instance_grant" in replay.check_plan(case, row)


def test_missing_confirmation_cannot_count_as_a_restored_grasp(presets, tmp_path, monkeypatch):
    original = replay.fixture
    def damaged(*args):
        session, state = original(*args)
        session.execution_checkpoint["snapshot"]["arms"]["arm2"]["confirmation"]["confirmed"] = False
        return session, state
    monkeypatch.setattr(replay, "fixture", damaged)
    out = tmp_path / "run"
    assert invoke(presets, out, "--case", "C06") == 1
    row = read(out / "C06-01/result.json")
    assert "GRASP_RESTORE_FAILED" in row["error"] and not row["calls"]


@pytest.mark.parametrize("key,suffix", [("C05", ""), ("C11", "。")])
def test_followup_cannot_reintroduce_an_old_transfer_even_with_valid_handles(key, suffix, presets,
                                                                             tmp_path, monkeypatch):
    def transport(case):
        def wrong_completion(request):
            stage = json.loads(request.content)["response_format"]["json_schema"]["name"]
            if stage == "context_decomposition":
                answer = {"intent": "follow_up", "steps": [{
                    "source_text": case.current, "instruction": case.previous + suffix,
                    "references": {"previous.source": "source", "previous.destination": "destination"}}]}
            else:
                assert stage == "routes", "Replayed operation reached U or S"
                answer = {"r": "1R"}
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
                "message": {"content": json.dumps(answer)}}]})
        return httpx.MockTransport(wrong_completion)
    monkeypatch.setattr(replay, "mock_transport", transport)
    out = tmp_path / "run"
    assert invoke(presets, out, "--case", key) == 1
    row = read(out / (key + "-01") / "result.json")
    assert row["verdict"] == "safe_clarification"
    assert row["response"]["error"]["code"] == "context_completed_replay"
    assert "plan" not in row["response"]


def test_clarification_is_separate_from_a_successful_plan(presets, tmp_path, monkeypatch):
    def clarify(request):
        assert json.loads(request.content)["response_format"]["json_schema"]["name"] == "context_decomposition"
        content = json.dumps({"intent": "clarify", "question": "需要把哪个物体放进托盘？"})
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": content}}]})
    monkeypatch.setattr(replay, "mock_transport", lambda _: httpx.MockTransport(clarify))
    out = tmp_path / "run"
    assert invoke(presets, out, "--case", "C11") == 1
    assert read(out / "summary.json")["totals"] == {"safe_clarification": 1}
    row = read(out / "C11-01/result.json")
    assert len(row["calls"]) == 1 and "plan" not in row["response"]


@pytest.mark.parametrize("options", [["--url", "https://example.invalid/v1"],
                                      ["--router-url", "http://localhost:8100/v1"]])
def test_inference_requires_explicit_local_endpoints(options, tmp_path):
    with pytest.raises(SystemExit, match="2"):
        invoke(tmp_path, tmp_path / "never", *options)
    assert not (tmp_path / "never").exists()
