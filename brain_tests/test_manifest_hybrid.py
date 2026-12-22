"""Hybrid C+D uses one typed ledger for short and multi-step confirmations."""

from dataclasses import replace
from types import SimpleNamespace as Obj

import pytest
from robot_agent_brain.context_v3.binding import authorize
from robot_agent_brain.context_v3.contracts import Pointer
from robot_agent_brain.context_v3.manifest.diff import compile_plan, decode
from robot_agent_brain.context_v3.manifest.protocol import validate, wire
from robot_agent_brain.context_v3.manifest.reader import _correct_schema, _parse
from robot_agent_brain.context_v3.manifest.view import _proposal
from robot_agent_brain.context_v3.manifest_safety import check_confirmation, check_step
from robot_agent_brain.models.fusion_roles import parse_turn
from robot_agent_brain.web.protocol import digest
from test_manifest_diff import old, scene


def ptr(oid, kind):
    return Pointer(ids=(oid,), scene_id=20, owner="owner", kinds=(kind,))


@pytest.mark.parametrize("kind, noun, accepted", [
    ("drawer", "dialogue_focus", True), ("microwave", "it", True),
    ("cup", "it", False), (None, "it", False), ("cabinet", "handle", False),
])
def test_mechanism_pronoun_uses_only_single_authorized_subject(kind, noun, accepted):
    from test_manifest_sequence import session, object_, SceneConfig, provider, BrainPipeline
    from test_fusion_evidence import known, CatalogAsset
    from robot_agent_brain.models.fusion_roles import VERSION
    from robot_agent_brain.context_v3.manifest.view import present
    import json

    text = "Close it."
    client, requests = provider({
        "v":VERSION, "s":"accepted", "k":"robot_task",
        "e":[{"id":"a", "n":noun, "c":"object", "al":["it"], "ct":1}],
        "o":[{"op":"close", "t":"a", "dp":[]}],
    })
    s = session(SceneConfig(scene_schema_version=1, scene_id=14, scene_version=1,
                scene_name="test", objects=[object_(5, kind or "cup", "object")]))
    roles = {"target": present(s, "A", [5])} if kind else {}
    pipe = BrainPipeline(client, None, context_mode="v3.1")
    pipe.asset_catalog = known().model_copy(update={"models": (
        CatalogAsset(asset_key="model:5", name=kind or "cup", selectable_for_add=True),
    )})
    turn = pipe.understand_turn(text, scene=s.scene, step_kind="robot_task", resolved_roles=roles)
    assert json.loads(requests[0]["messages"][1]["content"]) == {
        "instruction": text, "step_references": {"target":"bound"} if kind else {},
    }
    assert turn.status == ("accepted" if accepted else "clarification_required")
    if accepted:
        assert turn.task_intent.entities[0].semantic_name == kind


def test_confirmed_grip_and_recent_focus_share_identity_only_for_same_instance():
    from test_manifest_sequence import make, session, object_, SceneConfig

    session_state = session(SceneConfig(
        scene_schema_version=1, scene_id=14, scene_version=1, scene_name="test",
        objects=[object_(5, "cup", "object"), object_(6, "cup", "object")],
    ))
    session_state.holding_object = 5
    for oid in (5, 6):
        session_state.dialogue.last_entity_ids = [oid]
        _, view = make(["Put it down."], before=session_state)
        hand = view.memory["confirmed_hands"]["single"]
        assert (view.memory["previous_focus"] == hand) is (oid == 5)
        assert view.pointers[hand].hand == "single"


@pytest.mark.parametrize("anchor, new, valid", [
    ("apple","banana",True), ("apple","apple",False), ("banana","cup",False),
])
def test_generic_existing_participant_cannot_become_new_instance(anchor,new,valid):
    from test_component_runtime import entity_
    from test_context_v3_safety_audit import session
    from robot_agent_brain.context_v3.projection import present
    from robot_agent_brain.contracts.turn import BrainTurn
    from robot_agent_brain.grounding.scene_grounder import SceneGrounder
    s = session()
    ref = present(s, "A", [11])
    turn = BrainTurn.model_validate(dict(
        status="accepted",instruction="Add relative to it",turn_kind="scene_edit",
        scene_edit={"entities":[entity_(new),entity_(anchor).model_copy(update={"entity_id":"landmark"})],
                    "operations":[{"operation":"add","target":new,"reference":"landmark","relation":"left_of"}]}))
    def resolve():
        return authorize(turn, {"target":ref}, s.scene, grounder=SceneGrounder(), scoped=True)
    if valid:
        assert [e.scene_object_ids for e in resolve().scene_edit.entities] == [[],[11]]
    else:
        with pytest.raises(ValueError,match="context_creation_target_invalid"):
            resolve()


def test_table_reference_uses_registered_table_role_and_refuses_two():
    from test_component_runtime import object_, SceneConfig
    from robot_agent_brain.grounding.scene_reference_resolver import SceneReferenceResolver
    from robot_agent_brain.errors import BrainError

    objects = [object_(i, f"surface_{i}", "surface", metadata_ref=f"$LIBRARY_SERVER/{i}")
               for i in (3, 9)]
    for item in objects:
        item.components[-1].properties["type"] = "model"
    world = SceneConfig(scene_schema_version=1, scene_id=2, scene_version=1,
                        scene_name="workcell", objects=objects)
    tables = {"$LIBRARY_SERVER/9"}
    assets = Obj(resolve=lambda ref, kind: Obj(semantic_name="surface", is_table=ref in tables))
    resolver = SceneReferenceResolver(assets=assets, table_metadata_ref="$LIBRARY_SERVER/7")
    assert resolver.resolve("table", scene=world).object_id == 9
    tables.add("$LIBRARY_SERVER/3")
    with pytest.raises(BrainError, match="scene_reference_ambiguous"):
        resolver.resolve("table", scene=world)


