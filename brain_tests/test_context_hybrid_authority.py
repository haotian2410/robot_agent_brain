"""The short and long manifest encodings share the same pre-lease authority."""

from types import SimpleNamespace

import pytest
from test_context_v3_edit_authority import edit
from test_context_v3_safety_audit import grasp, session
from test_manifest_diff import scene
from test_manifest_hybrid import proposal

from robot_agent_brain.context_v3.contracts import Pending, StepOrigin
from robot_agent_brain.context_v3.manifest.diff import compile_plan
from robot_agent_brain.context_v3.manifest.entry import compile_run
from robot_agent_brain.context_v3.manifest.protocol import wire
from robot_agent_brain.context_v3.manifest.reader import _parse
from robot_agent_brain.context_v3.manifest.runtime import Run
from robot_agent_brain.context_v3.manifest_safety import check_confirmation, check_step


def read(view, raw):
    decision, cursor, complete = _parse(view, raw, wire(view), None, 0, 0)
    assert complete and cursor == len(view.current)
    return decision


@pytest.mark.parametrize(
    "text",
    [
        "不继续",
        "继续用右边那个",
        "继续，但换一个",
        "Continue with both.",
        "Continue with the other one.",
        "继续拿最远那个",
        "Go ahead with #11.",
    ],
)
@pytest.mark.parametrize("short", [True, False])
def test_resume_does_not_ignore_a_changed_operand_or_veto(text, short):
    view, _ = proposal(text)
    raw = (
        {"intent": "confirm"}
        if short
        else {"intent": "update", "quote": text, "steps": [{"id": "p1"}]}
    )
    with pytest.raises(ValueError, match="context_reuse_not_authorized"):
        compile_plan(view, read(view, raw))


@pytest.mark.parametrize(
    "text", ["继续，打开它", "Go ahead, press it.", "No, the same one.", "上次那个呢"]
)
def test_same_object_does_not_confirm_a_different_skill(text):
    turn = grasp()
    with pytest.raises(ValueError, match="context_"):
        check_confirmation(
            text,
            SimpleNamespace(
                instruction=turn.instruction, canonical=turn.model_dump(mode="json")
            ),
        )


@pytest.mark.parametrize(
    "text", ["还是拿之前那个", "拿刚刚那个就行", "Just pick up the same one."]
)
def test_same_pickup_allows_a_restated_action(text):
    turn = grasp()
    check_confirmation(
        text,
        SimpleNamespace(
            instruction=turn.instruction, canonical=turn.model_dump(mode="json")
        ),
    )


@pytest.mark.parametrize(
    "text", ["好的", "不想取消", "红色的", "Yes, use that same one as planned."]
)
def test_a_single_remaining_step_still_needs_withdrawal_authority(text):
    view, _ = proposal(text)
    with pytest.raises(ValueError, match="context_cancel_scope_invalid"):
        read(view, {"intent": "cancel"})


@pytest.mark.parametrize(
    "prefix,clause",
    [
        ("取消旧计划，不要", "删除苹果"),
        ("只想知道是否", "删除苹果"),
        ("不要执行以下操作：", "删除苹果"),
        ("Do not ", "delete the apple."),
        ("Never execute this instruction: ", "remove the apple."),
        ("Tell me whether to ", "delete the apple."),
    ],
)
def test_global_quote_cannot_cut_the_predicate_out_of_its_scope(prefix, clause):
    view, _ = proposal(prefix + clause)
    decision = read(
        view,
        {
            "intent": "new_task",
            "quote": view.current,
            "steps": [{"id": "n1", "quote": clause}],
        },
    )
    run = Run(view, decision=decision)
    with pytest.raises(ValueError, match="context_action_ambiguous"):
        compile_run(session(), run, SimpleNamespace())
    assert not run.segments and not run.activated


@pytest.mark.parametrize(
    "prefix,clause",
    [
        ("不用拿苹果了，", "把香蕉放进篮子。"),
        ("取消旧计划，然后", "删除苹果"),
        ("Forget the move, ", "just color the cube green."),
        ("Could you please ", "delete the apple?"),
    ],
)
def test_a_closed_veto_or_polite_preface_can_introduce_a_distinct_task(prefix, clause):
    view, _ = proposal(prefix + clause)
    decision = read(
        view,
        {
            "intent": "new_task",
            "quote": view.current,
            "steps": [{"id": "n1", "quote": clause}],
        },
    )
    assert compile_plan(view, decision).revision.superseded == ["same"]


@pytest.mark.parametrize(
    "text",
    [
        "拿起左边的苹果",
        "删除左边的苹果",
        "不用把左边的苹果改蓝",
        "把左边的苹果摆成一排",
        "Pick up the left apple.",
        "Remove the left apple.",
    ],
)
def test_selection_for_a_different_action_never_wakes_an_old_edit(text):
    old = "把苹果改成蓝色"
    p = Pending(
        key="edit",
        instruction=old,
        route="scene_edit",
        unresolved="target",
        canonical=edit(old, "update_properties").model_dump(mode="json"),
        origin=StepOrigin(goal_id="g", turn="0", quote=old, span=(0, len(old))),
    )
    view = scene(text, rows=[p])
    decision = read(
        view,
        {
            "intent": "update",
            "steps": [
                {
                    "id": "p1",
                    "quote": text,
                    "edit": {"target": {"selection": "leftmost"}},
                }
            ],
        },
    )
    run = Run(view, decision=decision)
    with pytest.raises(ValueError, match="context_"):
        compile_run(session(), run, SimpleNamespace())
    assert not run.segments and not run.activated


