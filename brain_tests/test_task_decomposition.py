"""The decomposition stage: what it may say, and what it may never decide.

Splitting an utterance is an optimisation over the existing single-turn path,
so every test here asks the same question in a different shape: does this
output describe work the user actually asked for, in the order they asked --
and if not, do we fall back rather than improvise?
"""
import json

import httpx
import pytest
from pydantic import ValidationError

from robot_agent_brain.contracts.decomposition import Subtask, SubtaskKind, TaskDecomposition
from robot_agent_brain.models.qwen_http import QwenHTTPProvider, QwenProviderError
from robot_agent_brain.models.task_decomposition import (TaskDecompositionRequest, parse_decomposition,
                                                        task_decomposition_wire_schema, execution_segments)
from robot_agent_brain.pipeline import BrainPipeline

EDIT = {"kind": "scene_edit", "instruction": "在桌子左边增加一个苹果"}
ARM = {"kind": "robot_task", "instruction": "把苹果放进篮子"}
QUERY = {"kind": "scene_query", "instruction": "篮子里有什么"}


def answer(*steps):
    return httpx.Response(200, json={"choices": [
        {"message": {"content": json.dumps({"steps": list(steps)}, ensure_ascii=False)},
         "finish_reason": "stop"}]})


def provider(*answers):
    requests = []

    def handler(request):
        requests.append(json.loads(request.content))
        return answers.pop(0) if answers else answer([EDIT])
    answers = list(answers)
    return QwenHTTPProvider("http://example/v1", "qwen-test",
                            transport=httpx.MockTransport(handler)), requests


class TestContract:
    @pytest.mark.parametrize("count", [1, 6, 7, 12])
    def test_user_step_count(self, count):
        value = parse_decomposition([QUERY] * count)
        assert len(value.steps) == count

    def test_several_arm_tasks_are_one_utterance(self):
        """The user's 「放进篮子，再拿出来放桌子左边」 is two runs, and both are asked for.

        Each dispatch commits its executed poses before the next step is understood, so
        the second run rebuilds the world the first one left -- the intermediate state is
        the user's own sequence, not an invention of this stage.
        """
        value = TaskDecomposition.model_validate({"steps": [ARM, {**ARM, "instruction": "把香蕉放到左边"}]})
        assert [step.kind for step in value.steps] == [SubtaskKind.ROBOT_TASK, SubtaskKind.ROBOT_TASK]

    def test_layout_is_a_boundary_before_robot_task(self):
        value = TaskDecomposition.model_validate({"steps": [
            {"kind": "scene_layout", "instruction": "在桌面摆六个苹果"},
            {"kind": "robot_task", "instruction": "把其中两个放进篮子"},
        ]})
        assert [step.kind.value for step in value.steps] == ["scene_layout", "robot_task"]

    def test_the_five_clause_sentence_splits_into_five_legal_steps(self):
        value = TaskDecomposition.model_validate({"steps": [
            {"kind": "robot_task", "instruction": "把苹果放到篮子里"},
            {"kind": "robot_task", "instruction": "把苹果拿出来放到桌子左边"},
            {"kind": "scene_edit", "instruction": "新增一个香蕉"},
            {"kind": "robot_task", "instruction": "把香蕉放到篮子里"},
            {"kind": "scene_edit", "instruction": "把所有香蕉改成绿色"}]})
        assert [step.kind.value for step in value.steps] == [
            "robot_task", "robot_task", "scene_edit", "robot_task", "scene_edit"]

    @pytest.mark.parametrize("step", [{"kind": "session_control", "instruction": "换一个机器人"},
                                      {"kind": "scene_edit", "instruction": "   "}])
    def test_a_step_that_is_not_an_ordinary_task_is_rejected(self, step):
        with pytest.raises(ValidationError):
            Subtask.model_validate(step)

    def test_surrounding_whitespace_is_the_only_rewrite_this_stage_makes(self):
        value = TaskDecomposition.model_validate({"steps": [EDIT, {**ARM, "instruction": "  把苹果放进篮子  "}]})
        assert value.steps[1].instruction == "把苹果放进篮子"


