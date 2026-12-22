"""The live simulation takes one interpretation of each semantic role."""
from copy import deepcopy
import json

import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from test_fusion_evidence import creation, known
from test_fusion_roles import grammar
from test_fusion_router import provider
from test_fusion_step_amendment import task, pending, SCENE
from robot_agent_brain.contracts.spatial import ResolvedSelectionRelation
from robot_agent_brain.contracts.turn import BrainTurn
from robot_agent_brain.grounding.scene_relation_resolver import SceneRelationResolver
from robot_agent_brain.models.failure_context import FusionRevision, failure_context_wire_schema
from robot_agent_brain.models.fusion_domains import decode_output
from robot_agent_brain.models.fusion_roles import VERSION
from robot_agent_brain.models.task_decomposition import TaskDecompositionRequest, task_decomposition_wire_schema
from robot_agent_brain.models.task_understanding import TaskUnderstandingRequest
from robot_agent_brain.semantics.recovery_frame import StepFields, answer_selection, validate_reinterpreted_step


def test_set_complement_has_its_own_membership_and_no_positive_grant():
    from robot_agent_brain.models.fusion_roles import project_focus
    from robot_agent_brain.session.dialogue_state import DialogueState
    d = DialogueState(last_entity_ids=[9, 12])
    context = {"objects": [{"object_id": i, "semantic_name": "item"} for i in (7, 9, 12)]}
    for text in ("把其他的都改白", "What colour are the remaining ones?"):
        view = context.copy()
        project_focus(view, {}, d, text)
        assert view == {**context, "except_focus": {"excluded_counts": {"item": 2}}}
    d.last_entity_ids = [9, 27]  # a stale set does not grant a partial selection
    view = context.copy()
    project_focus(view, {}, d, "the others")
    assert view == context
    d.last_entity_ids = [12]
    project_focus(view, {"dialogue_ref_set": ["item"]}, d, "Delete them")
    assert view["focused_member_counts"] == {"item": 1}
    assert "except_focus" not in view


@pytest.mark.parametrize("kind", ["scene_edit", "scene_query"])
def test_fusion_focus_does_not_pass_through_text_or_select_a_kind_before_u(kind, monkeypatch):
    from robot_agent_brain.pipeline import BrainPipeline
    from robot_agent_brain.session.dialogue_state import DialogueState
    from test_semantic_provenance_repairs import mixed_scene
    import json

    p, _ = provider()
    pipeline = BrainPipeline(p, None, aliases={"苹果":"apple", "香蕉":"banana"})
    focus = DialogueState(last_entity_ids=[1,2,3])
    words = "把这些苹果移到香蕉右边" if kind == "scene_edit" else "这些苹果在香蕉右边吗"
    def forbidden(*args, **kwargs):
        pytest.fail("a typed role must not be encoded into dialogue text")
    monkeypatch.setattr(DialogueState, "legacy_annotation", forbidden)

    class Captured(Exception):
        pass

    def capture(request):
        assert request.instruction == words
        payload = json.loads(p.build_understanding_request(request).user_content)
        assert payload["instruction"] == words
        ctx = payload["scene_context"]
        assert "dialogue_annotation" not in ctx
        assert ctx["focus_markers"] == {"dialogue_ref_set": ["apple", "banana"]}
        assert ctx["focused_member_counts"] == {"apple": 2, "banana": 1}
        raise Captured()
    monkeypatch.setattr(p, "understand_turn", capture)
    with pytest.raises(Captured):
        pipeline.understand_turn(words, dialogue=focus, scene=mixed_scene(), step_kind=kind)


def test_only_the_selected_role_is_bound_to_the_subset_of_a_heterogeneous_focus():
    from types import SimpleNamespace
    from robot_agent_brain.session.dialogue_state import DialogueState
    from test_semantic_provenance_repairs import mixed_scene, TaskEntity

    scene = mixed_scene()
    state = DialogueState(last_entity_ids=[1, 2, 3])
    selected = TaskEntity(entity_id="s", semantic_name="apple", category="fruit",
                          dialogue_ref_set=True, all_available=True)
    target = TaskEntity(entity_id="d", semantic_name="banana", category="fruit")
    assert state.bindings(SimpleNamespace(entities=[selected,target]), scene) == {"s": [1, 3]}
    assert state.last_entity_ids == [1,2,3]
    state.last_entity_ids = [1, 29, 3]
    with pytest.raises(ValueError, match="dialogue_reference_missing"):
        state.reference_scope("move these apples", scene)


