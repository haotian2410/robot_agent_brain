"""An answer to an object clarification is not an instruction to replan."""
from types import SimpleNamespace as Obj

import pytest

from robot_agent_brain.contracts.turn import BrainTurn
from robot_agent_brain.semantics.recovery_frame import amend_selection, remember_selection, StepFields
from robot_agent_brain.session.conversation_memory import StepLedgerEntry
from robot_agent_brain.web.service import AgentService

SCENE = dict(scene_digest="committed", catalog_revision="cat1")
SOURCE = dict(entity_id="e1", semantic_name="marker", tags=["记号笔"], category="tool", color="blue")
DEST = dict(entity_id="e2", semantic_name="tray", tags=["托盘"], category="container")


@pytest.mark.parametrize("words", ["请描述一下把杯子放进箱子的过程", "报告一下拉门的状态",
                                    "别动用机器人，把红色圆柱缩小", "不使用夹爪，移动左边的零件"])
def test_non_motion_requests_are_safe_even_if_the_selected_label_is_wrong(words):
    from robot_agent_brain.models.fusion_router import protect_actions, RouteError
    with pytest.raises(RouteError):
        protect_actions([words], ["robot_task"])


def task():
    command = "把蓝色记号笔放进托盘"
    return BrainTurn(status="accepted", turn_kind="robot_task", instruction=command, task_intent=dict(
        instruction=command, entities=[SOURCE, DEST],
        operations=[dict(operation_id="op-1", task_type="pick_and_place", source="e1", destination="e2",
                         placement_target=dict(kind="container_interior", reference="e2", relation="inside"))]))


def pending(turn, **fields):
    row = StepLedgerEntry(step_id="step-1", original_step_index=1, instruction=turn.instruction,
                          status="clarification", route_hint=turn.turn_kind, **fields)
    chain = Obj(step_ledger=[row], root_failure_turn_id="pending-1")
    remember_selection(chain, (turn, "e1"), **SCENE)
    return chain


def answer(raw="左边的", role="source", value="leftmost", effective="把左边的蓝色记号笔放进托盘"):
    return dict(raw_current_user_text=raw, scope="failed_step", effective_instruction=effective,
                accepted_amendments=[dict(field="selection", subject_role=role,
                    value=dict(relation=value, reference=None),
                    evidence=dict(source="current_user_text", text=raw))])


def predicates(turn):
    return [(r.subject, r.relation) for r in StepFields(turn).relations]


def test_role_delta_preserves_support_destination_and_independent_axes():
    from robot_agent_brain.contracts.spatial import SpatialRelation
    original = task()
    original.task_intent.spatial_relations.extend([
        SpatialRelation(subject="e1", relation=rel, reference="table") for rel in ("on", "front")])
    ledger = pending(original)
    # The user answers the other role first. R quotes the predicate, not
    # necessarily the noun (and not a rewritten instruction).
    proof = answer("托盘选最左边", "destination")
    proof["accepted_amendments"][0]["evidence"]["text"] = "最左边"
    dest = amend_selection(ledger, proof, revision="refine", **SCENE)
    assert predicates(dest) == [("e1","on"), ("e1","front"), ("e2","leftmost")]
    proof["raw_current_user_text"] = "最左边"
    assert amend_selection(ledger, proof, revision="refine", **SCENE) is None
    ledger = pending(dest)
    left = answer("桌面左半区的记号笔", value="left")
    delta, = left["accepted_amendments"]
    delta["value"]["reference"] = "table"
    delta["evidence"]["text"] = "左半区"
    chosen = amend_selection(ledger, left, revision="refine", **SCENE)
    assert predicates(chosen) == [*predicates(dest), ("e1", "left")]
    ledger = pending(chosen)
    remember_selection(ledger, (chosen, "e2"), **SCENE)
    right = answer("不对，记号笔选桌面右侧的", value="right")
    delta, = right["accepted_amendments"]
    delta["value"]["reference"] = "table"
    delta["evidence"]["text"] = "桌面右侧的"
    assert amend_selection(ledger, right, revision="refine", **SCENE) is None
    revised = amend_selection(ledger, right, revision="revise", **SCENE)
    assert predicates(revised) == [*predicates(dest), ("e1", "right")]
    assert revised.task_intent.operations == original.task_intent.operations
    assert revised.task_intent.entities == original.task_intent.entities
    assert predicates(original) == [("e1","on"), ("e1","front")]
    delta["evidence"]["text"] = "不存在的引文"
    assert amend_selection(ledger, right, revision="revise", **SCENE) is None


