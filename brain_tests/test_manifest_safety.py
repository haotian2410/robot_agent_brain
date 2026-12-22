"""V3.1 task and operation permissions, with no provider, planner or dispatcher."""

from __future__ import annotations

import pytest
from test_context_v3_edit_authority import edit
from test_context_v3_safety_audit import grasp

from robot_agent_brain.context_v3.manifest_safety import (
    check_cancel,
    check_operation,
    check_removal,
    check_retained,
    check_reuse,
    check_step,
    count_attested,
    explicit_count_limits,
)
from robot_agent_brain.contracts.task_intent import TaskType


def robot(text, action=TaskType.GRASP):
    turn = grasp()
    turn.instruction = turn.task_intent.instruction = text
    turn.task_intent.operations[0].task_type = action
    return turn


@pytest.mark.parametrize(
    "quote, instruction",
    [
        ("等一下", "拿起左边的苹果"),
        ("No", "Pick up the left apple."),
        ("右边的", "拿起左边的苹果"),
        ("Stop", "Pick up the green pear."),
        ("等会", "拿起水杯"),
        ("改成红色", "抓住红色的书"),
        ("间距十厘米", "把香蕉放在杯子右边十厘米"),
        ("别拿苹果", "拿起苹果"),
        ("不拿苹果了", "拿起苹果"),
        ("What did you pick up?", "Pick it up again."),
        ("苹果在哪里？", "拿起左边的苹果"),
        ("别用机器人，把它改成蓝色", "拿起它"),
        ("Don't pick up the can.", "Pick up the can."),
    ],
)
def test_new_clause_cannot_borrow_authority_even_with_a_prior_robot_task(quote, instruction):
    prior = robot("拿起苹果")
    args = {"quote": quote, "instruction": instruction, "route": "robot_task", "prior_route": "robot_task"}
    with pytest.raises(ValueError, match="context_"):
        check_step(**args, previous=prior.instruction)
    with pytest.raises(ValueError, match="context_"):
        check_operation(**args, turn=robot(instruction), previous=prior)


@pytest.mark.parametrize(
    "quote, instruction",
    [
        ("好的", "好的，删除苹果"),
        ("等一下", "等一下删除苹果"),
        ("右边的", "删除左边的苹果"),
        ("把苹果向右移", "删除苹果"),
        ("别删除苹果", "删除苹果"),
        ("改成十厘米", "清空桌面"),
        ("改成红色", "把杯子替换成香蕉"),
        ("How many mugs are there?", "Remove the mugs."),
        ("Paint the apple blue", "Replace the apple with a blue mug"),
    ],
)
def test_no_retirement_authority_from_an_unrelated_patch_or_completed_wording(quote, instruction):
    with pytest.raises(ValueError, match="context_"):
        check_step(
            quote=quote,
            instruction=instruction,
            route="scene_edit",
            prior_route="scene_edit",
            previous="删除苹果",
        )


@pytest.mark.parametrize(
    "quote, effect",
    [
        ("把香蕉改成蓝色", "remove"),
        ("Change the mug to green.", "replace"),
        ("不要删掉方块", "remove"),
        ("别移除蓝色物体", "remove"),
        ("删除苹果", "replace"),
        ("Replace the spoon with a mug", "remove"),
        ("Rotate the red fruit.", "remove"),
    ],
)
def test_wrong_u_operation_is_blocked_even_if_cd_preserved_the_utterance(quote, effect):
    turn = edit(quote, effect)
    with pytest.raises(ValueError, match="context_edit_effect_not_authorized"):
        check_operation(quote=quote, instruction=quote, turn=turn)


@pytest.mark.parametrize("quote", ["苹果在哪里？", "How many cups are here?", "报告杯子的颜色"])
@pytest.mark.parametrize("route", ["scene_edit", "scene_layout", "robot_task"])
def test_read_only_evidence_cannot_authorize_any_write(quote, route):
    with pytest.raises(ValueError, match="context_"):
        check_step(quote=quote, instruction="重新排列桌上的物体", route=route)
    check_step(quote=quote, instruction=quote, route="scene_query")