def test_history_exclusion_does_not_invent_a_second_predicate():
    from robot_agent_brain.context_v3.manifest.reader import _standalone_clause
    from robot_agent_brain.context_v3.manifest.protocol import Item, Manifest

    quote = "把其余的杯子改成绿色"
    step = Item("n1", quote, "把除刚才那个以外的其余杯子改成绿色", refs={"exclude":"r1"})
    result = _standalone_clause(Obj(current=quote), Manifest("follow_up",(step,)))
    assert result.steps == (replace(step, instruction=quote),)
    explicit = "把其余的杯子改成绿色，除了红色的"
    plan = Manifest("follow_up",(replace(step, quote=explicit, instruction=explicit),))
    assert _standalone_clause(Obj(current=explicit), plan) is plan


def test_only_unambiguous_typed_receiver_can_reuse_a_lone_transfer_grant():
    from robot_agent_brain.context_v3.binding import _robot_endpoints
    transfer = Obj(source="a", destination="b")
    frame = Obj(robot=True, relations=[], operations=[
        Obj(task_type="open", target="b", source=None),transfer],
        entities=[Obj(entity_id="a",semantic_name="tool"),Obj(entity_id="b",semantic_name="case")])
    grant = {"source":ptr(9, "case")}
    assert _robot_endpoints(frame, grant) == {"destination":grant["source"]}
    frame.entities[0].semantic_name = "case"
    assert _robot_endpoints(frame, grant) is grant
    frame.entities[0].semantic_name = "it"
    assert _robot_endpoints(frame, grant) is grant


@pytest.mark.parametrize("receiver", ["target", "destination"])
def test_implicit_pour_source_keeps_confirmed_vessel_and_hand(receiver):
    import json
    from test_manifest_sequence import session, object_, SceneConfig, provider, BrainPipeline
    from test_fusion_evidence import known, CatalogAsset
    from robot_agent_brain.models.fusion_roles import VERSION

    client, requests = provider({
        "v": VERSION, "s": "accepted", "k": "robot_task",
        "e": [{"id":"a","n":"dialogue_focus","c":"object","al":["source"],"ct":1},
              {"id":"b","n":"bowl","c":"container","al":["bowl"],"ct":1}],
        "o": [{"op":"pour_water","sr":"a","ds":"b","dp":[]}],
    })
    objects = [(5,"jug"), (6,"bowl")]
    s = session(SceneConfig(scene_schema_version=1, scene_id=20, scene_version=1,
                scene_name="test", objects=[object_(i,n,"object") for i,n in objects]))
    pipe = BrainPipeline(client, None, context_mode="v3.1")
    pipe.asset_catalog = known().model_copy(update={"models":tuple(
        CatalogAsset(asset_key=f"model:{i}",name=n,selectable_for_add=True) for i,n in objects)})
    refs = {"source":replace(ptr(5,"jug"),hand="arm2"), receiver:ptr(6,"bowl")}
    turn = pipe.understand_turn("Pour into the bowl.", scene=s.scene,
                                step_kind="robot_task", resolved_roles=refs)
    sent = json.loads(requests[0]["messages"][1]["content"])
    assert sent == {"instruction":"Pour into the bowl.", "step_references":{"source":"bound",receiver:"bound"}}
    assert "倒出容器" in requests[0]["messages"][0]["content"]
    assert turn.status == "accepted"
    assert [(e.semantic_name,e.scene_object_ids) for e in turn.task_intent.entities] == [
        ("jug",[5]), ("bowl",[6])]
    assert "a" in turn.held_roles


def test_robot_transfer_endpoints_preserve_the_held_source_and_receiver():
    from robot_agent_brain.context_v3.binding import _robot_endpoints

    src = replace(ptr(3, "bottle"), hand="arm2")
    out = ptr(5, "cup")
    frame = Obj(robot=True, operations=[Obj(source="a", destination="b", target=None)])
    grants = {"source":src, "target":out}
    assert _robot_endpoints(frame, grants) == {"source":src, "destination":out}
    overlap = {"source":src, "target":src}
    assert _robot_endpoints(frame, overlap) is overlap
    frame.operations.append(Obj(target="other"))
    assert _robot_endpoints(frame, grants) is grants


def test_transfer_pair_has_two_distinct_ends_in_edit_wire():
    from test_component_runtime import entity_, object_
    from test_context_v3_safety_audit import session
    from robot_agent_brain.context_v3.projection import present
    from robot_agent_brain.contracts.turn import BrainTurn
    from robot_agent_brain.grounding.scene_grounder import SceneGrounder

    s = session()
    s.scene.objects.append(object_(16, "banana", position=(0.2,0,0)))
    turn = BrainTurn.model_validate(dict(
        status="accepted", instruction="move", turn_kind="scene_edit",
        scene_edit={"entities":[entity_("apple"),entity_("banana")],
                    "operations":[{"operation":"move_relative","target":"apple",
                        "placement_goal":{"reference":"banana","relation":"left_of"}}]}))
    def bind(a,b):
        return authorize(turn, {"source":present(s, "A", [a]),"target":present(s, "A", [b])},
                         s.scene, grounder=SceneGrounder(), scoped=True)
    assert [e.scene_object_ids for e in bind(11,16).scene_edit.entities] == [[11],[16]]
    with pytest.raises(ValueError):
        bind(16,11)


