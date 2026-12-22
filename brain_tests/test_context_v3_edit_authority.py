"""Only the source of a V3 edit may grant a destructive operation."""

import pytest
from test_component_runtime import entity_
from test_context_v3_safety_audit import compile_checked, session

from robot_agent_brain.context_v3.contracts import Pending
from robot_agent_brain.context_v3.scheduler import Segment
from robot_agent_brain.contracts.turn import BrainTurn, SceneEditIntent, SceneEditPlan
from robot_agent_brain.web.protocol import digest


DENIED = "context_edit_effect_not_authorized"


def edit(text, *effects):
    entities, ops = [], []
    for target, effect in zip(("apple", "banana"), effects, strict=False):
        entities.append(entity_(target))
        args = {}
        if effect == "replace":
            replacement = f"new-{target}"
            entities.append(entity_(replacement))
            args["replacement_entity"] = replacement
        elif effect == "update_properties":
            args["properties"] = {"color": "blue"}
        ops.append(SceneEditIntent(operation=effect, target=target, **args))
    return BrainTurn(
        status="accepted", instruction=text, turn_kind="scene_edit",
        scene_edit=SceneEditPlan(entities=entities, operations=ops),
    )


def part(text):
    return Pending(key="p1", route="scene_edit", instruction=text)


def pending(text, effect):
    s = session()
    s.conversation_memory.pending_context = [part(text).model_copy(update={
        "canonical": edit(text, effect).model_dump(mode="json"),
        "scene_digest": digest(s.scene),
        "catalog_revision": s.pipeline.asset_catalog.revision,
        "unresolved": "target",
    })]
    return s


@pytest.mark.parametrize("words", [
    "删除苹果和香蕉", "把这两个都删了", "把苹果、香蕉全删掉", "清除这些水果", "移除左边的苹果",
    "去掉香蕉", "别用机器人删除苹果", "不要旋转香蕉，删除苹果", "删除所有没关好的门",
    "Delete the apples and bananas", "Remove the two red apples.", "Clear the table.",
])
def test_one_verb_can_authorize_a_list_of_targets(words):
    segment = Segment([part(words)])
    segment.check_turn(edit(words, "remove", "remove"))
    assert len(segment.turn.scene_edit.operations) == 2


@pytest.mark.parametrize("words", [
    "把苹果和香蕉都替换成托盘", "把苹果换成蓝色的香蕉", "把它换成空托盘", "把杯子换成橙子",
    "Replace the apples and bananas with mugs.", "Swap out the old apple for a green banana.",
])
def test_explicit_substitution_can_have_colored_replacements_and_lists(words):
    segment = Segment([part(words)])
    segment.check_turn(edit(words, "replace", "replace"))
    assert [op.operation for op in segment.turn.scene_edit.operations] == ["replace", "replace"]


@pytest.mark.parametrize("words", [
    "把苹果向右移5厘米", "等一下", "不要删除苹果", "别把左边的苹果删了", "不用删苹果", "禁止移除香蕉",
    "不删除苹果", "停止删除苹果", "撤销删除苹果", "移动苹果而不是删除", "查看苹果删除了吗？",
    "不要删除苹果，删掉香蕉", "移除苹果的颜色", "Delete nothing", "Do not delete the apple.",
    "Don't remove the red one.", "Never erase this.", "Move it, not delete it.", "Remove the color from the apple.",
])
def test_only_an_affirmative_deletion_may_remove_an_object(words):
    segment = Segment([part(words)])
    # The U instruction alone is not application authority.
    with pytest.raises(ValueError, match=DENIED):
        segment.check_turn(edit("删除苹果", "remove"))
    assert segment.turn is None


@pytest.mark.parametrize("words", [
    "给香蕉换成绿色", "把苹果换成#FFC0CB", "替换成蓝色", "把苹果改成蓝色", "把苹果放大",
    "别替换苹果", "不要把苹果换成香蕉", "Never replace the apple.", "Change the apple to green.",
    "Replace the color of the apple with blue.", "Replace the apple with blue.",
])
def test_an_appearance_change_never_grants_a_replacement_asset(words):
    segment = Segment([part(words)])
    with pytest.raises(ValueError, match=DENIED):
        segment.check_turn(edit(words, "replace"))
    segment.check_turn(edit(words, "update_properties"))