@pytest.mark.parametrize(
    "text, route",
    [
        ("拿起左边的苹果", "robot_task"),
        ("请用左手拿杯子", "robot_task"),
        ("把水倒进杯子里", "robot_task"),
        ("Pick up the red block.", "robot_task"),
        ("Do not close the door, pick up the book instead.", "robot_task"),
        ("把它们改蓝", "scene_edit"),
        ("改成十厘米", "scene_edit"),
        ("把杯子排成一行", "scene_layout"),
        ("列出红色物体", "scene_query"),
    ],
)
def test_unambiguous_requests_do_not_need_a_prior_task(text, route):
    check_step(quote=text, instruction=text, route=route)


@pytest.mark.parametrize(
    "text, effect",
    [
        ("删除苹果和香蕉", "remove"),
        ("别用机器人删除这些苹果", "remove"),
        ("Replace the two red cups with bowls.", "replace"),
        ("把苹果和香蕉替换成托盘", "replace"),
        ("Remove both items.", "remove"),
    ],
)
def test_one_explicit_predicate_can_govern_several_authorized_operands(text, effect):
    turn = edit(text, effect, effect)
    before = turn.model_dump_json()
    check_operation(quote=text, instruction=text, turn=turn, route="scene_edit")
    assert turn.model_dump_json() == before


@pytest.mark.parametrize(
    "quote, changes",
    [
        ("右边那个", {"target": {"selection": "rightmost"}}),
        ("The one on the left.", {"source": {"selection": "leftmost"}}),
        ("换成托盘", {"destination": {"name": "托盘"}}),
        ("第二个也改到篮子里", {"destination": {"ref": "r2", "relation": "inside"}}),
        ("改到右边", {"destination": {"relation": "right_of"}}),
        ("Actually, on the right instead.", {"destination": {"relation": "right_of"}}),
        ("改成十厘米", {"destination": {"distance": "100 mm"}}),
        ("100 mm", {"destination": {"distance": "10 cm"}}),
        ("红色的", {"target": {"color": "red"}}),
        ("两个都要", {"source": {"count": 2}}),
    ],
)
def test_same_step_may_reuse_its_real_permission_without_repeating_the_verb(quote, changes):
    prior = robot("拿起苹果")
    # The manifest compiler, not this check, owns the field-level delta and role binding.
    check_step(
        quote=quote,
        instruction=prior.instruction,
        previous=prior.instruction,
        changes=changes,
        route="robot_task",
        prior_route="robot_task",
    )
    check_operation(
        quote=quote,
        instruction=prior.instruction,
        previous=prior,
        changes=changes,
        turn=prior.model_copy(deep=True),
        route="robot_task",
    )
    check_operation(
        quote=quote,
        instruction=prior.instruction,
        prior_route="robot_task",
        changes=changes,
        turn=prior,
        previous_instruction=prior.instruction,
    )


@pytest.mark.parametrize(
    "quote, fields",
    [
        ("等一下", {"selection": "leftmost"}),
        ("右边那个", {"selection": "leftmost"}),
        ("不是左边的", {"selection": "leftmost"}),
        ("No", {"selection": "leftmost"}),
        ("等一下", {"ref": "r1"}),
        ("好", {"name": "apple"}),
        ("What's on the left?", {"selection": "leftmost"}),
        ("十厘米", {"color": "red"}),
    ],
)
def test_declaring_a_patch_does_not_suffice_to_activate_an_old_grasp_or_removal(quote, fields):
    for prior in (robot("拿起苹果"), edit("删除苹果", "remove")):
        with pytest.raises(ValueError, match="context_"):
            check_operation(
                quote=quote,
                instruction=prior.instruction,
                turn=prior,
                changes={"target": fields},
                previous=prior,
            )