def test_out_of_order_answer_uses_the_original_asset_family_even_after_binding():
    from robot_agent_brain.contracts.asset_catalog import AssetCatalogSnapshot, CatalogAsset
    family = ["container_small", "container_tall"]
    catalog = AssetCatalogSnapshot(revision="sha256:" + "b"*64, models=tuple(
        CatalogAsset(asset_key=f"model:{i}", name=name, tags=("receptacle",))
        for i, name in enumerate(family, 1)))
    old = task()
    dest = old.task_intent.entities[1]
    dest.semantic_name, dest.aliases, dest.tags = "", family, []
    proof = answer("Use the leftmost receptacle", "destination")
    proof["accepted_amendments"][0]["evidence"]["text"] = "leftmost"
    fresh = dict(scene_digest="fresh", catalog_revision=catalog.revision)
    ledger = pending(old)
    remember_selection(ledger, (old, "e1"), **fresh)
    result = amend_selection(ledger, proof, revision="refine", asset_catalog=catalog, **fresh)
    assert predicates(result) == [("e2", "leftmost")]
    assert result.task_intent.entities == old.task_intent.entities
    assert amend_selection(ledger, proof, revision="refine", **fresh) is None


@pytest.mark.parametrize("reply,relation,anchor,key", [
    ("桌面左侧的。", "left", "table", "table"),
    ("The one on the right side of the desk.", "right", "desktop", "table"),
    ("离托盘最近的。", "nearest", "tray", "e2"),
    ("the farthest from the tray", "farthest", "e2", "e2"),
])
def test_anchored_selection_consumes_the_typed_delta(reply,relation,anchor,key):
    original=task()
    draft=pending(original)
    amendment=answer(reply,value=relation,effective=original.instruction + reply)
    change, = amendment["accepted_amendments"]
    change["value"]["reference"]=anchor
    turn=amend_selection(draft,amendment,**SCENE)
    selection,=turn.task_intent.spatial_relations
    assert (selection.subject,selection.relation,selection.reference)==("e1",relation,key)
    assert turn.task_intent.operations==original.task_intent.operations
    assert turn.task_intent.entities==original.task_intent.entities
    assert not predicates(original)
    change["evidence"]["text"]="other"
    assert amend_selection(draft,amendment,**SCENE) is None


@pytest.mark.parametrize("reference,selection", [
    ("table","nearest"), ("e1","left"), ("tray","leftmost"), ("missing","near"), ("tray","?")])
def test_unmentioned_missing_self_or_wrong_arity_is_not_reused(reference, selection):
    proof=answer("靠近托盘的记号笔",value=selection)
    proof["accepted_amendments"][0]["value"]["reference"]=reference
    assert amend_selection(pending(task()),proof,**SCENE) is None


def test_instance_answer_must_have_been_offered_and_explicitly_named():
    draft=pending(task())
    remember_selection(draft,(task(),"e1",[22,25]),**SCENE)
    proof=answer("ID 25")
    proof["accepted_amendments"][0]["value"]=25
    selected=amend_selection(draft,proof,**SCENE)
    assert selected.task_intent.entities[0].scene_object_ids==[25]
    proof["accepted_amendments"][0]["value"]=22
    assert amend_selection(draft,proof,**SCENE) is None
    remember_selection(draft,(task(),"e1",[25,27]),**SCENE)
    proof=answer("ID 22")
    proof["accepted_amendments"][0]["value"]=22
    assert amend_selection(draft,proof,**SCENE) is None


def test_two_selections_and_an_explicit_revision_preserve_entire_operation_on_restart():
    original = task()
    chain = pending(original)
    frozen = chain.step_ledger[0].model_dump_json()
    chain.step_ledger[0] = StepLedgerEntry.model_validate_json(frozen)
    left = amend_selection(chain, answer(), **SCENE)
    assert predicates(left) == [("e1", "leftmost")]
    assert not predicates(original)
    assert chain.step_ledger[0].model_dump_json() == frozen
    chain.step_ledger[0].instruction = left.instruction
    remember_selection(chain, (left, "e2"), **SCENE)
    assert amend_selection(chain, answer(), **SCENE) is None  # unqualified reply to the wrong question
    right = amend_selection(chain, answer("不对，改成右边的记号笔。", "source", "rightmost",
                                           "把右边的蓝色记号笔放进托盘"), **SCENE)
    assert predicates(right) == [("e1", "rightmost")]
    chain.step_ledger[0].instruction = right.instruction
    remember_selection(chain, (right, "e2"), **SCENE)
    final = amend_selection(chain, answer("前面的托盘", "destination", "frontmost",
                                          "把右边的蓝色记号笔放进前面的托盘"), **SCENE)
    assert predicates(final) == [("e1","rightmost"), ("e2","frontmost")]
    assert final.task_intent.operations == original.task_intent.operations
    assert final.task_intent.entities == original.task_intent.entities


@pytest.mark.parametrize("change", [dict(scene_digest="diff"), dict(catalog_revision="cat2")])
def test_changed_evidence_prevents_reuse(change):
    assert amend_selection(pending(task()), answer(), **(SCENE | change)) is None