class TestWire:
    def test_the_schema_offers_exactly_the_kinds_the_contract_accepts(self):
        kinds = task_decomposition_wire_schema()["anyOf"][0]["properties"]["steps"]["items"]["properties"]["kind"]
        assert kinds["enum"] == ["scene_edit", "scene_layout", "robot_task", "scene_query"]

    def test_an_array_answer_is_the_same_document_without_the_envelope(self):
        assert [step.instruction for step in parse_decomposition([EDIT, ARM]).steps] == [
            "在桌子左边增加一个苹果", "把苹果放进篮子"]

    def test_a_step_carrying_semantic_fields_is_refused_not_interpreted(self):
        # Those fields belong to the understanding round; accepting them here
        # would make this stage a second, weaker route classifier.
        with pytest.raises(ValidationError):
            parse_decomposition({"steps": [{**EDIT, "entities": []}]})


class TestProvider:
    def test_the_split_comes_back_as_the_ordered_steps_it_was_asked_for(self):
        client, requests = provider(answer(EDIT, ARM))
        value = client.decompose(TaskDecompositionRequest(instruction="先在桌子左边增加一个苹果然后把苹果放进篮子"))
        assert [step.kind.value for step in value.steps] == ["scene_edit", "robot_task"]
        assert requests[0]["response_format"]["json_schema"]["name"] == "task_decomposition"
        assert "steps" in requests[0]["response_format"]["json_schema"]["schema"]["anyOf"][0]["properties"]

    def test_an_illegal_split_gets_one_repair_turn_that_quotes_the_violation(self):
        client, requests = provider(answer({**ARM, "kind": "session_control"}), answer(EDIT, ARM))
        value = client.decompose(TaskDecompositionRequest(instruction="先在桌子左边增加一个苹果然后把苹果放进篮子"))
        assert len(requests) == 2 and value.composite
        assert "correction" in requests[1]["messages"][1]["content"]

    def test_a_second_illegal_answer_is_the_last_one(self):
        client, requests = provider(answer({**ARM, "kind": "session_control"}),
                                    answer({"steps": [dict(ARM, instruction="不合法"), dict(ARM)]}))
        with pytest.raises(QwenProviderError):
            client.decompose(TaskDecompositionRequest(instruction="先在桌子左边增加一个苹果然后把苹果放进篮子"))
        assert len(requests) == 2


class Stub:
    def __init__(self, value=None, error=None):
        self.value, self.error, self.calls = value, error, []

    def decompose(self, request):
        self.calls.append(request)
        if self.error is not None:
            raise self.error
        return self.value


class TestPipeline:
    def test_a_provider_without_the_stage_is_not_a_failure(self):
        assert BrainPipeline(object(), object()).decompose("先加苹果再放进篮子") is None

    def test_one_step_is_the_single_turn_path_under_another_name(self):
        stub = Stub(TaskDecomposition.model_validate({"steps": [ARM]}))
        assert BrainPipeline(stub, object()).decompose(
            "先看一下现场，然后把苹果放进篮子") is None
        assert len(stub.calls) == 1      # asked, and the model itself declined to split

    @pytest.mark.parametrize("error", [QwenProviderError("down"), ValueError("scene_object_rejected:x"),
                                       OSError("transport")])
    def test_d_failure_stops_before_u(self, error):
        with pytest.raises(type(error)):
            BrainPipeline(Stub(error=error), object()).decompose("先增加苹果，然后把苹果放进篮子")

    def test_a_split_the_caller_can_walk_reaches_the_orchestrator(self):
        stub = Stub(TaskDecomposition.model_validate({"steps": [EDIT, ARM]}))
        value = BrainPipeline(stub, object()).decompose("先增加苹果，然后把苹果放进篮子", scene=None)
        assert [step.kind.value for step in value.steps] == ["scene_edit", "robot_task"]
        assert stub.calls[0].instruction == "先增加苹果，然后把苹果放进篮子"

    def test_single_action_still_uses_d(self):
        stub = Stub(TaskDecomposition.model_validate({"steps": [EDIT]}))
        assert BrainPipeline(stub, object()).decompose("把苹果放进篮子") is None
        assert len(stub.calls) == 1