def test_one_noun_direction_filter_keeps_required_binary_landmarks():
    from robot_agent_brain.models.fusion_roles import selection_filters
    from robot_agent_brain.models.edit_roles import separate_unary_directions

    filters = selection_filters()
    separate_unary_directions({"TaskEntityWire":{"properties":{"by":filters}}})
    by = {key:item for item in filters["items"]["anyOf"]
          for key in item["properties"]["rl"]["enum"]}
    assert "rf" not in by["left"]["properties"]
    assert "rf" in by["left_of"]["required"]
    assert "rf" in by["left_of"]["properties"]


def test_size_alias_is_licensed_by_both_label_and_asset_name():
    from test_fusion_evidence import known, CatalogAsset
    from robot_agent_brain.semantics.noun_index import reference_vocabulary
    catalog = known().model_copy(update={"models":tuple(
        CatalogAsset(asset_key=f"model:{i}", name=name, display_name_chinese=label)
        for i,(name,label) in enumerate([
            ("box_medium","中盒子"),("box_small","小盒子"),("portrait","小画")],1)
    )})
    _,terms = reference_vocabulary(catalog)
    assert terms["中号盒子"] == {"box_medium"}
    assert terms["小号的盒子"] == {"box_small"}
    assert "小号画" not in terms


def test_standalone_citation_preserves_original_language_not_paraphrased_variant():
    from robot_agent_brain.context_v3.manifest.reader import _standalone_clause
    from test_manifest_sequence import make

    text = "How many tools are there?"
    _, view = make([text])
    proposal = decode({"intent": "new_task", "steps": [
        {"id": "n1", "quote": text, "instruction": "Count the drills."}
    ]}, view)
    assert _standalone_clause(view, proposal).steps[0].instruction == text
    contextual = replace(view, pointers={"r1":ptr(8, "drill")})
    assert _standalone_clause(contextual, proposal) is proposal


def test_live_task_progress_has_distinct_wire_name_but_same_ledger_result():
    view = scene("Is the job finished?", rows=[])
    archive = {"intent":"status"}
    live = {"intent":"task_progress"}
    schema = wire(view, typed_progress=True)
    assert decode(archive, view) == decode(live, view, schema=schema)
    with pytest.raises(ValueError):
        decode(archive, view, schema=schema)


def test_bound_subject_and_explicit_new_motion_are_both_required():
    def check(text, bound=True):
        check_step(quote=text, instruction="把它放进盒子", route="robot_task", has_subject=bound)
    check("改为放进盒子")
    check("算了，改成放进盒子。")
    with pytest.raises(ValueError):
        check("改成放进盒子", False)
    for bad in ["改成盒子", "改成绿色放进盒子", "不要放进盒子", "改为放进盒子吗？"]:
        with pytest.raises(ValueError):
            check(bad)


def test_mixed_robot_focus_binds_only_confirmed_unfiltered_group():
    from test_context_v3_safety_audit import grasp
    from robot_agent_brain.context_v3.binding import resolve_placeholders
    from robot_agent_brain.contracts.task_intent import QuantityMode
    turn = grasp()
    focus = Pointer(ids=(1,2), scene_id=20, owner="owner", kinds=("cup","box"))
    subject = turn.task_intent.entities[0]
    subject.semantic_name = "dialogue_focus"
    for color,mode in [(None,QuantityMode.SINGLE),("red",QuantityMode.ALL)]:
        subject.color,subject.quantity_mode=color,mode
        with pytest.raises(ValueError, match="dialogue_reference_ambiguous"):
            resolve_placeholders(turn, {"source":focus})
    subject.color=None
    bound = resolve_placeholders(turn, {"source":focus})
    assert bound.task_intent.entities[0].scene_object_ids == [1,2]


@pytest.mark.parametrize("text", ["书架两旁各留一个空位", "桌面两边各加一件工具", "one at each side"])
def test_paired_regions_allow_the_model_to_express_both_sides(text):
    from robot_agent_brain.models.literal_evidence import ClauseLiterals
    assert ClauseLiterals(text).placement == (True, False, False)


@pytest.mark.parametrize("name", ["banana", "apple"])
def test_one_creation_pool_requires_independent_disjoint_bindings(name):
    from test_component_runtime import entity_, object_
    from test_context_v3_safety_audit import session
    from robot_agent_brain.context_v3.projection import present
    from robot_agent_brain.contracts.turn import BrainTurn
    from robot_agent_brain.grounding.scene_grounder import SceneGrounder

    s = session()
    s.scene.objects.append(object_(16,"banana",position=(0.2,0,0)))
    ref = present(s, "A", [11,16])
    turn = BrainTurn.model_validate(dict(
        status="accepted",instruction="Move the first one",turn_kind="scene_edit",
        scene_edit={"entities":[entity_("apple"),entity_(name).model_copy(update={"entity_id":"anchor"})],
                    "operations":[{"operation":"move_relative","target":"apple",
                                   "placement_goal":{"reference":"anchor","relation":"left_of"}}]}))
    def resolve():
        return authorize(turn, {"target":ref,"reference":ref}, s.scene,
                         grounder=SceneGrounder(), scoped=True)
    if name=="apple":
        with pytest.raises(ValueError,match="context_reference_role_conflict"):
            resolve()
    else:
        assert [e.scene_object_ids for e in resolve().scene_edit.entities] == [[11],[16]]


@pytest.mark.parametrize("grants", [
    {}, {"target": "r2", "exclude": "r1"}, {"target": "r1", "exclude": "r1"},
    {"target": "r1", "reference": "r2"},
])
def test_complement_repair_rejects_positive_members_even_with_multiple_handles(grants):
    text = "Make the remaining cups blue."
    view = replace(scene(text, rows=[]), pointers={"r1":ptr(1, "cup"), "r2":ptr(2, "cup")})
    item = {"id":"n1","quote":text, **({"refs":grants} if grants else {})}
    raw = {"intent":"follow_up" if grants else "new_task","steps":[item]}
    with pytest.raises(ValueError, match="context_reference_(required|polarity)") as err:
        decode(raw, view)
    schema = wire(view)
    _correct_schema(schema, view, str(err.value), raw)
    item["refs"] = {"target":"r2","exclude":"r1"}
    raw["intent"] = "follow_up"
    with pytest.raises(ValueError):
        validate(raw, schema)
    item["refs"] = {"exclude":"r1"}
    validate(raw, schema)
    validate({"intent":"clarify","question":"Which group?"}, schema)


