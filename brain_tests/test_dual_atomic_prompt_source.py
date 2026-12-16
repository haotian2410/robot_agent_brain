from robot_agent_brain.models.prompts import (
    build_atomic_skill_prompt, build_dual_atomic_skill_prompt,
    build_atomic_draft_output_rules,
)


def test_single_and_dual_share_control_source_with_distinct_output_envelopes(tmp_path):
    source = tmp_path / "skill.md"
    source.write_text("Control reviewed skill specification: fixture only", encoding="utf-8")
    single, single_sha = build_atomic_skill_prompt(source)
    dual, dual_sha = build_dual_atomic_skill_prompt(source)
    assert single_sha == dual_sha and single_sha is not None
    assert source.read_text() in single and source.read_text() in dual
    assert build_atomic_draft_output_rules() in single
    assert build_atomic_draft_output_rules() not in dual
    assert '"operations"' in dual and '"steps"' in dual
    assert "stages" not in dual


def test_package_has_no_retired_staged_prompt():
    from importlib.resources import files
    assert not files("robot_agent_brain.models").joinpath(
        "prompt_templates", "dual_skill_planning_v3.txt").is_file()


def test_active_planner_separates_skill_interface_and_brain_task_graph():
    from robot_agent_brain.config import BrainConfig
    path = BrainConfig().control_skill_prompt_path()
    single, single_sha = build_atomic_skill_prompt(path)
    dual, dual_sha = build_dual_atomic_skill_prompt(path)
    assert single_sha == dual_sha
    for prompt in (single, dual):
        assert "成功后保持对当前把手的夹持" in prompt
        assert "depends_on 只填写必须先成功的异臂命令" in prompt
        assert "## 4. 常用任务级 Skill Graph" not in prompt
    assert "open = Pick → pull → release → retreat" in single


def test_dual_examples_only_reach_the_dual_planner():
    single, _ = build_atomic_skill_prompt()
    dual, _ = build_dual_atomic_skill_prompt()
    assert "### 双臂示例" in dual and '"arm": "right"' in dual
    assert "### 双臂示例" not in single and '"arm": "right"' not in single
    assert "mechanism_state" in single