@pytest.mark.parametrize("fields", [dict(control_run_ids=["sent"]), dict(confirmed_effects=["1"]),
                                     dict(source_clauses=["first", "then"]), dict(receipts=[{"v":1}])])
def test_reject_effects_and_merged_motion_segments(fields):
    assert amend_selection(pending(task(), **fields), answer(), **SCENE) is None


@pytest.mark.parametrize("raw", ["左侧的", "左边的托盘", "左边的，放进盒子", "上一次那个", "不是左边的",
                                  "the one on the left of the bowl", "右边的"])
def test_nonlocal_or_contradictory_answer_requires_fresh_understanding(raw):
    assert amend_selection(pending(task()), answer(raw), **SCENE) is None


@pytest.mark.parametrize("raw,expected", [("The green one.", "green"), ("黑色那个", "black"),
        ("左边的", {"relation":"leftmost", "reference":None}),
        ("The front one", {"relation":"frontmost", "reference":None})])
def test_single_answer_to_an_identified_slot_needs_no_model(raw, expected):
    from robot_agent_brain.semantics.recovery_frame import answer_selection
    original = task()
    original.task_intent.entities[0].color = None
    original.instruction = original.task_intent.instruction = "Put the marker in the tray"
    ledger = pending(original)
    choice = answer_selection(ledger, raw, **SCENE)
    change, = choice.amendments
    assert (choice.target_step_id, change.subject_role, change.value) == ("step-1", "source", expected)
    assert not answer_selection(ledger, raw, scene_digest="old", catalog_revision="cat1")
    assert not answer_selection(ledger, raw, scene_digest="committed", catalog_revision="obsolete")
    assert not answer_selection(ledger, raw, scene_digest=None, catalog_revision="cat1")
    assert ledger.step_ledger[0].canonical_turn == original.model_dump(mode="json")


@pytest.mark.parametrize("raw", ["the gray mug", "the left one and the front one", "orange", "不是蓝色的",
    "把它们都改成蓝色的", "换最上层的", "the one next to the blue one", "the green one?"])
def test_direct_answer_cannot_guess_an_action_reference_or_object(raw):
    from robot_agent_brain.semantics.recovery_frame import answer_selection
    original = task()
    original.task_intent.entities[0].color = None
    assert not answer_selection(pending(original), raw, **SCENE)


@pytest.mark.parametrize("words", ["最左边那支记号笔", "最左边那个", "the leftmost marker"])
def test_classifier_variants_keep_the_same_target(words):
    assert predicates(amend_selection(pending(task()), answer(words), **SCENE)) == [("e1", "leftmost")]


@pytest.mark.parametrize("raw,value", [("绿色的。", "green"), ("The green one.", "#00FF00")])
@pytest.mark.parametrize("field", ["selection", "color"])
def test_color_answer_is_a_source_filter_not_a_change_of_properties(raw, value, field):
    from robot_agent_brain.semantics.recovery_frame import validate_reinterpreted_step, selection_role
    original = task()
    original.task_intent.entities[0].color = None
    original.instruction = original.task_intent.instruction = "Put the marker in the tray"
    chain = pending(original)
    assert selection_role(chain.step_ledger[0]) == "source"
    change = answer(raw, effective="Put the green marker in the tray")
    change["accepted_amendments"][0].update(field=field, value=value)
    amended = amend_selection(chain, change, **SCENE)
    assert amended.task_intent.operations == original.task_intent.operations
    assert [e.color for e in StepFields(amended).entities] == ["green", None]
    validate_reinterpreted_step(amended, change)
    remember_selection(chain, (original,"e2"), **SCENE)
    assert selection_role(chain.step_ledger[0]) == "destination"
    assert amend_selection(chain, change, **SCENE) is None


@pytest.mark.parametrize("phrase,value", [("The blue marker.", "blue"), ("蓝色的记号笔", "#0000ff"),
                                          ("I meant the blue one", "蓝色")])
def test_fresh_understanding_matches_a_selector_by_role_not_answer_length(phrase, value):
    from robot_agent_brain.semantics.recovery_frame import validate_reinterpreted_step
    turn = task()
    change = answer(phrase)
    change["accepted_amendments"][0]["value"] = value
    validate_reinterpreted_step(turn, change)
    source, destination = turn.task_intent.entities
    source.color, destination.color = "red", "blue"
    with pytest.raises(ValueError, match="condition_lost:selection"):
        validate_reinterpreted_step(turn, change)


@pytest.mark.parametrize("text", ["改成绿色", "绿色和紫色", "the one next to the green one", "不是绿色的"])
def test_do_not_interpret_new_edits_negations_or_other_referents_as_bare_colors(text):
    original = task()
    original.task_intent.entities[0].color = None
    change = answer(text)
    change["accepted_amendments"][0]["value"] = "green"
    assert amend_selection(pending(original), change, **SCENE) is None