def test_a_legitimate_selector_can_complete_a_pending_deletion_but_cannot_replace_it():
    prior = edit("删除苹果", "remove")
    args = {
        "quote": "左边的",
        "instruction": prior.instruction,
        "previous": prior,
        "changes": {"target": {"selection": "leftmost"}},
    }
    check_operation(**args, turn=edit(prior.instruction, "remove"))
    with pytest.raises(ValueError, match="context_operation_changed"):
        check_operation(**args, turn=edit(prior.instruction, "replace"))


def test_prior_action_identity_and_route_are_mandatory_for_a_local_change():
    old = robot("拿起苹果")
    args = {
        "quote": "左边的",
        "instruction": old.instruction,
        "changes": {"target": {"selection": "leftmost"}},
    }
    with pytest.raises(ValueError, match="context_motion_not_authorized"):
        check_operation(**args, turn=old, prior_route="robot_task")
    with pytest.raises(ValueError, match="context_change_conflict"):
        check_operation(**args, turn=old, prior_route="scene_edit", previous=old)
    with pytest.raises(ValueError, match="context_operation_changed"):
        check_operation(**args, turn=robot(old.instruction, TaskType.CLOSE), previous=old)
    with pytest.raises(ValueError, match="context_action_conflict"):
        check_operation(quote="查苹果位置", instruction="查苹果位置", turn=old, route="scene_query")


def test_neither_completion_nor_typed_output_can_invent_original_scene_authority():
    original = edit("在原始场景删除苹果", "remove")
    original.scene_edit.scene_basis = "original"
    for quote in ("删除苹果", "不要用原始场景，删除苹果"):
        with pytest.raises(ValueError, match="context_original_not_authorized"):
            check_step(
                quote=quote,
                instruction=original.instruction,
                route="scene_edit",
                prior_route="scene_edit",
                previous=original.instruction,
            )
        with pytest.raises(ValueError, match="context_original_not_authorized"):
            check_operation(quote=quote, instruction=quote, turn=original)
    check_operation(quote=original.instruction, instruction=original.instruction, turn=original)
    check_operation(
        quote="右边的",
        instruction=original.instruction,
        turn=original,
        changes={"target": {"selection": "rightmost"}},
        previous=original,
    )
    with pytest.raises(ValueError, match="context_original_not_authorized"):
        check_operation(
            quote=original.instruction,
            instruction=original.instruction,
            turn=edit(original.instruction, "remove"),
        )


@pytest.mark.parametrize(
    "quote",
    [
        "第二个不用了",
        "取消第二项",
        "撤回刚才的任务",
        "不要关门",
        "不关门了",
        "Skip the second task.",
        "Drop the second one.",
        "Cancel the last step.",
        "Do not close it.",
    ],
)
def test_explicit_withdrawal_has_its_own_grant(quote):
    check_removal(quote=quote, previous="关门")


@pytest.mark.parametrize(
    "quote",
    [
        "好的",
        "等一下",
        "先做另外一件",
        "加一个杯子",
        "删除苹果",
        "取消第二个吗？",
        "不要取消第二项",
        "不要删除第二步",
        "Do not remove the second step.",
        "不要打开",
    ],
)
def test_positive_tasks_and_vetoes_on_withdrawal_do_not_remove_pending_steps(quote):
    with pytest.raises(ValueError, match="context_removal_not_authorized"):
        check_removal(quote=quote, previous="关门")


def test_removal_and_new_action_can_share_source_but_not_permissions():
    text = "不用关门了，拿起苹果"
    check_removal(quote=text, previous="关门", replacement=True)
    check_step(quote=text, instruction="拿起苹果", route="robot_task")
    with pytest.raises(ValueError, match="context_removal_not_authorized"):
        check_removal(quote="拿起苹果", previous="关门", replacement=True)