def test_single_conserves_the_whole_input_and_cannot_be_used_on_continuations():
    p, calls = provider({"single": True}, {"r": "1R"})
    text = "算了，把右边的工具放进盒子吧。"
    plan = p.decompose(TaskDecompositionRequest(instruction=text))
    assert len(plan.steps) == 1 and plan.steps[0].instruction == text
    assert len(calls) == 2
    for kw in ({}, {"split_only": True}, {"split_only": True, "allow_single": True, "page_limit": 2}):
        assert not Draft202012Validator(task_decomposition_wire_schema(**kw)).is_valid({"single": True})


def change():
    return dict(decision="revise_task",source_turn_id="turn",target_step_id="step-1",
        resolved_instruction="抓起最右边的记号笔",scope="failed_step",
        amendments=[
            dict(subject_role="source",field="selection",value=dict(relation="rightmost",reference=None),
                 evidence={"source": "current_user_text", "text": "最右边"}),
            dict(subject_role="operation",field="operation",value="grasp",
                 evidence={"source": "current_user_text", "text": "抓起"})])


def test_edited_action_compares_the_manipulated_role_in_both_directions():
    data = change()
    FusionRevision.model_validate(data)
    raw = task().model_dump(mode="json")
    body = raw["task_intent"]
    body["entities"] = body["entities"][:1]
    body["operations"] = [{"operation_id": "op-1", "task_type": "grasp", "target": "e1"}]
    body["spatial_relations"] = [{"subject":"e1","scope":"selection","relation":"rightmost"}]
    grasped = BrainTurn.model_validate(raw)
    assert StepFields(grasped).role_of("e1") == "target"
    assert StepFields(task()).subjects_for("target", changed_action=True) == {"e1"}
    assert not StepFields(task()).subjects_for("target")
    assert not StepFields(grasped).subjects_for("destination")
    validate_reinterpreted_step(grasped, {"accepted_amendments":data["amendments"]})
    for wrong in ("destination", "reference"):
        data["amendments"][0]["subject_role"] = wrong
        with pytest.raises(ValueError,match="condition_lost:selection"):
            validate_reinterpreted_step(grasped, {"accepted_amendments":data["amendments"]})


@pytest.mark.parametrize("index,wrong", [
    (0,{"value":{"relation":"left_of","reference":None}}),
    (0,{"value":{"relation":"highest","reference":"shelf"}}),
    (1,{"field":"goal","value":"anything"}),
    (1,{"field":"operation","value":"anything"})])
def test_amendment_uses_the_same_predicate_arity_and_operations_as_u(index,wrong):
    raw=change()
    raw["amendments"][index].update(wrong)
    with pytest.raises(ValidationError):
        FusionRevision.model_validate(raw)
    assert not Draft202012Validator(failure_context_wire_schema(fusion=True)).is_valid(raw)


def test_answer_retains_original_language_and_typed_selection_separately():
    original=task()
    answer=answer_selection(pending(original),"右边的",**SCENE)
    assert answer.resolved_instruction==original.instruction
    assert answer.amendments[0].value["relation"]=="rightmost"


def test_middle_uses_candidates_not_the_origin_and_preserves_ties():
    from test_transfer_category import fixture
    scene,_ = fixture()
    candidates=[o for o in scene.objects if o.object_id_in_scene in {7,8,13}]
    assert len(candidates)==3
    for o,x in zip(candidates,[.4,.2,.6]):
        c=next(c for c in o.components if c.component_type=="Transform")
        c.properties["position"]=[x,.1,.7]
    pred=ResolvedSelectionRelation(relation="middle",reference_object_id=None)
    resolver=SceneRelationResolver()
    assert resolver.resolve(candidates,[pred],scene)==candidates[:1]
    assert resolver.resolve(candidates[1:],[pred],scene)==candidates[1:]


def test_missing_colour_is_reissued_by_u_not_invented_after_model_output():
    wrong,correct=creation(),creation(color="blue")
    wrong["se"]["o"][0]["t"]["cl"]=None
    p,calls=provider(deepcopy(wrong),correct)
    result=p.understand_turn(TaskUnderstandingRequest(instruction="Add a blue banana",
        asset_catalog=known(),route_hint="scene_edit"))
    assert len(calls)==2 and p.calls[-1]["retry_reason"]=="task_understanding_attribute_unbound"
    assert json.loads(calls[1]["messages"][-1]["content"])["previous_output"]==wrong
    assert result.scene_edit.entities[0].color=="blue"


