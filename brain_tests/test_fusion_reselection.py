"""A corrected answer is a predicate on a frozen role, not a second transfer."""
from types import SimpleNamespace as Obj

import pytest

from robot_agent_brain.contracts.spatial import SpatialRelation
from robot_agent_brain.grounding.scene_grounder import SceneGrounder
from robot_agent_brain.models.failure_context import continuation_contract, read_continuation
from robot_agent_brain.session.fusion_memory import GoalMemory
from robot_agent_brain.session.pending_proposal import PendingSelection
from robot_agent_brain.web.goal_input import goal_input
from robot_agent_brain.web.protocol import digest
from robot_agent_brain.web.service import AgentService
from test_composite_orchestrator import place_on_table
from test_fusion_memory import session, turn
from test_recolored_selection import item, scene_


def selected(kind="color"):
    s = session()
    s.scene = scene_(item(41, -.15, colour="#FF0000"), item(3, .15, colour="#0000FF"))
    s.pipeline = Obj(asset_catalog=Obj(revision="fruits"))
    old = place_on_table()
    old.asset_catalog_revision = s.pipeline.asset_catalog.revision
    if kind == "color":
        answer, value = "红色的", "red"
        old.task_intent.entities[0].color = value
    elif kind == "region":
        answer, value = "桌面左侧的", {"relation": "left", "reference": "table"}
        old.task_intent.spatial_relations = [SpatialRelation(subject="a", relation="left", reference="t")]
    else:
        answer, value = "左边那个", {"relation": "leftmost", "reference": None}
        old.task_intent.spatial_relations = [SpatialRelation(subject="a", relation="leftmost")]
    amend = dict(field="selection", subject_role="source", value=value)
    frozen = PendingSelection.capture(old, amend, digest(s.scene))
    assert frozen is not None
    s.fusion_context = dict(pending_selection=frozen, direct_answer=True, amended_turn=old,
                            amendment_scope=amend, intent="refine")
    submitted = turn(command=answer, evidence=Obj(accepted_amendments=[amend]))
    submitted.effective_instruction = old.instruction
    s.conversation_memory.goals.record(s, submitted, {}, uncertain=False)
    s.fusion_context = {}
    return s


@pytest.mark.parametrize("kind,text,response", [
    ("color", "不，是蓝色的", {"color": "蓝色"}),
    ("color", "不，是蓝色的", {"color": "蓝色的"}),
    ("color", "Actually, the blue one.", {"color": "blue"}),
    ("rank", "改成最右边的", {"rank": "rightmost", "quote": "最右边"}),
    ("region", "桌面右半区的，目的地不变", {"region": "right", "quote": "右半区"}),
])
def test_reselect_preserves_the_verified_task_without_new_u_or_model_ids(kind, text, response):
    s = selected(kind)
    prior = s.conversation_memory.goals.model_dump_json()
    old = s.conversation_memory.goals = GoalMemory.model_validate_json(prior)
    previous = old.language_goal()
    assert previous["editable_selection"] == {"criterion": kind, "role": "source"}
    assert "41" not in str(previous) and "digest" not in str(previous)
    router = Obj(resolve_follow_up=lambda current, context: read_continuation(
        continuation_contract(context), dict(intent="reselect", **response), current, english=False))
    original = old.pending_selection.turn
    instruction = goal_input(s, Obj(command=text), router)
    assert instruction == original.instruction
    steps = AgentService.decomposition(Obj(), Obj(change_kind="scene_edit", command=instruction), s)
    assert len(steps) == 1
    corrected = s.fusion_context["amended_turn"]
    assert original.task_intent.operations == corrected.task_intent.operations
    assert original.task_intent.entities[1] == corrected.task_intent.entities[1]
    for plan, selected_id in [(original, 41), (corrected, 3)]:
        concrete = SceneGrounder().ground(plan.task_intent, s.scene, {})
        assert [e.scene_object_id for e in concrete.entities] == [selected_id, 0]
    assert old.model_dump_json() == prior
    revision = turn("2", text)
    revision.effective_instruction = instruction
    old.record(s, revision, {}, uncertain=False)
    assert old.selection_answers == {"source": text}
    assert old.revisions[-1].replaced
    assert old.pending_selection.turn == corrected
    s.fusion_context = {"intent": "new_task"}
    old.record(s, turn("3", "有几个物体", "answered"), {}, uncertain=False)
    assert not old.pending_selection


def test_no_reselection_of_an_unconfirmed_slot_or_stale_scene():
    obj = selected()
    previous = obj.conversation_memory.goals.language_goal()
    raw = dict(intent="reselect", color="blue")
    for changed in [dict(state="completed"), dict(answers={}), dict(editable_selection=None)]:
        with pytest.raises(ValueError):
            read_continuation(continuation_contract({**previous, **changed}), raw, "blue", english=True)
    with pytest.raises(ValueError, match="quote_missing"):
        read_continuation(continuation_contract(previous), raw, "green", english=True)
    typed = read_continuation(continuation_contract(previous), raw, "blue", english=True)
    for stamp, catalog in [(digest(obj.scene), "different"), ("changed", "fruits")]:
        with pytest.raises(ValueError, match="snapshot_changed"):
            obj.conversation_memory.goals.pending_selection.revise(
                typed.reselect, scene_digest=stamp, revision=catalog)
