"""A C+D slot amendment needs positive evidence in the exact current quote."""

import pytest
from test_context_v3_edit_authority import pending
from test_context_v3_revise import change
from test_context_v3_safety_audit import SceneGrounder, compile_checked, pending_grasp, session
from test_fusion_proposal_order import candidate

from robot_agent_brain.context_v3.authority import _verify_amendment
from robot_agent_brain.context_v3.contracts import Change, Pending
from robot_agent_brain.context_v3.selection_evidence import direction_attested
from robot_agent_brain.web.protocol import digest


@pytest.mark.parametrize("quote,value", [
    ("好的","leftmost"), ("等一下","leftmost"), ("不是，右边那个","leftmost"), ("不是左边那个","leftmost"),
    ("前几天","frontmost"), ("然后呢","backmost"), ("之后再说","backmost"), ("稍等一下","lowest"),
    ("No","leftmost"), ("Okay","leftmost"), ("Wait","highest"), ("right now","rightmost"),
    ("go back","backmost"), ("I left.","leftmost"), ("Not the left one.","leftmost"),
    ("前边那个","backmost"), ("左边那个","table_left"), ("桌上左半边","leftmost"),
    ("左边或者右边","leftmost"), ("左边那个","middle"), ("桌子右上角的","table_right"),
    ("the left half of the table","table_front"), ("the left half of the table","leftmost"),
    ("the one at the front","backmost"), ("the highest one","lowest"),
    ("this", "all"), ("thanks", "all"), ("all right", "all"), ("不是全部", "all"),
])
def test_unauthorized_change_neither_reuses_a_grasp_nor_deletes_an_object(quote,value):
    grasp = session()
    pending_grasp(grasp)
    for s in (grasp, pending("删除苹果", "remove")):
        before = s.conversation_memory.model_dump_json()
        with pytest.raises(ValueError, match="context_"):
            compile_checked(s, quote, change(quote, "target.selection", value))
        assert s.conversation_memory.model_dump_json() == before


@pytest.mark.parametrize("quote,value,object_id", [
    ("左边那个","leftmost",12), ("不对，改成右边的。","rightmost",11), ("不是，右边那个","rightmost",11),
    ("最靠左的","leftmost",12), ("桌子左半边的","table_left",12), ("桌子上最右边的","rightmost",11),
    ("The one on the right.","rightmost",11), ("Actually, the leftmost one.","leftmost",12),
    ("The apple on the right half of the table.","table_right",11),
])
def test_matching_quote_reuses_the_selected_role_without_reparsing(quote,value,object_id):
    s = session()
    pending_grasp(s)
    run = compile_checked(s,quote,change(quote,"target.selection",value))
    turn = run.start(s,1)
    run.current.check_turn(turn)
    assert SceneGrounder().ground(turn.task_intent, s.scene).entities[0].scene_object_ids == [object_id]


@pytest.mark.parametrize("quote,value,wrong", [
    ("前面那个","frontmost","backmost"), ("最后面那个","backmost","frontmost"),
    ("中间那个","middle","leftmost"), ("最高的","highest","lowest"), ("最低的","lowest","highest"),
    ("最上面的","highest","lowest"), ("最下面的","lowest","highest"),
    ("离桌子最近的","nearest","farthest"), ("离杯子最远的","farthest","nearest"),
    ("the one in front","frontmost","table_front"), ("the one at the back","backmost","frontmost"),
    ("the highest one","highest","lowest"), ("the lowest","lowest","highest"),
    ("the closest one","nearest","farthest"), ("the furthest one","farthest","nearest"),
    ("the middle one","middle","leftmost"), ("The rightmost apple.","rightmost","table_right"),
    ("桌上前半部分","table_front","frontmost"), ("桌子后面的","table_back","backmost"),
    ("the left side of the table","table_left","leftmost"), ("the back half","table_back","backmost"),
    ("both","all","leftmost"), ("全部","all","leftmost"), ("两个都要","all","rightmost"),
    ("All of them.","all","rightmost"),
])
def test_field_verification_checks_values_without_expanding_the_wire_menu(quote,value,wrong):
    # nearest/farthest still require a reference and are not offered as unary patches.
    _verify_amendment(Change(field="source.selection", value=value, quote=quote))
    with pytest.raises(ValueError, match="context_"):
        _verify_amendment(Change(field="source.selection", value=wrong, quote=quote))


def group():
    saved, world = candidate()
    s = session(world)
    saved.turn.asset_catalog_revision = s.pipeline.asset_catalog.revision
    s.conversation_memory.goals.shared_transfer = saved
    s.conversation_memory.goals.lifecycle = "planned"
    s.conversation_memory.pending_context = [Pending(
        key="one", instruction=saved.turn.instruction, route="robot_task", canonical=saved.turn.model_dump(mode="json"),
        catalog_revision=saved.turn.asset_catalog_revision, scene_digest=digest(world),
    )]
    return s


@pytest.mark.parametrize("quote,value,ids", [
    ("Right first.","rightmost",[13,75,9]), ("先拿左边那个","leftmost",[9,75,13]),
    ("先拿中间的","middle",[75,9,13]),
])
def test_attested_member_priority_keeps_the_exact_members(quote,value,ids):
    s = group()
    run = compile_checked(s, quote, change(quote, "member_first", value))
    assert run.segments[0].parts[0].bindings == {"a": ids, "t": [0]}


@pytest.mark.parametrize("quote", ["好", "No", "先拿左边那个", "不要先拿右边那个", "The middle one first."])
def test_member_priority_cannot_reorder_a_group_without_evidence(quote):
    s = group()
    before = s.conversation_memory.model_dump_json()
    with pytest.raises(ValueError, match="context_"):
        compile_checked(s, quote, change(quote, "member_first", "rightmost"))
    assert s.conversation_memory.model_dump_json() == before


@pytest.mark.parametrize("quote,relation,opposite", [
    ("左", "left_of", "right_of"), ("改到右边", "right_of", "left_of"),
    ("改为前方", "front_of", "behind"), ("还是后面", "behind", "front_of"),
    ("Actually, on the right instead.", "right_of", "left_of"),
    ("in front of it", "front_of", "behind"), ("behind it", "behind", "front_of"),
    ("above the basket", "above", "below"), ("放在下面", "below", "above"),
])
def test_directional_relation_needs_same_axis_and_polarity(quote,relation,opposite):
    assert direction_attested(quote, relation)
    assert not direction_attested(quote, opposite)


@pytest.mark.parametrize("quote", ["右边那个", "The one on the right.", "the right one", "不是右边", "不选右边",
                                    "all right", "right now", "左边或右边", "桌面右上角"])
def test_candidate_choices_negations_and_ambivalent_phrases_are_not_landings(quote):
    assert not direction_attested(quote, "right_of")
