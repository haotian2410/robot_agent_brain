"""Task summaries describe what really happened, including intermediate reads."""
from types import SimpleNamespace as Obj

import pytest

from robot_agent_brain.response_language import localize_public
from robot_agent_brain.web.model_trace import task_metrics
from robot_agent_brain.web.service import AgentService
from test_composite_orchestrator import COUNT, LEFT, RIGHT, THREE, walk
from test_fusion_router import provider


def test_query_result_survives_later_edit_and_contains_no_guessed_results(tmp_path):
    result = walk(tmp_path, [THREE[2],THREE[0]], [COUNT,LEFT], "数一下苹果，再把苹果向左移动10厘米").result
    first, second = result["metrics"]["steps"]
    assert result["outcome"] == "scene_updated"
    assert first["answer"] in result["reply"]
    assert "1" in first["answer"]
    assert first["scene_digest_before"] == first["scene_digest_after"] == second["scene_digest_before"]
    assert second["scene_digest_after"] != first["scene_digest_after"]
    assert "answer" not in second


def test_multiple_answers_survive_web_localization_without_a_duplicate_summary():
    payload = dict(outcome="answered", reply="仅占位", metrics={"steps": [
        dict(step=1,state="completed",answer="Matching objects: 3."),
        dict(step=2,state="completed",answer="There is a red object."),
    ]})
    result = localize_public(payload, "en-US")
    assert "仅占位" not in result["reply"]
    assert result["reply"].count("Matching objects: 3.") == 1
    assert result["reply"].endswith("There is a red object.")


def test_all_motion_summary_fields_point_to_same_segment_when_last_step_is_an_edit():
    plans = [{"outcome":"scene_updated","plan":{"id":x},"planSummary":{"id":x},
              "_artifact_paths":{"commands":f"{x}.json"}} for x in [1,2]]
    records = [dict(step=k,state="completed",instruction="ok",outcome="scene_updated",verdict="ok")
               for k in (1,2,3)]
    result = AgentService.composite_result(Obj(COMPOSITE_PRIORITY=AgentService.COMPOSITE_PRIORITY,
                         _step_mark=str), records, [*plans,{"outcome":"scene_updated"}], records)
    assert result["plan"]["id"] == result["planSummary"]["id"] == 2
    assert result["_artifact_paths"]["commands"] == "2.json"


def test_web_task_scope_survives_retry_and_exception_and_never_exports_raw_prompts():
    model, _ = provider()
    model.calls.append(dict(stage="task_understanding", status="failed"))
    model.last_raw_values["secret"] = True
    model.last_decomposition_pages = ["stale"]
    with pytest.raises(ValueError, match="simulated error"):
        with model.web_task(301):
            assert not model.calls and not model.last_raw_values and not model.last_decomposition_pages
            model.calls.extend([
                dict(stage="decision_router", raw="private", clauses=["private"], latency_s=.25,
                     usage=dict(prompt_tokens=5, completion_tokens=3)),
                dict(stage="task_understanding",status="failed",error="private"),
                dict(stage="task_understanding",status="succeeded",elapsed_seconds=1),
                dict(stage="skill_planning",status="succeeded",skill_md_path="/private"),
            ])
            model.last_raw_text["answer"]="private"
            model.fusion_router.payload = dict(test=1)
            metrics = task_metrics(model.calls)
            assert metrics["model_calls"] == 4
            assert metrics["understanding_calls"] == 2 and metrics["skill_planning_calls"] == 1
            assert metrics["model_call_details"][0]["prompt_tokens"] == 5
            assert metrics["model_call_details"][0]["elapsed_seconds"] == .25
            assert "private" not in str(metrics)
            raise ValueError("simulated error")
    assert model.fusion_router.payload is None and not model.calls and not model.last_raw_text
    with model.web_task(302):
        assert model.fusion_task_id == 302 and model.turn_id == "web-302" and not model.calls