@pytest.mark.parametrize("actor,anchor", [
    ("target","reference"), ("source","destination"),
    ("source","reference"), ("target","destination"), ("source","target"),
])
def test_cannot_inherit_both_focus_and_old_support_over_a_new_landmark(actor,anchor):
    text = "Move it behind the bowl."
    view = replace(scene(text, rows=[]), current_terms=(("bowl", ("bowl",)),),
                   pointers={"r1":ptr(1, "cup"), "r2":ptr(2, "table")})
    item = {"id":"n1","quote":text,"refs":{actor:"r1",anchor:"r2"}}
    raw = {"intent":"follow_up","steps":[item]}
    with pytest.raises(ValueError, match="context_reference_pair_conflict"):
        _parse(view, raw, wire(view), None, 0, 0)
    del item["refs"][anchor]
    assert _parse(view, raw, wire(view), None, 0, 0)[2]


@pytest.mark.parametrize("route", ["scene_edit", "scene_query"])
def test_granted_subject_is_not_hidden_by_the_only_explicit_noun(route):
    from robot_agent_brain.models.fusion_domains import constrain_entity_scope
    from robot_agent_brain.models.task_understanding import TaskUnderstandingRequest

    req = TaskUnderstandingRequest(
        instruction="Move it beside the box." if route == "scene_edit" else "Is it beside the box?",
        route_hint=route,
        step_references={"target":"bound","exclude":"bound"},
        step_members={"target":{"cup":1},"exclude":{"fork":1}},
        scene_context={"reference_names":{"names":{"box":["box"]}}},
    )
    noun = {"type":"string"}
    schema = {"$defs":{"TaskEntityWire":{"properties":{"n":noun}}}}
    constrain_entity_scope(schema, req, True)
    assert {"box","cup"} <= set(noun["enum"])
    assert "fork" not in noun["enum"]


@pytest.mark.parametrize("a,b,join", [
    ("加一个杯子", "和一根香蕉", True),
    ("Add a cup", " and two pens", True),
    ("加一个杯子", "然后抓起香蕉", False),
    ("Add a cup", " and delete two pens", False),
    ("加一个杯子", "和一件未知物体", False),
])
def test_coordinated_arguments_keep_full_source_only_with_one_action(a,b,join):
    from robot_agent_brain.context_v3.manifest.reader import _coordinated_clause

    view = scene(a+b, rows=[])
    catalog = Obj(models=[Obj(name="banana", aliases=["香蕉"]),Obj(name="pen", aliases=[])])
    plan = decode({"intent":"new_task","steps":[
        {"id":"n1","quote":a},{"id":"n2","quote":b.strip()}]}, view)
    result = _coordinated_clause(view, plan, catalog)
    if join:
        assert [s.instruction for s in result.steps] == [a+b]
        assert result.steps[0].span == (0, len(a+b))
    else:
        assert result == plan


@pytest.mark.parametrize("granted", [False, True])
def test_typed_complement_uses_the_ledger_not_attribute_words(granted):
    from test_fusion_router import provider
    from robot_agent_brain.models.task_understanding import TaskUnderstandingRequest

    model, _ = provider()
    req = TaskUnderstandingRequest(
        instruction=("Change the remaining mugs to red." if granted else
                     "Change the height of the mug, leave the other dimensions unchanged."),
        route_hint="scene_edit",
        step_references={"exclude": "bound_set"} if granted else {"target": "bound_set"},
        preserve_omissions=True,
    )
    roles = model.build_understanding_request(req).schema["$defs"]["TaskEntityWire"]
    branches = roles.get("anyOf", [roles])
    assert any("remaining" in branch["properties"].get("base", {}).get("enum", [])
               for branch in branches) == granted


def test_literal_private_alias_is_rejected_then_repaired_with_typed_scope():
    v = scene("Arrange them into columns", rows=[])
    schema = wire(v)
    item = {"id": "n1", "quote": v.current, "instruction": "arrange r1 into columns"}
    draft = {"intent": "new_task", "steps": [item]}
    with pytest.raises(ValueError, match="context_reference_in_instruction"):
        decode(draft, v)
    _correct_schema(schema, v, "context_reference_in_instruction", draft)
    with pytest.raises(ValueError):
        validate(draft, schema)
    step = {"id": "n1", "quote": v.current, "refs": {"members": "r2"}}
    validate({"intent": "follow_up", "steps": [step]}, schema)
    validate({"intent": "clarify", "question": "Which group?"}, schema)


def test_bound_landmark_does_not_change_the_subject_or_selector_vocabulary():
    from robot_agent_brain.models.edit_roles import restrict_existing_counts
    noun = {"properties": {"n": {"type": "string", "enum": ["mug"]}}}
    choice = {"$ref": "#/$defs/TaskEntityWire"}
    anchor = {"anyOf": [{"const": "table"}, choice]}
    rule = {"properties": {"rf": anchor}}
    defs = {"TaskEntityWire": noun, "PlacementGoal": {"anyOf": [rule]}}
    restrict_existing_counts(defs, Obj(pools=[]), {"reference": {"box": 1}})
    assert rule["properties"]["rf"]["anyOf"][1]["$ref"] == "#/$defs/BoundLandmark"
    assert defs["BoundLandmark"]["properties"]["n"]["enum"] == ["box"]
    assert noun["properties"]["n"]["enum"] == ["mug"]
    assert choice["$ref"] == "#/$defs/TaskEntityWire"