@pytest.mark.parametrize(
    "quote, fields",
    [
        ("撤销这次修改", {"undo": "last"}),
        ("Undo the last change.", {"undo": "last"}),
        ("只去掉夹子", {"exclude": "夹子"}),
        ("不要拿夹子了，另外的继续", {"exclude": "夹子"}),
        ("先拿中间的", {"first": "middle"}),
        ("按中心到中心计算", {"basis": "center_to_center"}),
    ],
)
def test_scoped_rollback_exclusion_and_ordering_do_not_require_a_new_action(quote, fields):
    prior = "拿起桌上的几个物体"
    check_step(
        quote=quote,
        instruction=prior,
        route="robot_task",
        prior_route="robot_task",
        previous=prior,
        changes={"source": fields},
    )


@pytest.mark.parametrize(
    "quote, fields",
    [
        ("等一下", {"undo": "last"}),
        ("请抓起左边的", {"first": "rightmost"}),
        ("右边的", {"first": "leftmost"}),
        ("好的", {"exclude": "夹子"}),
        ("把苹果改成蓝色", {"name": "苹果"}),
        ("不要再拿左边的", {"selection": "leftmost"}),
        ("我只想知道间距", {"distance": "10 cm"}),
    ],
)
def test_changed_field_does_not_authorize_a_different_effect(quote, fields):
    with pytest.raises(ValueError, match="context_"):
        check_step(
            quote=quote,
            instruction="拿起苹果",
            route="robot_task",
            prior_route="robot_task",
            previous="拿起苹果",
            changes={"source": fields},
        )


def test_role_bound_noun_attestation_cannot_be_borrowed_by_another_handle():
    prior = robot("拿起苹果")
    args = {
        "quote": "苹果",
        "instruction": prior.instruction,
        "turn": prior,
        "previous": prior,
        "changes": {"target": {"ref": "r1"}},
    }
    for mismatched in (frozenset(), frozenset({"destination"})):
        with pytest.raises(ValueError, match="context_change_evidence_missing"):
            check_operation(**args, named_refs=mismatched)
    check_operation(**args, named_refs=frozenset({"target"}))


@pytest.mark.parametrize("quote", ["右边的", "右边那个", "the one on the left", "桌上最靠右的"])
def test_a_direction_cannot_stand_in_for_evidence_of_a_specific_handle(quote):
    actor = robot("拿起苹果")
    with pytest.raises(ValueError, match="context_change_evidence_missing"):
        check_operation(
            quote=quote,
            instruction=actor.instruction,
            turn=actor,
            previous=actor,
            changes={"target": {"ref": "r1"}},
        )


@pytest.mark.parametrize("quote", ["刚才那个", "原来那个", "同一个", "the previous one", "手上那个"])
def test_attested_references_can_retain_a_pending_capability(quote):
    actor = robot("拿起苹果")
    check_operation(
        quote=quote,
        instruction=actor.instruction,
        turn=actor,
        previous=actor,
        changes={"target": {"ref": "r1"}},
    )


def test_untyped_earlier_action_cannot_be_replaced_inside_a_slot_edit():
    # A change of action needs its own new step and withdrawal record.
    with pytest.raises(ValueError, match="context_operation_changed"):
        check_operation(
            quote="删除苹果",
            instruction="删除苹果",
            turn=edit("删除苹果", "remove"),
            prior_route="scene_edit",
            previous_instruction="把苹果改成红色",
            changes={"target": {"name": "苹果"}},
        )


def test_same_step_cannot_bypass_an_explicit_veto_on_the_original_basis():
    with pytest.raises(ValueError, match="context_original_not_authorized"):
        check_step(
            quote="不要用原始场景，选左边的",
            instruction="在原始场景删除苹果",
            route="scene_edit",
            prior_route="scene_edit",
            previous="在原始场景删除苹果",
            changes={"target": {"selection": "leftmost"}},
        )


def test_a_typed_veto_survives_an_affirmative_clause_in_the_same_quote():
    quote = "不用关门，拿起苹果"
    check_operation(quote=quote, instruction="拿起苹果", turn=robot("拿起苹果"))
    with pytest.raises(ValueError, match="context_negation_dropped"):
        check_operation(quote=quote, instruction="关门", turn=robot("关门", TaskType.CLOSE))