def test_creation_owns_its_asset_and_does_not_receive_foreign_examples():
    stage=grammar("Create three mugs","scene_edit")
    assert "model:4" not in stage.prompt and "pick_and_place" not in stage.prompt
    d=stage.schema["$defs"]
    assert "ch" not in d["SceneEditWire"]["properties"]
    assert "ak" not in d["TaskEntityWire"]["properties"]
    assert "ak" in d["NewRole"]["required"]
    assert not {"n", "c", "tg"}.intersection(d["NewRole"]["properties"])
    assert "mug@model:14" in d["NewRole"]["properties"]["ak"]["enum"]
    for op in d["SceneEditIntent"]["anyOf"]:
        creates=op["properties"]["op"].get("const") in {"add","replace"}
        assert "ak" not in op["properties"]
        assert ("#/$defs/NewRole" in str(op)) == creates
    assert all("p" not in op["properties"] for op in d["SceneEditIntent"]["anyOf"]
               if op["properties"]["op"].get("const")=="add")
    raw=creation(3,name="mug",key="model:14")
    canonical=decode_output("scene_edit",stage.schema,raw,True)["scene_edit"]
    assert canonical["asset_choices"] == [{"entity_id": canonical["operations"][0]["target"], "asset_key": "model:14"}]


def test_pending_and_completed_context_only_describe_available_transitions():
    pending = {"remaining":["Move the blue box into the cabinet."], "state":"planned_only"}
    done = {"state":"completed", "completed_domain":"scene_edit"}
    agent, calls = provider(
        {"intent":"append","instruction":"Move the small box there too."},
        {"intent":"follow_up","instruction":"Move only the small box there."})
    assert agent.resolve_follow_up("The small one too.", pending).intent == "append"
    assert agent.resolve_follow_up("The small one too.", done).intent == "follow_up"
    pending_rules, done_rules = [q["messages"][0]["content"] for q in calls]
    assert "follow_up" not in pending_rules and "append" in pending_rules
    assert "follow_up" in done_rules and "append" not in done_rules


def test_asset_choice_cannot_be_refiltered_with_incidental_descriptors():
    stage = grammar("Create an empty blue mug", "scene_edit")
    raw = creation(1, name="mug", key="model:14", color="blue")
    check = Draft202012Validator(stage.schema)
    check.validate(raw)
    assert "tg" in stage.schema["$defs"]["TaskEntityWire"]["properties"]
    raw["se"]["o"][0]["t"]["tg"] = ["empty"]
    assert not check.is_valid(raw)


def test_offset_cannot_be_misidentified_as_travel_or_carry_invented_units():
    command="拿起物品并放在盒子前方五厘米处"
    stage=grammar(command,"robot_task")
    raw={"v":VERSION,"s":"accepted","k":"robot_task","e":[
        {"id":"s","n":"thing","c":"object","al":["物品"],"ct":1},
        {"id":"d","n":"box","c":"container","al":["盒子"],"ct":1}],
        "o":[{"op":"pick_and_place","sr":"s","ds":"d","pt":{"ki":"relative_object",
              "rl":"front_of","of":{"me":"五厘米","bs":"unspecified"}},"dp":[]}]}
    canonical=decode_output("robot_task",stage.schema,raw,True)
    landing = canonical["operations"][0]["placement_target"]["offset"]
    assert landing["basis"] == "reference_boundary" and landing["basis_source"] == "product_default"
    offset=canonical["operations"][0]["placement_target"]["offset"]["measurement"]
    assert offset==dict(operation_id="op-1",field="placement_offset",clause="五厘米",
                        phrase="五厘米",value=5,unit="cm")
    check=Draft202012Validator(stage.schema)
    for bad in ("5cm","五毫米",{"qp":"五厘米","fd":"distance_m"}):
        invalid=deepcopy(raw)
        invalid["o"][0]["pt"]["of"]["me"]=bad
        assert not check.is_valid(invalid)