@pytest.mark.parametrize("quote,allowed", [
    ("把杯子挪到盘子旁边，让它们之间留点空隙", True),
    ("Move the cup beside the plate, with space between them.", True),
    ("把它们挪到盘子旁边", False),
    ("移动杯子，让它们靠近一些", False),
    ("Move the cup beside the plate, then delete them.", False),
    ("把杯子挪到盘子旁边，然后抓起它们", False),
    ("Move the cup beside the plate, then grab it.", False),
    ("把杯子放到水杯旁边，让它们留点空隙", False),
])
def test_plural_scope_never_implicitly_grants_a_historical_object(quote, allowed):
    terms = (("杯子", ("cup",)), ("水杯", ("cup",)), ("盘子", ("plate",)),
             ("cup", ("cup",)), ("plate", ("plate",)))
    v = replace(scene(quote, []), current_terms=terms)
    raw = {"intent": "new_task", "steps": [{"id": "n1", "quote": quote}]}
    if allowed:
        assert not decode(raw, v).steps[0].refs
        raw["steps"][0]["instruction"] = "grab the prior objects"
    with pytest.raises(ValueError, match="context_reference_required"):
        decode(raw, v)


def move():
    return parse_turn(
        {
            "protocol_version": "task_understanding.v3.1",
            "status": "accepted",
            "turn_kind": "scene_edit",
            "scene_edit": {
                "operations": [
                    {
                        "operation": "move_relative",
                        "target": "x",
                        "placement_goal": {
                            "reference": "table",
                            "relation": "on",
                            "region": "right_back",
                        },
                    }
                ],
                "entities": [
                    {
                        "semantic_name": "marker",
                        "count": 1,
                        "entity_id": "x",
                        "category": "object",
                    }
                ],
            },
        },
        "Move the marker to the back right corner of the table.",
        explicit_roles=True,
    )


@pytest.mark.parametrize("role", ["reference", "destination"])
def test_literal_support_is_checked_against_scene_identity(role):
    scene = Obj(objects=[Obj(object_id_in_scene=i) for i in (7, 22, 23)], scene_id=20)
    refs = {role: ptr(22, "table")}
    result = authorize(move(), refs, scene, scoped=True, primary_table_id=22)
    assert result.scene_edit.operations[0].reference == "table"
    assert [e.entity_id for e in result.scene_edit.entities] == ["x"]
    for incorrect in (23, None):
        with pytest.raises(ValueError, match="context_reference_conflict"):
            authorize(move(), refs, scene, scoped=True, primary_table_id=incorrect)
    with pytest.raises(ValueError, match="context_reference_stale"):
        authorize(
            move(), {role: ptr(21, "table")}, scene, scoped=True, primary_table_id=21
        )
    with pytest.raises(ValueError, match="context_reference_role_missing"):
        authorize(move(), refs, scene, scoped=False, primary_table_id=22)
    with pytest.raises(ValueError, match="context_reference_stale"):
        authorize(move(), refs, scene, scoped=True, original=True, primary_table_id=22)


def proposal(text):
    p = old("same", "mug", "box", 7)
    p.roles = {
        "source": ptr(7, "mug"),
        "focus": ptr(7, "mug"),
        "destination": ptr(17, "box"),
    }
    p.scene_digest = digest({"example": 31})
    v = scene(text, rows=[p])
    s = Obj(scene={"example": 31}, pipeline=Obj(asset_catalog=None))
    return replace(v, confirmable=_proposal(s, v.state, v.by_alias, {})), s


def test_already_inside_is_not_a_change_of_recipient():
    v, _ = proposal("Put it inside the bin instead.")
    raw = {
        "intent": "update",
        "steps": [
            {
                "id": "p1",
                "quote": v.current,
                "edit": {"destination": {"relation": "inside"}},
            }
        ],
    }
    with pytest.raises(ValueError, match="context_edit_no_delta"):
        _parse(v, raw, wire(v), None, 0, 0)
    with pytest.raises(ValueError, match="context_edit_no_delta"):
        compile_plan(v, decode(raw, v))
    raw["steps"][0]["edit"]["destination"]["name"] = "bin"
    plan, end, done = _parse(v, raw, wire(v), None, 0, 0)
    assert done and end == len(v.current)
    assert compile_plan(v, plan).edits["same"]["destination"] == {
        "name": "bin",
        "relation": "inside",
    }


@pytest.mark.parametrize("text,terms", [
    ("再把铅笔移到纸盒旁边。", (("铅笔", ("pencil",)), ("纸盒", ("box",)))),
    ("Move the pencil next to the box.", (("pencil", ("pencil",)), ("box", ("box",)))),
])
def test_unrelated_completed_turn_cannot_supply_either_operand_on_retry(text, terms):
    v = replace(scene(text, rows=[]), current_terms=terms,
                pointers={"r1": ptr(7, "pear"), "r2": ptr(17, "bowl")})
    row = {"id":"n1", "quote":text, "refs":{"source":"r1","destination":"r2"}}
    raw = {"intent":"follow_up", "steps":[row]}
    with pytest.raises(ValueError, match="context_unrelated_history"):
        _parse(v, raw, wire(v), None, 0, 0)
    schema = wire(v)
    _correct_schema(schema, v, "context_unrelated_history", raw)
    for ref in ({"source":"r1"}, {"destination":"r2"}):
        with pytest.raises(ValueError):
            validate({"intent":"follow_up","steps":[{**row,"refs":ref}]}, schema)
    validate({"intent":"new_task","steps":[{"id":"n1","quote":text}]}, schema)
    validate({"intent":"clarify","question":"Which pair?"}, schema)


