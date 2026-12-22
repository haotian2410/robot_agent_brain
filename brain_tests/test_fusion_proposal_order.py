"""A language-level priority changes exactly one pending group's ordering."""
from types import SimpleNamespace

import pytest

from robot_agent_brain.models.failure_context import continuation_contract, read_continuation
from robot_agent_brain.session.pending_proposal import PendingTransfer
from robot_agent_brain.grounding.scene_grounder import SceneGrounder
from robot_agent_brain.planning.task_expander import TaskExpander
from robot_agent_brain.web.protocol import digest
from test_composite_orchestrator import place_on_table
from test_recolored_selection import item, scene_
from test_fusion_memory import session, turn


def candidate():
    proposal = place_on_table()
    proposal.asset_catalog_revision = "catalog-A"
    proposal.task_intent.entities[0].count = 3
    world = scene_(item(75, 0), item(9, -.1), item(13, .1))
    group = SceneGrounder().ground(proposal.task_intent, world, {})
    result = SimpleNamespace(grounded_task=TaskExpander().expand(group, world))
    return PendingTransfer.from_result(proposal, result, digest(world)), world


@pytest.mark.parametrize("first,ids",[("rightmost",[13,75,9]),("leftmost",[9,75,13]),
                                      ("middle",[75,9,13])])
def test_priority_only_changes_source_order_and_reuses_normal_grounding(first, ids):
    saved, world = candidate()
    saved = PendingTransfer.model_validate_json(saved.model_dump_json())
    actual = saved.bindings(first,world,scene_digest=digest(world),revision="catalog-A")
    assert actual == {"a":ids, "t":[0]}
    ground = SceneGrounder().ground(saved.turn.task_intent,world,actual)
    concrete = TaskExpander().expand(ground,world)
    keys = {e.entity_id:e.scene_object_id for e in concrete.entities}
    assert [(keys[op.source],keys[op.destination]) for op in concrete.operations] == [(i,0) for i in ids]
    assert saved.members == [75,9,13]


def test_tie_scope_and_lease_preconditions_block_unsafe_reordering():
    saved, world = candidate()
    assert saved.bindings("frontmost",world,scene_digest=digest(world),revision="catalog-A") is None
    for stamp,rev in [("changed","catalog-A"),(digest(world),"catalog-B")]:
        with pytest.raises(ValueError,match="candidate_snapshot_changed"):
            saved.bindings("leftmost",world,scene_digest=stamp,revision=rev)
    change = dict(intent="member_first", first="leftmost")
    for state, size, grant in [("planned_only",2,False),("completed",2,True),("planned_only",1,True)]:
        adapter = continuation_contract(dict(state=state,shared_action_member_count=size),priority=grant)
        with pytest.raises(ValueError):
            read_continuation(adapter, change, "left", english=True)


def test_offer_lasts_for_one_proposal_and_discloses_no_ids_or_commands():
    s = session()
    g = s.conversation_memory.goals
    s.fusion_context["planned_group"],s.scene = candidate()
    g.record(s, turn(), {}, uncertain=False)
    lang = g.language_goal()
    assert lang == {"state":"planned_only","shared_action_member_count":3,"remaining":["把杯子放进盒子"]}
    adapter = continuation_contract(lang,priority=True)
    assert "_Reorder" not in adapter.json_schema()["$defs"]
    with pytest.raises(ValueError):
        read_continuation(adapter, dict(intent="reorder", original_actions=["all", "all"],
                                         new_order=[1, 2]), "right first", english=True)
    follow = read_continuation(adapter,dict(intent="member_first",first="rightmost"),"right first",english=True)
    assert follow.intent == "revise" and follow.member_priority == "rightmost"
    with pytest.raises(ValueError):
        read_continuation(adapter,dict(intent="member_first",first="rightmost",destination=6),
                          "right first",english=True)
    s.fusion_context = {"intent":"new_task"}
    g.record(s,turn("2","其他任务","answered"),{},uncertain=False)
    assert g.shared_transfer is None and "shared_action_member_count" not in g.language_goal()