def test_edit_and_query_share_role_semantics_without_changing_the_action():
    edit = BrainTurn(status="accepted", turn_kind="scene_edit", instruction="把记号笔移动五厘米",
        scene_edit=dict(entities=[SOURCE], operations=[dict(operation="translate", target="e1",
                                                            distance_m=0.05, direction="right")]))
    query = BrainTurn(status="accepted", turn_kind="scene_query", instruction="Where is the marker?",
        scene_query=dict(entities=[SOURCE], target="e1", query_type="position"))
    for original in (edit, query):
        correction = answer("the left marker", effective=original.instruction + " (the left marker)")
        amended = amend_selection(pending(original), correction, **SCENE)
        assert predicates(amended) == [("e1", "leftmost")]
        assert StepFields(amended).operations == StepFields(original).operations
        assert amended.turn_kind == original.turn_kind


def test_decomposition_resumes_without_redoing_d_router_or_committed_prefix(monkeypatch):
    chain = pending(task())
    chain.step_ledger[0].step_id = "step-2"
    chain.step_ledger.insert(0,StepLedgerEntry(step_id="step-1", original_step_index=1,
        route_hint="scene_edit", instruction="增加一个记号笔", status="committed"))
    ctx = {"resume": True}
    monkeypatch.setattr("robot_agent_brain.web.service.digest", lambda scene: SCENE["scene_digest"])
    pipeline = Obj(asset_catalog=Obj(revision="cat1"))
    session = Obj(scene=object(), pipeline=pipeline, fusion_context=ctx, last_recovery_evidence=answer(),
        conversation_memory=Obj(goals=Obj(queued_goals=[]), active_failure_chain=chain))
    req = Obj(change_kind="scene_edit",command=answer()["effective_instruction"])
    steps = AgentService.decomposition(None,req,session)
    assert [s.kind.value for s in steps] == ["scene_edit", "robot_task"]
    assert ctx["repaired_step"] == 2
    assert predicates(ctx["amended_turn"]) == [("e1","leftmost")]


def test_additions_do_not_force_a_typed_correction_back_through_d_or_merge_messages(monkeypatch):
    from robot_agent_brain.contracts.decomposition import Subtask
    from robot_agent_brain.models.task_decomposition import execution_segments
    monkeypatch.setattr("robot_agent_brain.web.service.digest", lambda scene: SCENE["scene_digest"])
    ctx = {"resume": True, "direct_answer": True}
    waiting = ["然后抓取一个杯子，再把它放下", "最后把勺子放回盒子"]
    def new_only(instruction, additions):
        assert [instruction,*additions] == waiting
        return [Obj(steps=[Subtask(kind="robot_task",instruction=t) for t in part])
                for part in [instruction.split("，"),additions]]
    session = Obj(scene=object(), pipeline=Obj(asset_catalog=Obj(revision="cat1"), decompose_pending=new_only),
        fusion_context=ctx, last_recovery_evidence=answer(),
        conversation_memory=Obj(goals=Obj(queued_goals=waiting), active_failure_chain=pending(task())))
    steps = AgentService.decomposition(None,Obj(change_kind="scene_edit",command="最左边的"),session)
    grouped, sources = execution_segments(steps, starts=ctx["segment_starts"])
    assert predicates(ctx["amended_turn"]) == [("e1","leftmost")]
    assert sources == [[answer()["effective_instruction"]],waiting[0].split("，"),[waiting[1]]]
    assert grouped[0].instruction == ctx["amended_turn"].instruction
    assert ctx["consumed_queue"] and ctx["deferred_split"]


def test_separate_planned_suffix_survives_a_second_repair(monkeypatch):
    from robot_agent_brain.models.task_decomposition import execution_segments
    monkeypatch.setattr("robot_agent_brain.web.service.digest", lambda scene: SCENE["scene_digest"])
    ctx = {"resume": True}
    chain = pending(task())
    chain.step_ledger.append(StepLedgerEntry(step_id="step-2", original_step_index=2,
        route_hint="robot_task", instruction="拿起水杯", status="not_run"))
    session = Obj(scene=object(), pipeline=Obj(asset_catalog=Obj(revision="cat1")),
        fusion_context=ctx, last_recovery_evidence=answer(),
        conversation_memory=Obj(goals=Obj(queued_goals=[]), active_failure_chain=chain))
    steps = AgentService.decomposition(None,Obj(change_kind="scene_edit",command="最左边的"),session)
    assert execution_segments(steps, starts=ctx["segment_starts"])[1] == [
        [answer()["effective_instruction"]], ["拿起水杯"]]