@pytest.mark.parametrize("text", ["把铅笔和纸盒也放进去", "把它移到铅笔和纸盒中间"])
def test_new_pair_can_still_be_a_group_with_a_missing_role(text):
    v = replace(scene(text, rows=[]), current_terms=(("铅笔", ("pencil",)), ("纸盒", ("box",))),
                pointers={"r1": ptr(7, "shelf")})
    raw = {"intent":"follow_up","steps":[{"id":"n1","quote":text,"refs":{"destination":"r1"}}]}
    assert _parse(v, raw, wire(v), None, 0, 0)[2]


def test_new_operand_cannot_be_lost_to_two_frozen_references():
    v, _ = proposal("也把勺子放进去")
    v = replace(v, member_terms=(("勺子", ("spoon",)),), pointers={"r1": ptr(7, "mug")})
    row = {
        "id": "n1",
        "quote": v.current,
        "refs": {"source": "r1", "destination": "p1.destination"},
    }
    answer = {"intent": "update", "steps": [{"id": "p1"}, row]}
    with pytest.raises(ValueError, match="context_reference_pair_conflict"):
        _parse(v, answer, wire(v), None, 0, 0)
    second = wire(v)
    _correct_schema(second, v, "context_reference_pair_conflict", answer)
    with pytest.raises(ValueError):
        validate(answer, second)
    # A model decision is still required. The reader cannot drop a reference.
    assert len(row["refs"]) == 2
    row["refs"] = {"destination": "p1.destination"}
    parsed, _, done = _parse(v, answer, second, None, 0, 0)
    assert done and parsed.steps[-1].refs == row["refs"]


def test_two_omitted_roles_and_ambiguous_alias_are_not_overruled():
    for terms in [(), (("cup", ("mug", "cup")),)]:
        v, _ = proposal("Use that cup there too.")
        v = replace(v, member_terms=terms)
        refs = {"source": "p1.source", "destination": "p1.destination"}
        data = {
            "intent": "update",
            "steps": [{"id": "p1"}, {"id": "n1", "quote": v.current, "refs": refs}],
        }
        manifest, _, done = _parse(v, data, wire(v), None, 0, 0)
        assert done and manifest.steps[1].refs == refs


@pytest.mark.parametrize(
    "quote,expanded,retained",
    [
        ("Take the spoon there too", "Put the spoon in the box", "destination"),
        ("Move it to the shelf too", "Move the mug to the shelf", "source"),
    ],
)
def test_retry_cannot_reuse_a_contradicted_operand(quote, expanded, retained):
    v, _ = proposal(quote)
    v = replace(
        v,
        member_terms=(("spoon", ("spoon",)), ("shelf", ("shelf",))),
        prior_terms=(("mug", ("mug",)), ("box", ("box",))),
        pointers={"r1": ptr(7, "mug"), "r2": ptr(17, "box")},
    )
    pair = {"source": "r1", "destination": "r2"}
    row = {"id": "n1", "quote": quote, "instruction": expanded, "refs": dict(pair)}
    raw = {"intent": "update", "steps": [{"id": "p1"}, row]}
    schema = wire(v)
    _correct_schema(schema, v, "context_reference_pair_conflict", raw)
    for role, ref in pair.items():
        row["refs"] = {role: ref}
        if role == retained:
            validate(raw, schema)
        else:
            with pytest.raises(ValueError):
                validate(raw, schema)
    # Optional reference stays optional. A new order and a question remain legal.
    del row["refs"]
    validate(raw, schema)
    validate({"intent": "clarify", "question": "Which one?"}, schema)


def test_private_handle_repair_still_respects_exclusion():
    v = replace(
        scene("Paint the other one red.", rows=[]), pointers={"r1": ptr(7, "mug")}
    )
    s = wire(v)
    _correct_schema(
        s,
        v,
        "context_private_reference_in_question",
        {"intent": "clarify", "question": "Is it r1?"},
    )
    row = {"id": "n1", "quote": v.current, "refs": {"target": "r1"}}
    raw = {"intent": "follow_up", "steps": [row]}
    with pytest.raises(ValueError):
        validate(raw, s)
    row["refs"] = {"exclude": "r1"}
    validate(raw, s)
    validate({"intent": "clarify", "question": "Which other cup?"}, s)


def test_name_repair_requires_citation_without_forcing_replacement():
    v, _ = proposal("换右侧的马克杯")
    v = replace(v, member_terms=(("马克杯", ("mug",)),))
    fields = {"selection": "rightmost", "name": "mug"}
    data = {
        "intent": "update",
        "steps": [{"id": "p1", "edit": {"source": fields}, "quote": v.current}],
    }
    schema = wire(v)
    with pytest.raises(ValueError, match="context_field_evidence_missing"):
        _parse(v, data, schema, None, 0, 0)
    _correct_schema(schema, v, "context_field_evidence_missing:source.name", data)
    with pytest.raises(ValueError):
        validate(data, schema)
    fields.pop("name")
    validate(data, schema)
    fields["name"] = "马克杯"
    validate(data, schema)


def test_clarification_cannot_publish_a_private_capability():
    v, _ = proposal("Pick the other cup")
    v = replace(v, pointers={"r2": ptr(7, "mug")})
    raw = {"intent": "clarify", "question": "Do you mean r2?"}
    with pytest.raises(ValueError, match="context_private_reference_in_question"):
        _parse(v, raw, wire(v), None, 0, 0)
    public = replace(v, current="Locate the bin marked r2")
    assert _parse(public, raw, wire(public), None, 0, 0)[0].intent == "clarify"
    raw["question"] = "Which of the cups should I pick?"
    assert _parse(v, raw, wire(v), None, 0, 0)[0].question == raw["question"]