@pytest.mark.parametrize(
    "quote", ["Don't remove the second.", "不要修改第二步", "不要取消第二项，换成后面的", "drop the cup"]
)
def test_negating_or_describing_a_different_operation_does_not_grant_withdrawal(quote):
    with pytest.raises(ValueError, match="context_removal_not_authorized"):
        check_removal(quote=quote, previous="关门", replacement=True)


@pytest.mark.parametrize(
    "quote, permutation",
    [
        ("交换执行顺序", True),
        ("先做第二个，再做第一个", True),
        ("先处理第二件", True),
        ("第二步优先", True),
        ("Do the second one first.", True),
        ("Swap them.", True),
        ("Reverse the order.", True),
        ("照旧", False),
        ("按原计划继续", False),
        ("Continue the plan.", False),
        ("Go ahead.", False),
    ],
)
def test_pure_reuse_needs_actual_order_or_resumption_authority(quote, permutation):
    check_reuse(quote=quote, previous="打开抽屉；拿出夹子", permutation=permutation)


@pytest.mark.parametrize(
    "quote",
    [
        "等一下",
        "No",
        "先不做第二个",
        "先做第二个还是第一个？",
        "刚才顺序是什么？",
        "继续删除杯子",
        "先把钥匙拿起来",
        "先做第二个，等一下",
        "Don't continue",
        "Wait, then do the second one first.",
        "Continue and turn the box blue.",
        "Who goes first?",
        "What is the order?",
        "Continue?",
        "取消任务",
    ],
)
def test_reuse_cannot_activate_on_questions_pauses_negation_or_other_actions(quote):
    for permutation in (True, False):
        with pytest.raises(ValueError, match="context_reuse_not_authorized"):
            check_reuse(quote=quote, previous="打开抽屉；拿出夹子", permutation=permutation)


@pytest.mark.parametrize(
    "quote, text, action",
    [
        ("关门", "打开冰箱", TaskType.OPEN),
        ("Open the drawer", "Close the drawer", TaskType.CLOSE),
    ],
)
def test_an_unambiguous_state_change_cannot_be_inverted_by_cd_or_u(quote, text, action):
    with pytest.raises(ValueError, match="context_action_conflict"):
        check_step(quote=quote, instruction=text, route="robot_task")
    with pytest.raises(ValueError, match="context_action_conflict"):
        check_operation(quote=quote, instruction=quote, turn=robot(quote, action))


@pytest.mark.parametrize(
    "quote, text, route",
    [
        ("好的", "把苹果改蓝", "scene_edit"),
        ("谢谢", "把物体排成三列", "scene_layout"),
        ("这几个怎么排的", "排成三列", "scene_layout"),
        ("不要拿苹果了，拿起杯子", "拿苹果", "robot_task"),
        ("Do not pick up the cup, pick up the dish.", "pick up the cup", "robot_task"),
    ],
)
def test_missing_or_negated_source_cannot_become_an_independent_command(quote, text, route):
    with pytest.raises(ValueError, match="context_"):
        check_step(quote=quote, instruction=text, route=route)


def test_an_untyped_historical_completion_cannot_overrule_the_original_quote():
    with pytest.raises(ValueError, match="context_motion_not_authorized"):
        check_operation(
            quote="左边那个",
            instruction="拿起左边的苹果",
            turn=robot("拿起左边的苹果"),
            previous_instruction="拿起苹果",
            previous_quote="等一下",
            prior_route="robot_task",
            changes={"target": {"selection": "leftmost"}},
        )


