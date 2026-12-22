"""Campaign grading uses frozen expectations and raw artifacts, without online dependencies."""

import hashlib
import json
from pathlib import Path

import pytest


@pytest.fixture(scope="module")
def grader():
    with pytest.MonkeyPatch.context() as patch:
        patch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
        from scripts.fusion import grade_v3

        yield grade_v3


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def source(user, parts, *, legacy=False):
    steps = []
    offset = 0
    for part in parts:
        i = user.index(part, offset)
        offset = i + len(part)
        if legacy:
            steps.append({"instruction": part, "start": i, "end": offset})
        else:
            steps.append(
                {"source_text": part, "source_span": [i, offset], "origin": "current", "instruction": "expanded"}
            )
    return {"user": user, "context": {"source_steps": steps, "prepared": 0, "reused": False, "change": None}}


def identity(version):
    return {"scene_id": 10, "scene_version": version, "scene_sub_version": 0, "sceneDigest": f"scene-{version}"}


def scene(oid=8, color=False):
    components = [{"component_type": "Semantic", "properties": {"semantic_name": "apple"}}]
    if color:
        components.append({"component_type": "MeshRenderer", "properties": {"forceOverrideColor": "#0000FF"}})
    return {"objects": [{"object_id_in_scene": oid, "components": components}]}


@pytest.fixture
def campaign(grader, tmp_path, monkeypatch):
    """Test actual manifest → grading → comparison. Scores intentionally disagree."""
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    prompts = ["增加一个苹果", "把它改成蓝色"]
    for file, content in {
        "operation_matrix_zh.txt": f"24 {' / '.join(prompts)}",
        "state_checks.txt": "[pair]\n24 a | a a=blue\n",
    }.items():
        (inputs / file).write_text(content, encoding="utf-8")
        monkeypatch.setitem(grader.FROZEN, file, hashlib.sha256(content.encode()).hexdigest())
    batch = tmp_path / "run" / "batch"
    case = batch / "sessions/excel-row-0024"
    write(batch / "input.json", {"sessions": [{"name": case.name, "instructions": prompts}]})
    write(case / "session.json", {"name": case.name, "sessionID": "s"})
    for turn, text in enumerate(prompts, 1):
        folder = case / "turns" / f"{turn:04d}"
        before = scene() if turn == 2 else {"objects": []}
        write(folder / "before_scene.json", before)
        write(folder / "before_scene_identity.json", identity(turn - 1))
        write(folder / "scene.json", scene(color=turn == 2))
        write(folder / "scene_identity.json", identity(turn))
        decision = {"intent": "new_task", "steps": source(text, [text])["context"]["source_steps"]}
        details = {"stage": "decision_router", "request_id": f"jev-{turn}"}
        # Wrong predictions must not become route labels.
        route = "scene_edit" if turn == 1 else "scene_query"
        call = dict(details, status="succeeded", clauses=[text], routes=[route], guard_status="passed")
        write(tmp_path / f"diagnostics/decision_router/jev-{turn}.json", {"task_id": turn, "call": call})
        metrics = {
            "context_decomposition": {"decision": decision},
            "model_stage_counts": {"decision_router": 1},
            "model_call_details": [details],
        }
        receipt = dict(identity(turn), transactionID=str(turn), status="committed")
        write(
            folder / "task_result.json",
            {
                "taskID": turn,
                "sessionID": "s",
                "outcome": "scene_updated",
                "commitReceipts": [receipt],
                "metrics": metrics,
            },
        )
    write(
        folder / "canonical_payload.json",
        {
            "scene_edit": {
                "entities": [
                    {"entity_id": "subject", "scene_object_ids": [99]},
                    {"entity_id": "reference", "scene_object_ids": [8]},
                ],
                "operations": [{"target": "subject", "reference": "reference"}],
            },
        },
    )
    write(
        folder / "artifacts/scene_patch.json",
        {"scene_id": 10, "base_scene_version": 1, "operations": [{"object_id_in_scene": 8}]},
    )
    return folder