def test_change_of_kind_does_not_grant_an_unmentioned_extremum():
    v, _ = proposal("Switch to the plate")
    delta = {"name": "plate", "selection": "nearest"}
    data = {
        "intent": "update",
        "steps": [{"id": "p1", "edit": {"source": delta}, "quote": v.current}],
    }
    s = wire(v)
    with pytest.raises(
        ValueError, match="context_field_evidence_missing:source.selection"
    ) as caught:
        _parse(v, data, s, None, 0, 0)
    _correct_schema(s, v, str(caught.value), data)
    with pytest.raises(ValueError):
        validate(data, s)
    assert delta.pop("selection") == "nearest"
    validate(data, s)
    v = replace(v, current="Switch to the leftmost plate")
    data["steps"][0]["quote"] = v.current
    delta["selection"] = "leftmost"
    assert _parse(v, data, wire(v), None, 0, 0)[0].steps[0].edit["source"] == delta


def test_real_revision_in_another_step_cannot_hide_an_empty_edit():
    v = scene("第二个目标改成手提箱，第一个放里面")
    raw = {
        "intent": "update",
        "steps": [
            {
                "id": "p1",
                "edit": {"destination": {"relation": "inside"}},
                "quote": v.current,
            },
            {
                "id": "p2",
                "edit": {"destination": {"name": "手提箱"}},
                "quote": v.current,
            },
        ],
    }
    with pytest.raises(ValueError, match="context_edit_no_delta"):
        _parse(v, raw, wire(v), None, 0, 0)


@pytest.mark.parametrize(
    "message", ["照旧", "按原计划", "Continue.", "Use the same one."]
)
def test_confirm_is_a_short_serialization_of_the_unexecuted_plan(message):
    v, _ = proposal(message)
    assert v.confirmable == "p1"
    m, _, done = _parse(v, {"intent": "confirm"}, wire(v), None, 0, 0)
    assert done and m.confirmation
    program = compile_plan(v, m)
    assert program.revision.order == ["same"]
    assert program.revision.changed == {}
    assert program.actions[0].bindings == {"x": [7], "y": [17]}
    with pytest.raises(ValueError):
        decode({"intent": "confirm", "steps": [{"id": "p1"}]}, v)
    for other in [
        replace(v, confirmable=None),
        replace(v, blocked="unknown"),
        replace(v, fresh=True),
    ]:
        with pytest.raises(ValueError):
            decode({"intent": "confirm"}, other)
        with pytest.raises(ValueError):
            compile_plan(other, m)


@pytest.mark.parametrize(
    "message",
    [
        "Don't continue",
        "换一个",
        "拿两个",
        "还是之前那个吗？",
        "按原计划删除它",
        "再抓起刚才那个",
        "把之前那个往前挪10厘米",
        "Repeat the previous one?",
    ],
)
def test_no_confirmation_can_smuggle_a_different_action(message):
    v, _ = proposal(message)
    with pytest.raises(ValueError):
        _parse(v, {"intent": "confirm"}, wire(v), None, 0, 0)


def test_unavailable_proposal_not_exposed():
    v, s = proposal("Continue")
    assert _proposal(s, v.state, v.by_alias, {"pending_question": {}}) is None
    s.scene = {"example": 32}
    assert _proposal(s, v.state, v.by_alias, {}) is None
    s.scene = {"example": 31}
    v.pending[0].bindings["x"] = [8]
    assert _proposal(s, v.state, v.by_alias, {}) is None
    v.pending[0].bindings["x"] = [7]
    v.pending[0].unresolved = "destination"
    assert _proposal(s, v.state, v.by_alias, {}) is None
    v.pending[0].unresolved = None
    v.state.state = "completed"
    assert _proposal(s, v.state, v.by_alias, {}) is None


def test_cancellation_and_fresh_action_need_separate_evidence():
    v = scene("Cancel this plan and count the bottles.")
    s = wire(v)
    _correct_schema(s, v, "context_cancel_scope_invalid", {"intent": "cancel"})
    complete = {
        "intent": "new_task",
        "quote": v.current,
        "steps": [{"id": "n1", "quote": "count the bottles."}],
    }
    validate(complete, s)
    m, _, done = _parse(v, complete, s, None, 0, 0)
    assert done and compile_plan(v, m).revision.superseded == ["abc", "def"]
    with pytest.raises(ValueError, match="context_source_incomplete"):
        _parse(
            v,
            {**complete, "steps": [{"id": "n1", "quote": "Cancel this plan"}]},
            s,
            None,
            0,
            0,
        )


def test_member_withdrawal_stays_a_narrowing():
    check_step(
        quote="Omit the blue cap and keep the others.",
        instruction="Put the caps into the box.",
        previous="Put the caps into the box.",
        route="robot_task",
        prior_route="robot_task",
        changes={"source": {"exclude": "blue cap"}},
    )


def test_retry_constrains_only_invariant_relation_not_new_recipient():
    v, _ = proposal("Use a different bin instead.")
    s = wire(v)
    destination = {"relation": "inside"}
    raw = {
        "intent": "update",
        "steps": [
            {"id": "p1", "quote": v.current, "edit": {"destination": destination}}
        ],
    }
    validate(raw, s)
    _correct_schema(s, v, "context_edit_no_delta", raw)
    with pytest.raises(ValueError, match="context_schema_invalid"):
        validate(raw, s)
    destination["name"] = "another bin"
    validate(raw, s)
    destination.pop("name")
    destination["relation"] = "right_of"
    validate(raw, s)