@pytest.mark.parametrize(
    "text", ["好的", "继续", "那个别动", "不要把苹果改蓝", "Cancel the previous plan."]
)
@pytest.mark.parametrize("route", ["scene_edit", "scene_layout"])
def test_exact_copied_control_text_cannot_become_a_write(text, route):
    with pytest.raises(ValueError, match="context_"):
        check_step(quote=text, instruction=text, route=route)


@pytest.mark.parametrize("top", [True, False])
@pytest.mark.parametrize(
    "prefix,clause",
    [
        ("取消旧任务，不要", "删除苹果"),
        ("取消旧任务，请告诉我能否", "删除苹果"),
        ("先取消旧任务，不执行以下操作：", "删除苹果"),
        ("Cancel the old plan and do not ", "delete the apple."),
    ],
)
def test_whole_withdrawal_cannot_swallow_a_negated_replacement(top, prefix, clause):
    v, _ = proposal(prefix + clause)
    raw = {
        "intent": "update",
        "removed": [{"id": "p1", "quote": v.current}],
        "steps": [{"id": "n1", "quote": clause}],
    }
    if top:
        raw["quote"] = v.current
    with pytest.raises(ValueError, match="context_action_ambiguous"):
        compile_plan(v, read(v, raw))


@pytest.mark.parametrize(
    "text",
    [
        "不要改旧任务",
        "别改原计划",
        "请不要修改原来的步骤",
        "Do not change the previous plan.",
        "Do not touch the old plan.",
    ],
)
def test_no_change_is_not_cancellation_or_withdrawal(text):
    v, _ = proposal(text)
    with pytest.raises(ValueError, match="context_cancel_scope_invalid"):
        read(v, {"intent": "cancel"})
    v = scene(text)
    raw = {
        "intent": "update",
        "quote": text,
        "removed": [{"id": "p1", "quote": text}],
        "steps": [{"id": "p2"}],
    }
    with pytest.raises(ValueError, match="context_removal_not_authorized"):
        compile_plan(v, read(v, raw))


@pytest.mark.parametrize(
    "text,withdrawal",
    [
        ("撤销前一步，继续第二步", "撤销前一步"),
        ("Cancel the first step and continue the second.", "Cancel the first step"),
    ],
)
def test_explicit_partial_withdrawal_preserves_other_step(text, withdrawal):
    v = scene(text)
    raw = {
        "intent": "update",
        "quote": text,
        "removed": [{"id": "p1", "quote": withdrawal}],
        "steps": [{"id": "p2"}],
    }
    plan = compile_plan(v, read(v, raw))
    assert plan.actions == [v.by_alias["p2"]]
    assert plan.revision.withdrawn == {v.by_alias["p1"].key: withdrawal}


@pytest.mark.parametrize(
    "text", ["取消旧计划，然后拿起杯子", "Cancel the old plan, pick up the mug."]
)
def test_a_full_step_quote_cannot_keep_the_cancelled_plan(text):
    v, _ = proposal(text)
    raw = {
        "intent": "update",
        "quote": text,
        "steps": [{"id": "p1"}, {"id": "n1", "quote": text}],
    }
    with pytest.raises(ValueError, match="context_reuse_not_authorized"):
        compile_plan(v, read(v, raw))


@pytest.mark.parametrize("prefix", ["取消", "撤销", "别，", "不执行："])
def test_an_unfinished_veto_does_not_grant_deletion(prefix):
    v, _ = proposal(prefix + "删除苹果")
    raw = {
        "intent": "new_task",
        "quote": v.current,
        "steps": [{"id": "n1", "quote": "删除苹果"}],
    }
    with pytest.raises(ValueError, match="context_action_ambiguous"):
        compile_plan(v, read(v, raw))


def test_layout_predicate_cannot_select_an_old_grasp_but_spacing_is_a_field():
    args = {
        "route": "robot_task",
        "prior_route": "robot_task",
        "previous": "拿起苹果",
        "instruction": "拿起苹果",
    }
    with pytest.raises(ValueError, match="context_motion_not_authorized"):
        check_step(
            **args,
            quote="把左边的苹果摆成一排",
            changes={"target": {"selection": "leftmost"}},
        )
    check_step(
        **{
            **args,
            "previous": "把苹果放在杯子左边",
            "instruction": "把苹果放在杯子左边",
        },
        quote="间距十厘米",
        changes={"destination": {"distance": "十厘米"}},
    )


@pytest.mark.parametrize(
    "prefix,task",
    [
        ("取消，", "拿起杯子"),
        ("算了，", "再拿起杯子"),
        ("Cancel, ", "pick up the mug."),
        ("Forget it. ", "Pick up the mug."),
        ("Cancel that and ", "pick up the mug."),
    ],
)
def test_an_independent_dismissal_allows_only_the_fresh_command(prefix, task):
    v, s = proposal(prefix + task)
    for quote in (task, v.current):
        raw = {
            "intent": "update",
            "quote": v.current,
            "steps": [{"id": "p1"}, {"id": "n1", "quote": quote}],
        }
        with pytest.raises(ValueError, match="context_reuse_not_authorized"):
            compile_plan(v, read(v, raw))
    raw = {
        "intent": "new_task",
        "quote": v.current,
        "steps": [{"id": "n1", "quote": task}],
    }
    run = Run(v, decision=read(v, raw))
    compile_run(s, run, SimpleNamespace(decide_routes=lambda rows: ["robot_task"]))
    assert run.program.revision.superseded == ["same"]
    assert [p.instruction for p in run.program.actions] == [task]
    assert not run.activated