def test_declared_all_is_not_a_substring_match():
    with pytest.raises(ValueError, match="context_change_evidence_missing"):
        check_step(
            quote="all right",
            instruction="拿起苹果",
            previous="拿起苹果",
            route="robot_task",
            prior_route="robot_task",
            changes={"target": {"count": "all"}},
        )
    check_step(
        quote="both",
        instruction="拿起苹果",
        previous="拿起苹果",
        route="robot_task",
        prior_route="robot_task",
        changes={"target": {"count": 2}},
    )
    check_step(
        quote="two",
        instruction="拿起苹果",
        previous="拿起苹果",
        route="robot_task",
        prior_route="robot_task",
        changes={"target": {"count": 2}},
    )


@pytest.mark.parametrize(
    "text, limits",
    [
        ("俩", {2}),
        ("那俩都要", {2}),
        ("both", {2}),
        ("Both of them.", {2}),
        ("两个都要", {2}),
        ("取一个", {1}),
        ("全部三个", {3}),
        ("All three.", {3}),
        ("两个苹果和三个梨", {2, 3}),
        ("两只杯子和一个托盘", {1, 2}),
        ("Both cups, three apples and one basket.", {1, 2, 3}),
        ("不要拿两个，拿三个", {3}),
        ("Take two, not three.", {2}),
        ("第一个往前移 10 cm", set()),
        ("#12 和 ID 7 都要", set()),
        ("把它们向右移二十厘米", set()),
        ("放在2号容器里", set()),
        ("100 mm", set()),
    ],
)
def test_cardinalities_are_evidence_not_assignments(text, limits):
    assert explicit_count_limits(text) == frozenset(limits)
    for candidate in (1, 2, 3, 4, 7, 10, 12, 20, 100):
        assert count_attested(text, candidate) == (candidate in limits)
    if limits:
        assert not count_attested(text, "all")


@pytest.mark.parametrize("quote", ["两个都要", "这俩", "Both of them.", "All three apples."])
@pytest.mark.parametrize("field", ["selection", "count"])
def test_a_bounded_patch_cannot_grant_the_entire_scene_pool(quote, field):
    with pytest.raises(ValueError, match="context_change_evidence_missing"):
        check_step(
            quote=quote,
            instruction="拿起苹果",
            previous="拿起苹果",
            route="robot_task",
            prior_route="robot_task",
            changes={"target": {field: "all"}},
        )


@pytest.mark.parametrize("quote", ["全部", "都要", "All of them.", "Every apple."])
def test_unbounded_quantifier_requires_its_own_evidence(quote):
    assert count_attested(quote, "all")
    assert not count_attested(quote, 2)


@pytest.mark.parametrize(
    "text,pending",
    [
        ("取消当前任务", 3),
        ("算了", 2),
        ("第二个不用了", 1),
        ("取消全部未完成任务", 3),
        ("全部取消", 4),
        ("都不要了", 2),
        ("两个都不用了", 2),
        ("Cancel all of them.", 3),
        ("Cancel both.", 2),
        ("Cancel the whole plan.", 5),
        ("Never mind.", 1),
    ],
)
def test_cancel_accepts_global_or_only_pending_item(text, pending):
    check_cancel(quote=text, pending=pending)


@pytest.mark.parametrize(
    "text,pending",
    [
        ("第二个不用了", 2),
        ("只去掉最后一个", 3),
        ("别做第二项了", 2),
        ("取消前两个", 3),
        ("两个都不做了", 3),
        ("全部", 2),
        ("Cancel the first step.", 2),
        ("Cancel both.", 3),
        ("Cancel everything except the cup.", 2),
        ("不要取消所有任务", 2),
        ("别取消第一个", 1),
        ("取消旧目标，把夹子拿起来", 1),
        ("取消全部，新增两个杯子", 2),
        ("Cancel the old goal and open the drawer.", 1),
        ("取消刚才的任务，还有几个橙子？", 1),
        ("取消第二个，其他继续", 3),
    ],
)
def test_cancel_cannot_hide_a_partial_withdrawal_or_an_independent_request(text, pending):
    with pytest.raises(ValueError, match="context_cancel_scope_invalid"):
        check_cancel(quote=text, pending=pending)