@pytest.mark.parametrize("awaiting", [True, False])
def test_repair_does_not_offer_singleton_selector_as_a_change(awaiting):
    v, _ = proposal("Use the other cup.")
    p = v.pending[0]
    p.canonical["task_intent"]["spatial_relations"] = [
        {"subject": "x", "relation": "rightmost", "scope": "selection"}
    ]
    if awaiting:
        p.unresolved = "source"
    s = wire(v)
    delta = {"selection": "rightmost"}
    row = {"id": "p1", "quote": v.current, "edit": {"source": delta}}
    raw = {"intent": "update", "steps": [row]}
    validate(raw, s)
    _correct_schema(s, v, "context_edit_no_delta", raw)
    if awaiting:
        validate(raw, s)
    else:
        with pytest.raises(ValueError, match="context_schema_invalid"):
            validate(raw, s)
    validate({"intent": "clarify", "question": "Which cup?", "steps": [row]}, s)
    delta["selection"] = "leftmost"
    validate(raw, s)


def test_repair_after_unchanged_selection_needs_an_independent_action():
    # Changing the verb must not create a new selector or re-authorize a transfer.
    v, _ = proposal("改成只抓取左侧的杯子")
    v = replace(v, confirmable="p1")
    raw = {
        "intent": "update",
        "steps": [
            {
                "id": "p1",
                "quote": v.current,
                "edit": {"source": {"selection": "leftmost"}},
            }
        ],
    }
    schema = wire(v)
    _correct_schema(schema, v, "context_edit_no_delta", raw)
    with pytest.raises(ValueError):
        validate({"intent": "confirm"}, schema)
    row = {"id": "n1", "quote": v.current}
    answer = {"intent": "new_task", "steps": [row]}
    with pytest.raises(ValueError):
        validate(answer, schema)
    row["instruction"] = "只抓取左侧的杯子"
    parsed, _, _ = _parse(v, answer, schema, None, 0, 0)
    program = compile_plan(v, parsed)
    assert program.actions[0].instruction == row["instruction"]
    assert program.source(program.actions[0].key) == row["quote"]
    assert program.revision.superseded == ["same"]
    validate({"intent": "clarify", "question": "What change?"}, schema)


def test_proposal_and_confirmed_changes_have_different_sources_of_answers():
    import json

    from robot_agent_brain.context_v3.manifest.reader import _instructions

    v, _ = proposal("How many boxes are there now?")
    history = {
        "goal_state": "planned_only",
        "recent": [{"steps": [{"operations": ["add"]}]}],
    }
    view = replace(v, memory_json=json.dumps(history))
    projection = _instructions(view)
    assert set(projection["answer_scope"]) == {"status", "new_task", "follow_up"}
    assert projection["memory"] == history
    assert "answer_scope" not in _instructions(v)
    assert "scene" not in projection
    validate({"intent": "status"}, wire(view))
    validate(
        {"intent": "new_task", "steps": [{"id": "n1", "quote": v.current}]}, wire(view)
    )


def test_prefixed_independent_task_retry_keeps_full_evidence_and_trailing_clause():
    v = scene("Forget that plan, just count the pens.")
    raw = {
        "intent": "new_task",
        "steps": [{"id": "n1", "quote": "just count the pens."}],
    }
    s = wire(v)
    _correct_schema(s, v, "context_source_incomplete", raw)
    m, _, done = _parse(v, {**raw, "quote": v.current}, s, None, 0, 0)
    assert done and compile_plan(v, m).revision.superseded == ["abc", "def"]
    with pytest.raises(ValueError):
        _parse(
            v,
            {
                **raw,
                "quote": v.current,
                "steps": [{"id": "n1", "quote": "Forget that plan"}],
            },
            s,
            None,
            0,
            0,
        )


def test_robot_action_cannot_execute_as_layout():
    with pytest.raises(ValueError, match="context_action_conflict"):
        check_step(quote="抓起瓶子", instruction="抓起瓶子", route="scene_layout")


def test_repeat_grasp_must_preserve_prior_action():
    from test_context_v3_safety_audit import grasp

    command = grasp()
    prior = Obj(
        instruction=command.instruction, canonical=command.model_dump(mode="json")
    )
    check_confirmation("就沿用上次选的那一个，继续拿", prior)
    with pytest.raises(ValueError):
        check_confirmation("就沿用上次选的那一个，继续拿到箱子里", prior)
    with pytest.raises(ValueError):
        check_confirmation("换一个拿", prior)


@pytest.mark.parametrize("mode", ["bound", "bound_set"])
def test_bound_destination_uses_a_declared_local_entity(mode):
    from test_manifest_runtime import robot_response
    from robot_agent_brain.models.fusion_domains import decode_output, robot_request
    from robot_agent_brain.models.task_understanding import TaskUnderstandingRequest

    req = TaskUnderstandingRequest(
        instruction="Move the item into the same container.",
        route_hint="robot_task",
        step_references={"destination": mode},
        preserve_omissions=True,
    )
    prompt, content, schema = robot_request(req, True)
    assert "ds 引用该实体的 id" in prompt
    assert content == {
        "instruction": req.instruction,
        "step_references": req.step_references,
    }
    raw = robot_response()
    raw["o"] = raw["o"][:1]
    raw["o"][0].pop("si")
    raw["e"] = raw["e"][:2]
    turn = decode_output("robot_task", schema, raw, True, preserve_omissions=True)
    assert (
        parse_turn(turn, req.instruction).task_intent.operations[0].destination
        == raw["e"][1]["id"]
    )
    raw["e"].pop()
    raw["o"][0]["ds"] = "destination"
    with pytest.raises(ValueError):
        parse_turn(
            decode_output("robot_task", schema, raw, True, preserve_omissions=True),
            req.instruction,
        )