def test_independent_labels_feed_compare_without_using_model_verdicts(campaign, grader, tmp_path):
    out = tmp_path / "grades"
    path, grades = grader.save_grades(tmp_path, "zh", "run", out)
    assert path == out / "run_dimensions.json"
    first, second = grades
    assert first["context"] is first["binding"] is None
    assert first["split"] is second["split"] is True
    assert second["context"] is False and second["binding"] is True and second["skill"] is None
    assert second["evidence"]["target_ids"] == [8]
    assert second["evidence"]["canonical_target_ids"] == [99]
    assert second["expected_routes"] == ["scene_edit"]
    stats = grader.report.compare(tmp_path, tmp_path / "result", v3=["run"], v3_dimensions=out)["totals"]["v3"]
    assert stats["accuracy"]["jev"]["passed"] == 1 and stats["accuracy"]["jev"]["total"] == 2
    assert stats["accuracy"]["context"]["total"] == 1 and stats["accuracy"]["context"]["passed"] == 0
    assert stats["accuracy"]["binding"]["passed"] == 1
    assert stats["accuracy"]["skill"]["total"] == 0
    assert stats["dimension_sources"] == {"grade_v3/1/zh": 2}


def test_wrong_observed_patch_and_missing_patch_are_distinct(campaign, grader, tmp_path):
    p = campaign / "artifacts/scene_patch.json"
    data = grader.report.read(p)
    data["operations"].append({"object_id_in_scene": 9})
    write(p, data)
    assert grader.grade_suite(tmp_path, "zh", "run")[1]["binding"] is False
    p.unlink()
    g = grader.grade_suite(tmp_path, "zh", "run")[1]
    assert g["binding"] is None and g["evidence"]["binding_skip"] == "missing_committed_patch"
    write(campaign / "before_scene_identity.json", identity(50))
    g = grader.grade_suite(tmp_path, "zh", "run")[1]
    assert g["binding"] is g["context"] is None and g["evidence"]["target_skip"] == "previous_commit_unverified"


def test_effect_scope_is_not_a_dimension_label(campaign, grader, tmp_path):
    path = tmp_path / "audit/run_effects.json"
    projection = {"taskID": 1, "expected": "a", "ok": True, "after": identity(1)}
    write(path, {"24.1": projection, "24.2": {"taskID": 2, "ok": False}})
    g = grader.grade_suite(tmp_path, "zh", "run")[1]
    assert g["binding"] is True and g["context"] is False
    write(path, {"24.1": dict(projection, taskID=44)})
    with pytest.raises(ValueError, match="Stale effect projection"):
        grader.grade_suite(tmp_path, "zh", "run")


def test_unknown_or_modified_source_is_rejected(campaign, grader, tmp_path):
    path = tmp_path / "run/batch/input.json"
    data = grader.report.read(path)
    data["sessions"][0]["instructions"][0] = "增加一根香蕉"
    write(path, data)
    with pytest.raises(ValueError, match="user history"):
        grader.grade_suite(tmp_path, "zh", "run")
    (tmp_path / "inputs/operation_matrix_zh.txt").write_text("24 changed", encoding="utf-8")
    with pytest.raises(ValueError, match="Unknown revision"):
        grader.grade_suite(tmp_path, "zh", "run")


def test_manual_sidecar_and_conflicting_routes_are_protected(campaign, grader, tmp_path):
    grade = {"session": "s", "turn": 1, "row": 24, "task": 1, "source": "manual", "expected_routes": ["scene_edit"]}
    write(tmp_path / "audit/run_dimensions.json", [grade])
    with pytest.raises(ValueError, match="Existing independent grades"):
        grader.save_grades(tmp_path, "zh", "run")
    path = tmp_path / "run/batch/input.json"
    data = grader.report.read(path)
    data["sessions"][0]["turn_expectations"] = [{"routes": ["robot_task"]}, {}]
    write(path, data)
    with pytest.raises(ValueError, match="Conflicting route labels"):
        grader.report.load_suite(tmp_path, "run")


@pytest.mark.parametrize("legacy", [True, False])
def test_split_requires_actions_not_only_count_or_offsets(grader, legacy):
    text = "先增加三个苹果，再把它们按一行排列，最后把最左边的苹果改成蓝色"
    groups = grader.action_groups("120", 107, 1, text)
    proof = {}
    row = source(text, ["增加三个苹果", "把它们按一行排列", "把最左边的苹果改成蓝色"], legacy=legacy)
    passed, matched = grader.split_score(row, groups, proof)
    assert passed and proof["requires_multiple_steps"]
    assert grader.routes("120", 107, 1, {"instructions": [text]}, matched) == [
        "scene_edit",
        "scene_layout",
        "scene_edit",
    ]
    missing_word = source(text, ["增加三个苹果", "把它们按一行", "把最左边的苹果改成蓝色"], legacy=legacy)
    assert grader.split_score(missing_word, groups, {})[0] is False
    merged = source(text, ["先增加三个苹果，再把它们按一行排列", "最后把最左边的苹果改成蓝色"], legacy=legacy)
    assert grader.split_score(merged, groups, {})[0] is False
    merged["context"]["prepared"] = 1
    assert grader.split_score(merged, groups, {})[0] is None