@pytest.mark.parametrize(
    "text,retained,current",
    [
        ("桌上有几个苹果？", ("robot_task",), ("scene_query",)),
        ("Where are the cups?", ("scene_edit", "scene_query"), ("scene_query",)),
        ("查一下还有几本书", ("scene_layout",), ("scene_query",)),
        ("把托盘改成蓝色", ("robot_task",), ("scene_edit",)),
        ("把托盘改红", ("robot_task", "scene_edit"), ("scene_edit",)),
        ("删除盘子", ("robot_task",), ("scene_edit",)),
        ("拿起杯子", ("scene_edit",), ("robot_task",)),
        ("不要用机器人，先把盘子改成蓝色", ("robot_task",), ("scene_edit",)),
        ("不要编辑场景，先拿起杯子", ("scene_edit",), ("robot_task",)),
        ("稍等一下", ("robot_task",), ("robot_task",)),
    ],
)
def test_read_only_or_unrelated_update_cannot_activate_pending_writes(text, retained, current):
    with pytest.raises(ValueError, match="context_"):
        check_retained(quote=text, retained=retained, current=current)


@pytest.mark.parametrize(
    "text,retained,current",
    [
        ("先把杯子放到篮子里", ("robot_task",), ("robot_task",)),
        ("还要拿起杯子", ("robot_task",), ("robot_task",)),
        ("先把托盘改蓝，原计划继续", ("robot_task",), ("scene_edit",)),
        ("先新增一个篮子", ("robot_task",), ("scene_edit",)),
        ("Insert a new cup before that.", ("robot_task",), ("scene_edit",)),
        ("把第二个也换成托盘", ("robot_task", "scene_query"), ("robot_task",)),
        ("不用拿红杯子了，先拿蓝杯子", ("robot_task",), ("robot_task",)),
        ("不要关抽屉，换成拿书", ("robot_task",), ("robot_task",)),
        ("再查一下大小", ("scene_query",), ("scene_query",)),
    ],
)
def test_explicit_insertion_or_a_local_veto_does_not_cancel_unrelated_steps(text, retained, current):
    check_retained(quote=text, retained=retained, current=current)


@pytest.mark.parametrize(
    "text",
    [
        "两件事还是放在刚才说的位置，调换顺序",
        "两件事还是放在原本说的位置，调换顺序",
        "先后顺序调换一下，还是放在原来的地方。",
        "Place them in the same places, but reverse the order.",
    ],
)
def test_pure_permutation_can_restate_an_unchanged_placement(text):
    check_reuse(quote=text, previous="把球放在盘子上 把钥匙放进盒子", permutation=True)


@pytest.mark.parametrize(
    "text",
    [
        "先做第二个还是先做第一个",
        "第一个还是第二个优先",
        "先放钥匙还是拿球，换序",
        "顺序还是按照刚才的吗？",
        "还是放到刚才的盒子里，间距改成15厘米，交换顺序",
        "先做第一个还是第二个，原来的条件不变",
        "Should I reverse the order or keep it the same?",
    ],
)
def test_a_permutation_does_not_authorize_alternatives_or_a_new_condition(text):
    with pytest.raises(ValueError, match="context_reuse_not_authorized"):
        check_reuse(quote=text, previous="把球放在盘子上 把钥匙放进盒子", permutation=True)


@pytest.mark.parametrize("text", ["顺序不变", "按原顺序继续", "第二个先不要", "Keep the original order."])
def test_an_order_noun_or_a_negative_cannot_authorize_a_permutation(text):
    with pytest.raises(ValueError, match="context_reuse_not_authorized"):
        check_reuse(quote=text, previous="打开门，拿起杯子", permutation=True)


@pytest.mark.parametrize("text", ["改变顺序", "交换第一项和第二项", "把顺序倒过来", "Change the order."])
def test_a_direct_request_to_permute_is_not_a_second_action(text):
    check_reuse(quote=text, previous="打开门，拿起杯子", permutation=True)