def test_no_duplicated_effect_when_reordering_unbound_prior_language():
    adapter = continuation_contract(dict(state="planned_only", remaining=["Move both."]), priority=True)
    change = dict(intent="reorder", original_actions=["Move both.", "Move both."], new_order=[2, 1])
    answer = read_continuation(adapter, change, "Right first", english=True)
    assert answer.intent == "ask" and "Move both" not in answer.instruction


def test_shared_group_only_describes_permuting_its_member_ids():
    from test_fusion_router import provider
    llm, calls = provider({"intent":"member_first","first":"rightmost"})
    state = dict(state="planned_only", shared_action_member_count=2, remaining=["Put both in the box"])
    answer = llm.resolve_follow_up("Do the rightmost one first.", state)
    assert answer.member_priority == "rightmost"
    prompt = calls[0]["messages"][0]["content"]
    assert "member_first" in prompt and "original_actions" not in prompt
    assert "{order_change}" not in prompt


def saved_pair():
    from robot_agent_brain.session.pending_proposal import PendingSequence
    from robot_agent_brain.session.conversation_memory import StepLedgerEntry
    s = session()
    s.scene = scene_(item(75, 0), item(13, .1))
    plan = place_on_table()
    plan.asset_catalog_revision = "catalog-A"
    intent = plan.task_intent
    intent.entities.append(intent.entities[0].model_copy(update={"entity_id": "b"}))
    intent.operations.append(intent.operations[0].model_copy(deep=True, update={
        "operation_id":"op-2", "depends_on":["op-1"], "source":"b"}))
    answers = {"a":[75], "b":[13], "t":[0]}
    ground = SceneGrounder().ground(intent, s.scene, answers)
    result = SimpleNamespace(grounded_task=TaskExpander().expand(ground, s.scene))
    row = StepLedgerEntry(step_id="step-1", original_step_index=1, status="plan_ready_unexecuted",
        instruction="Put A here then place B there", source_clauses=["Put A here", "place B there"])
    s.fusion_context["planned_sequence"] = PendingSequence.from_result(plan, result, digest(s.scene))
    return s, row


def test_only_change_order_without_duplicating_or_regenerating_a_destination():
    from test_fusion_router import provider
    s, row = saved_pair()
    g = s.conversation_memory.goals
    g.record(s, turn(steps=[row]), {}, uncertain=False)
    g = type(g).model_validate_json(g.model_dump_json())
    state = g.language_goal()
    assert state == dict(state="planned_only",remaining=row.source_clauses,bound_actions=2)
    llm, calls = provider({"intent":"reorder","new_order":[2,1]})
    follow = llm.resolve_follow_up("In reverse, please.", state)
    assert follow.permutation == [2,1]
    assert "original_actions" not in str(calls)
    swap, bindings = g.reorderable.permute(follow.permutation, follow.instruction,
        scene_digest=digest(s.scene), revision="catalog-A")
    assert bindings == {"a":[75],"b":[13],"t":[0]}
    task = SceneGrounder().ground(swap.task_intent,s.scene,bindings)
    assert [(o.source, o.destination, o.depends_on) for o in task.operations] == [
        ("b","t",[]), ("a","t",["op-1"])]
    assert g.reorderable.turn.task_intent.operations[0].source == "a"
    with pytest.raises(ValueError, match="snapshot_changed"):
        g.reorderable.permute([2,1], "change", scene_digest="old", revision="catalog-A")
    for bad in [[1], [1,1], [2,1,3], [1,0]]:
        with pytest.raises(ValueError):
            read_continuation(continuation_contract(state),dict(intent="reorder",new_order=bad),
                              "change",english=True,active_clauses=state["remaining"])


@pytest.mark.parametrize("bad", ["effect","unknown","missing_clause","partial","request","execution"])
def test_only_a_whole_unexecuted_proposal_can_be_permuted(bad):
    s, row = saved_pair()
    g = s.conversation_memory.goals
    if bad == "effect":
        row.confirmed_effects = ["op-1"]
    if bad == "partial":
        row.status = "executed_confirmed"
    if bad == "missing_clause":
        row.source_clauses.pop()
    if bad == "request":
        s.pending_execution_request = "req"
    result = {"execution":{"request_id":"r"}} if bad=="execution" else {}
    g.record(s,turn(steps=[row]),result,uncertain=bad=="unknown")
    assert g.reorderable is None
    assert "bound_actions" not in (g.language_goal() or {})