def test_each_landing_owns_its_quoted_length_and_basis_in_the_same_turn():
    text = "把笔放到书左侧，间隔三厘米；把尺子放到书右侧，中心距二十五厘米"
    raw = {"v": VERSION, "s": "accepted", "k": "robot_task", "e": [
        {"id": key, "n": name, "c": "object", "al": [alias], "ct": 1}
        for key, name, alias in [("a", "pen", "笔"), ("b", "book", "书"), ("c", "ruler", "尺子")]],
        "o": [dict(op="pick_and_place", sr=key, ds="b", dp=[],
                   pt={"ki": "relative_object", "rl": relation, "of": {"me": length, "bs": basis}})
              for key, relation, length, basis in [
                  ("a", "left_of", "三厘米", "edge_to_edge"),
                  ("c", "right_of", "二十五厘米", "center_to_center")]]}
    p, calls = provider(raw)
    accepted = p.understand_turn(TaskUnderstandingRequest(instruction=text, route_hint="robot_task"))
    assert len(calls) == 1
    a, b = [op.placement_target.offset for op in accepted.task_intent.operations]
    assert (a.measurement.metres, a.basis, a.measurement.operation_id) == (0.03, "edge_to_edge", "op-1")
    assert (b.measurement.metres, b.basis, b.measurement.operation_id) == (0.25, "center_to_center", "op-2")
    # Neither slot can trust a new measurement invented by the model.
    raw["o"][1]["pt"]["of"]["me"] = "二十六厘米"
    assert not Draft202012Validator(grammar(text, "robot_task").schema).is_valid(raw)


@pytest.mark.parametrize("route", ["scene_edit", "robot_task"])
def test_travel_distance_is_quoted_once_and_not_predicted_in_metres(route, monkeypatch):
    text = "Move the banana and the mug 35 mm to the right"
    stage = grammar(text, route)
    entities = [{"id": k, "n": v, "al": [v], "c": c, "ct": 1} for k, v, c in (
        ("a", "banana", "fruit"), ("b", "mug", "container"))]
    raw = {"v": VERSION, "s": "accepted", "k": route}
    body = raw.setdefault("se", {}) if route == "scene_edit" else raw
    ops = [{"op": "translate", "di": "right", "t": k, "me": "35 mm"}
           if route == "scene_edit" else {"op": "move", "md": "right", "t": k, "me": "35 mm", "dp": []}
           for k in ("a", "b")]
    if route == "scene_edit":
        for op,role in zip(ops,entities):
            op["t"] = {"by":"any", **{k:v for k,v in role.items() if k != "id"}}
        body.update(o=ops)
    else:
        body.update(e=entities, o=ops)
    check = Draft202012Validator(stage.schema)
    check.validate(raw)
    from robot_agent_brain.semantics import motion_evidence
    monkeypatch.setattr(motion_evidence, "_extract_motion_spans", lambda *a, **k: pytest.fail("second parse"))
    p, calls = provider(raw)
    result = p.understand_turn(TaskUnderstandingRequest(
        instruction=text, route_hint=route, asset_catalog=None if route == "robot_task" else known()))
    assert len(calls) == 1
    a, b = (result.scene_edit or result.task_intent).operations
    assert a.distance_m == b.distance_m == pytest.approx(.035)
    assert a.measurement.operation_id != b.measurement.operation_id
    for extra in ({"dm": .035}, {"dm": 35}, {"ms": "small"}, {"me": "35 m"}):
        original = ops[1]
        ops[1] = {**original, **extra}
        assert not check.is_valid(raw)
        ops[1] = original
    del ops[1]["me"]
    assert not check.is_valid(raw)


def test_selection_reference_is_a_local_symbol_not_a_search_of_scene_names():
    from robot_agent_brain.models.fusion_roles import _local_references
    raw = [{"id":"a","n":"fruit"},{"id":"b","n":"holder"}]
    assert _local_references(raw) == {"fruit":"a","holder":"b"}
    raw.extend([{"id":"c","n":"holder"},{"id":"fruit","n":"table"}])
    assert _local_references(raw) == {}


def test_variant_label_matches_anchor_without_exposing_a_scene_id():
    from robot_agent_brain.contracts.task_intent import TaskEntity
    from robot_agent_brain.semantics.recovery_selection import existing_anchor
    receiver = TaskEntity(entity_id="receiver", semantic_name="", aliases=["box_1","box_2"],category="container")
    value={"relation":"nearest","reference":"盒子"}
    assert existing_anchor(value,"离盒子最近的",[receiver],{"盒子":"box_2"})=="receiver"
    assert existing_anchor(value,"离桌子最近的",[receiver],{"盒子":"box_2"}) is None