def test_continuation_carries_spans_and_repeated_robot_clauses_are_one_segment():
    client, requests = provider(answer(EDIT, ARM), answer(ARM, QUERY))
    original = '，'.join(s['instruction'] for s in (EDIT, ARM, ARM, QUERY))
    plan = client.decompose(TaskDecompositionRequest(instruction=original))
    continuation = json.loads(requests[1]['messages'][1]['content'])
    assert continuation['instruction'] == original
    assert [s['step'] for s in continuation['confirmed_steps']] == [1, 2]
    assert original[continuation['covered_to']:] == continuation['remaining']
    grouped, sources = execution_segments(plan.steps)
    assert len(grouped) == 3 and sources[1] == [ARM['instruction']] * 2


def test_truncation_restarts_at_confirmed_cursor_with_bounded_page():
    partial = httpx.Response(200, json={'choices':[{'message':{'content':'{"steps":['}, 'finish_reason':'length'}]})
    client, requests = provider(partial, answer(EDIT), answer(ARM))
    client.planner_max_completion_tokens = 120
    value = client.decompose(TaskDecompositionRequest(instruction=EDIT['instruction'] + ARM['instruction']))
    assert value.composite and len(requests) == 3
    assert client.last_decomposition_pages[0]['call']['finish_reason'] == 'length'
    assert client.last_decomposition_pages[1]['page_limit'] == 1


@pytest.mark.parametrize('bad', [EDIT, {**ARM, 'instruction':'把另一个苹果放进篮子'}])
def test_no_progress_or_invented_reference_stops_planning(bad):
    client, requests = provider(answer(EDIT), answer(bad), answer(bad))
    with pytest.raises(QwenProviderError, match='decomposition_source_mismatch'):
        client.decompose(TaskDecompositionRequest(instruction=EDIT['instruction']+'然后'+ARM['instruction']))
    assert len(requests) == 3


def test_d_explicit_clarification_is_not_a_transport_failure():
    from robot_agent_brain.models.task_decomposition import DecompositionClarification
    client, requests = provider(httpx.Response(200,json={'choices':[{'message':{
        'content':'{"question":"应该保留还是删除苹果？"}'},'finish_reason':'stop'}]}))
    with pytest.raises(DecompositionClarification, match='保留'):
        client.decompose(TaskDecompositionRequest(instruction='必须保留且必须删除这个苹果'))
    assert len(requests) == 1


@pytest.mark.parametrize("original, quoted", [
    ("先删除苹果，不要删除香蕉", "删除香蕉"),
    ("先删除苹果，再用10个香蕉摆字", "香蕉摆字"),
    ("Delete the apples, then do not move the tray", "move the tray"),
])
def test_source_validation_rejects_skipped_negation_or_quantity(original, quoted):
    from robot_agent_brain.models.task_decomposition import source_spans
    cursor = original.index("，" if "，" in original else ",")
    with pytest.raises(ValueError, match="decomposition_source_mismatch"):
        source_spans(original, [Subtask(kind="scene_edit", instruction=quoted)], cursor)


def test_decomposition_defers_single_focus_question_to_grounding():
    client, requests = provider(httpx.Response(200, json={"choices": [{"message": {
        "content": '{"question":"你指的是哪个物体？"}'}, "finish_reason": "stop"}]}))
    request = TaskDecompositionRequest(instruction="删除另一个零件", scene_context={
        "reference_context": "[dialogue_exclude=part]"})
    assert client.decompose(request) is None
    assert len(requests) == 1