def test_accepted_grouping_and_user_pronouns(grader):
    text = "先增加一个苹果和一根香蕉，再把苹果改成紫色，把香蕉改成绿色"
    groups = grader.action_groups("120", 93, 1, text)
    assert sorted(map(len, groups)) == [2, 3]
    for parts in groups:
        assert grader.split_score(source(text, parts), groups, {})[0] is True
    data = {
        "scene_edit": {
            "operations": [{"target": "a"}],
            "entities": [
                {"entity_id": "a", "semantic_name": "apple", "exclude_scene_object_ids": [3], "quantity_mode": "all"}
            ],
        }
    }
    assert grader.canonical_ids(data, {2, 3, 4}, {}) == {2, 4}
    assert grader.canonical_ids(data, {2, 4}, {}) is None


def test_skill_order_arm_and_plan_identity_are_independent_from_binding(grader, tmp_path):
    write(tmp_path / "before_scene_identity.json", identity(0))
    commands = [
        {"skill_name": "PickUp", "parameters": {"target": 7}, "arm": "arm2"},
        {"skill_name": "PickUp", "parameters": {"target": 8}, "arm": "arm1"},
    ]
    plan = {"scene_id": 10, "scene_version": 0, "scene_digest": "scene-0", "commands": commands}

    def assess():
        write(tmp_path / "task_result.json", {"plan": plan, "outcome": "failed"})
        grade = {"evidence": {}, "skill": None, "binding": None}
        grader.plan_score(tmp_path, (23, 1), {7: {}, 8: {}}, {}, grade)
        return grade

    first = assess()
    assert first["binding"] and first["skill"] is False
    commands[0]["arm"], commands[1]["arm"] = "arm1", "arm2"
    assert assess()["skill"] is True
    commands.append(commands[0])
    assert assess()["skill"] is False
    plan["scene_digest"] = "wrong"
    assert assess()["skill"] is None


def test_previous_plan_does_not_imply_held_object(grader, tmp_path):
    tray = {44: {"components": [{"component_type": "Semantic", "properties": {"semantic_name": "tray"}}]}}
    folder = tmp_path / "0003"
    history = {(25, 2): {"outcome": "plan_ready", "executed": False}}
    assert grader.plan_options((25, 3), tray, history, folder) == [[("PickUp", 7), ("PlaceOn", 44)]]
    history[25, 2] = {"outcome": "scene_updated", "executed": True}
    assert grader.plan_options((25, 3), tray, history, folder) == []
    history[25, 2]["verified_runs"] = 1
    previous = tmp_path / "0002/task_result.json"
    pick = {"skill_name": "PickUp", "parameters": {"target": 8}, "arm": "arm1"}
    write(previous, {"plan": {"commands": [pick]}})
    assert grader.plan_options((25, 3), tray, history, folder) == []
    pick["parameters"]["target"] = 7
    write(previous, {"plan": {"commands": [pick]}})
    assert grader.plan_options((25, 3), tray, history, folder) == [[("PlaceOn", 44)]]
    write(folder / "before_scene_identity.json", identity(0))
    command = {"skill_name": "PlaceOn", "arm": "arm2", "parameters": {"target": 44}}
    plan = {"scene_id": 10, "scene_version": 0, "scene_digest": "scene-0", "commands": [command]}
    write(folder / "task_result.json", {"plan": plan})
    grade = {"evidence": {}}
    grader.plan_score(folder, (25, 3), tray, history, grade)
    assert grade["binding"] is True and grade["skill"] is False


def test_mixed_route_and_multi_step_eligibility_are_external(grader):
    user = "Add an apple and make it blue. Then add a basket and move the apple to the right of the basket."
    groups = grader.action_groups("en", 42, 1, user)
    assert len(groups[0]) == 4
    merged = source(
        user, ["Add an apple and make it blue", "add a basket and move the apple to the right of the basket"]
    )
    proof = {}
    assert grader.split_score(merged, groups, proof)[0] is False
    assert proof["requires_multiple_steps"]
    case = {"instructions": ["加四个苹果，让它们在桌面中央排成两行两列，再把桌面右半边的两个苹果改成蓝色"]}
    expected = grader.action_groups("120", 108, 1, case["instructions"][0])
    assert grader.routes("120", 108, 1, case, expected[0]) == ["scene_edit", "scene_layout", "scene_edit"]