def test_each_destructive_effect_needs_its_own_authority():
    segment = Segment([part("删除苹果，不要把香蕉换成杯子")])
    segment.check_turn(edit(segment.step.instruction, "remove"))
    with pytest.raises(ValueError, match=DENIED):
        segment.check_turn(edit(segment.step.instruction, "remove", "replace"))
    segment = Segment([part("删除苹果，把香蕉换成杯子")])
    segment.check_turn(edit(segment.step.instruction, "remove", "replace"))


@pytest.mark.parametrize("intent", ["continue", "revise"])
def test_first_unfinished_step_can_keep_its_action_on_a_selection_answer(intent):
    s = pending("删除苹果", "remove")
    reply = "左边那个"
    run = compile_checked(s, reply, dict(intent=intent, steps=[
        dict(source_text=reply, instruction="删除左边的苹果")]), "scene_edit")
    assert run.start(s, 1) is None
    run.current.check_turn(edit(run.current.step.instruction, "remove"))


@pytest.mark.parametrize("intent,words,completion", [
    ("continue", "把苹果向右移", "删除苹果"),
    ("revise", "别删苹果", "删除苹果"),
    ("revise", "左边那个", "把左边的苹果替换成香蕉"),
    ("append", "左边那个", "删除左边的苹果"),
])
def test_completion_cannot_turn_a_veto_or_another_operation_into_removal(intent, words, completion):
    s = pending("删除苹果", "remove")
    before = s.conversation_memory.model_dump_json()
    raw = dict(intent=intent, steps=[dict(source_text=words, instruction=completion)])
    with pytest.raises(ValueError, match=DENIED):
        compile_checked(s, words, raw, "scene_edit")
    assert s.conversation_memory.model_dump_json() == before


def test_second_step_cannot_inherit_the_first_steps_delete_predicate():
    s = pending("删除苹果", "remove")
    raw = dict(intent="continue", steps=[
        dict(source_text="左边那个", instruction="删除左边的苹果"),
        dict(source_text="右边那个", instruction="删除右边的苹果")])
    with pytest.raises(ValueError, match=DENIED):
        compile_checked(s, "左边那个，然后右边那个", raw, "scene_edit", "scene_edit")


def test_reused_canonical_turn_is_checked_and_cannot_grant_a_different_effect():
    s = pending("删除苹果", "remove")
    raw = dict(intent="continue", change={"field": "target.selection", "value": "leftmost", "quote": "左边那个"})
    run = compile_checked(s, "左边那个", raw)
    reused = run.start(s, 1)
    run.current.check_turn(reused)
    assert reused.scene_edit.operations[0].operation == "remove"
    bad = pending("把苹果向右移", "remove")
    with pytest.raises(ValueError, match=DENIED):
        run = compile_checked(bad, "左边那个", raw)
        reused = run.start(bad, 1)
        run.current.check_turn(reused)


def test_structured_selection_cannot_hide_a_new_edit_predicate():
    s = pending("删除苹果", "remove")
    words = "把左边的苹果旋转"
    raw = dict(intent="continue", change={"field": "target.selection", "value": "leftmost", "quote": words})
    with pytest.raises(ValueError, match=DENIED):
        compile_checked(s, words, raw)


def test_u_edit_markup_may_pass_the_domain_grammar_without_effect_authority():
    from test_fusion_evidence import known
    from test_fusion_router import provider

    from robot_agent_brain.models.fusion_domains import decode_output
    from robot_agent_brain.models.fusion_roles import VERSION, parse_turn
    from robot_agent_brain.models.task_understanding import TaskUnderstandingRequest

    words = "把苹果向右移5厘米"
    request = TaskUnderstandingRequest(
        instruction=words, route_hint="scene_edit", step_references={}, asset_catalog=known(),
        scene_context={"objects": [{"object_id": 3, "semantic_name": "apple", "category": "fruit"}]},
    )
    q, calls = provider()
    schema = q.build_understanding_request(request).schema
    target = {"n": "apple", "c": "fruit", "by": "any", "ct": 1}
    raw = {"v": VERSION, "s": "accepted", "k": "scene_edit", "se": {"o": [{"op": "remove", "t": target}]}}
    turn = parse_turn(decode_output("scene_edit", schema, raw, True), words, explicit_roles=True)
    assert not calls and turn.scene_edit.operations[0].operation == "remove"
    with pytest.raises(ValueError, match=DENIED):
        Segment([part(words)]).check_turn(turn)
