"""Model output, catalog, instance and post-transaction facts must agree."""
from robot_agent_brain.models.fusion_roles import VERSION as ROLE_VERSION
from copy import deepcopy
import json


import pytest

from robot_agent_brain.contracts.asset_catalog import AssetCatalogSnapshot, CatalogAsset
from robot_agent_brain.contracts.scene import SceneComponent, SceneConfig
from robot_agent_brain.contracts.turn import SceneQueryIntent
from robot_agent_brain.contracts.task_intent import TaskEntity
from robot_agent_brain.models.qwen_http import QwenProviderError
from robot_agent_brain.models.task_understanding import TaskUnderstandingRequest
from robot_agent_brain.scene.query import SceneQueryEngine
from robot_agent_brain.response_language import query_reply
from test_component_runtime import object_
from test_fusion_router import provider


def known():
    return AssetCatalogSnapshot(revision="sha256:" + "a"*64, models=(
        CatalogAsset(asset_key="model:2", name="banana", aliases=("香蕉",), selectable_for_add=True),
        CatalogAsset(asset_key="model:14", name="mug", aliases=("cup", "杯子"), selectable_for_add=True)))


@pytest.mark.parametrize("links", [[], ["base_link"]])
def test_ols_nested_driver_mount_is_preserved_and_validated_on_publication(links):
    from robot_agent_brain.adapters.scene_file_codec import SceneFileCodec
    from jsonschema import Draft202012Validator
    from pydantic import ValidationError
    driver = {"available_connect_joints": [], "joint_sequence": {"arm1":["joint1"]},
              "robot_attachment": {"properties":{"child_link":links}}}
    obj = object_(12, "tool")
    obj.components.append(SceneComponent(component_type="RobotDriver", properties=driver))
    scene = SceneConfig(scene_schema_version=1, scene_version=1, scene_id=1, scene_name="test", objects=[obj])
    payload = SceneFileCodec.payload(scene)
    restored = SceneFileCodec().decode(payload)
    validator = Draft202012Validator(SceneConfig.model_json_schema())
    validator.validate(restored.model_dump(mode="json"))
    assert SceneFileCodec.payload(restored) == payload
    driver["robot_attachment"]["properties"]["child_link"] = "bad"
    with pytest.raises(ValidationError):
        SceneComponent(component_type="RobotDriver", properties=driver)
    broken = restored.model_dump(mode="json")
    broken["objects"][0]["components"][-1]["properties"] = driver
    assert list(validator.iter_errors(broken))


@pytest.mark.parametrize("language", ["蓝色杯子有几个？", "How many blue cups are there?"])
def test_count_respects_adjective_even_when_model_omits_filter(language):
    from robot_agent_brain.semantics.noun_index import bind_query_categories
    from robot_agent_brain.contracts.turn import BrainTurn
    items = []
    for oid, color in ((7, "#FF0000"), (12, "#0000FF")):
        obj = object_(oid, "mug", category="container", metadata_ref="$DEMO_LIBRARY/14")
        obj.components.append(SceneComponent(component_type="MeshRenderer", properties={"forceOverrideColor":color}))
        items.append(obj)
    scene = SceneConfig(scene_schema_version=1, scene_id=4, scene_version=1, scene_name="Test", objects=items)
    raw = {"v": ROLE_VERSION, "k":"scene_query", "s":"accepted", "sq":{
        "qt":"count", "t":{"n":"mug", "c":"container","cl":None,"by":"any"}}}
    corrected = deepcopy(raw)
    corrected["sq"]["t"]["cl"] = "blue"
    q, calls = provider(raw, corrected)
    request = TaskUnderstandingRequest(instruction=language, route_hint="scene_query", asset_catalog=known())
    turn = q.understand_turn(request)
    bound = bind_query_categories(turn, known(), {}, scene=scene)
    assert raw["sq"]["t"]["cl"] is None and turn.scene_query.entities[0].color == "blue"
    assert len(calls) == 2 and q.calls[-1]["retry_reason"] == "task_understanding_attribute_unbound"
    assert SceneQueryEngine().query(bound.scene_query, scene).object_ids == [12]
    q, calls = provider(raw, raw, corrected)
    with pytest.raises(QwenProviderError):
        q.understand_turn(request)
    assert len(calls) == 2


def test_standalone_robot_quotes_are_checked_without_catalog_or_python_colour_assignment():
    raw = {"v": ROLE_VERSION, "k":"robot_task", "s":"accepted",
        "e":[{"id":"src","n":"banana","c":"object","ct":1,"al":["香蕉"]},
             {"id":"dst","n":"blue_cup","c":"container","ct":1,"al":["蓝色杯子"]}],
        "o":[{"op":"pick_and_place","sr":"src","ds":"dst","pt":{"ki":"container_interior","rl":"inside"},"dp":[]}]}
    corrected = deepcopy(raw)
    corrected["e"][1].update(n="cup",cl="blue",al=["杯子"])
    q, calls = provider(raw, corrected)
    turn = q.understand_turn(TaskUnderstandingRequest(instruction="把香蕉放进蓝色杯子",route_hint="robot_task"))
    fruit, cup = turn.task_intent.entities
    assert fruit.color is None
    assert (cup.semantic_name, cup.color) == ("cup", "blue")
    assert len(calls) == 2 and calls[0]["response_format"] == calls[1]["response_format"]
    assert "asset_catalog" not in json.dumps(calls[1])
    assert all("cl" not in entity for entity in raw["e"])


def test_self_referential_transfer_needs_a_new_model_response_before_binding():
    raw = {"v": ROLE_VERSION, "k":"robot_task", "s":"accepted",
        "e":[{"id":"src","n":"pear","c":"object","ct":1,"al":["梨"]}],
        "o":[{"op":"pick_and_place","sr":"src","ds":"src","pt":{"ki":"free_space"},"dp":[]}]}
    corrected = dict(raw, o=[{"op":"grasp","t":"src","dp":[]}])
    q, calls = provider(raw, corrected)
    task = q.understand_turn(TaskUnderstandingRequest(instruction="先帮我拿梨",route_hint="robot_task"))
    assert len(calls) == 2 and q.calls[-1]["retry_reason"] == "operation_references_itself"
    assert task.task_intent.operations[0].task_type == "grasp"


def test_shared_exact_ols_tag_collects_variants_and_excludes_partial_match():
    from robot_agent_brain.semantics.noun_index import query_names, reference_vocabulary, query_member
    catalog = AssetCatalogSnapshot(revision="sha256:" + "b"*64, models=tuple(
        CatalogAsset(asset_key="model:"+str(i), name=name, tags=tags, selectable_for_add=True)
        for i, (name, tags) in enumerate((
            ("tall_vase", ("花瓶", "高花瓶")), ("low_vase", ("花瓶","矮花瓶")),
            ("vase_holder",("花瓶底座",))),1)))
    vocabulary = reference_vocabulary(catalog)
    def scope(text):
        return query_names(text, vocabulary, catalog, {})
    q = SceneQueryIntent(query_type="count",target="v", entities=[
        TaskEntity(entity_id="v",semantic_name="花瓶",category="object")])
    terms = scope("有几个花瓶？")
    grouped = [query_member(q.entities[0], terms["groups"])]
    assert grouped[0].aliases == ["low_vase","tall_vase"]
    assert scope("有几个高花瓶？")["groups"] == {"高花瓶":["tall_vase"]}
    assert scope("有几个花瓶底座？")["groups"] == {"花瓶底座":["vase_holder"]}
    options = scope("花瓶底座上有几个花瓶？")["groups"]
    holder = TaskEntity(entity_id="s", semantic_name="花瓶底座", category="support")
    assert query_member(holder, options).semantic_name == "vase_holder"
    assert query_member(q.entities[0], options) == grouped[0]
    assert scope("花瓶底座上有几个矮花瓶？")["groups"] == {
        "花瓶底座":["vase_holder"], "矮花瓶":["low_vase"]}
    # Misnaming the holder as the product used to be silently reinterpreted
    # after U. Now a wrong role cannot be emitted through this grammar.
    p,_ = provider()
    stage = p.build_understanding_request(TaskUnderstandingRequest(instruction="有几个花瓶？",
        asset_catalog=catalog, route_hint="scene_query",scene_context={"query_names":terms}))
    known, missing = stage.schema["$defs"]["TaskEntityWire"]["anyOf"]
    assert missing["required"] == ["unlisted"]
    fields = known["properties"]
    assert set(fields["n"]["enum"]) == {"花瓶","object"}
    assert "al" not in fields and "co" not in fields
    assert json.loads(stage.content)["name_sets"] == terms["groups"]
    scene = SceneConfig(scene_schema_version=1,scene_version=1,scene_id=1,scene_name="test",
        objects=[object_(i,n,category="object") for i,n in enumerate(["vase_holder","low_vase","tall_vase","low_vase"],1)])
    assert SceneQueryEngine().query(q.model_copy(update={"entities": grouped}), scene).object_ids == [2,3,4]


def test_scene_only_variants_use_ols_identity_and_keep_support_and_qualified_noun():
    from types import SimpleNamespace
    from robot_agent_brain.semantics.noun_index import query_member, query_names, reference_vocabulary
    catalog = AssetCatalogSnapshot(revision="sha256:" + "c"*64, models=(
        CatalogAsset(asset_key="model:2", name="tile_01", tags=("砖","红砖"),
                     display_name_chinese="方砖", selectable_for_add=True),
        CatalogAsset(asset_key="model:1", name="board", tags=("板子",), selectable_for_add=True)))
    table = object_(1, "board", category="surface")
    items = [object_(n, "tile_0"+str(n-1), "object", support=(1 if n < 4 else None),
                     metadata_ref=f"$LIBRARY_SERVER/{n}") for n in (2,3,4)]
    for obj in items:
        obj.components[-1].properties["type"] = "model"
    scene = SceneConfig(scene_schema_version=1,scene_version=1,scene_id=1,scene_name="test",
                        objects=[table,*items])
    def resolve(ref, kind):
        n = int(ref.split('/')[-1])
        return SimpleNamespace(no_display=n>2, semantic_name=f"tile_0{n-1}",
                               display_name_chinese="方砖", tags=("方砖",))
    assets = SimpleNamespace(resolve=resolve)
    q = SceneQueryIntent(query_type="count", target="v", reference="s", entities=[
        TaskEntity(entity_id="s",semantic_name="board",category="surface"),
        TaskEntity(entity_id="v",semantic_name="tile_01",category="object")])
    vocabulary=reference_vocabulary(catalog,scene,assets)
    def collect(term):
        groups=query_names("板子上有几块"+term+"？",vocabulary,catalog,{})["groups"]
        return [query_member(e.model_copy(update={"semantic_name": name}),groups)
                for e,name in zip(q.entities,["板子",term])]
    grouped = collect("砖")
    assert grouped[1].aliases == ["tile_01","tile_02","tile_03"]
    assert collect("红砖") == q.entities
    assert SceneQueryEngine().query(q.model_copy(update={"entities":grouped}),scene).object_ids == [2,3]
    assert {m.name for m in catalog.models} == {"tile_01", "board"}


def test_relative_position_question_answers_both_axes_without_assuming_predicate():
    scene = SceneConfig(scene_schema_version=1, scene_id=4, scene_version=1, scene_name="Test",
                        objects=[object_(2, "mug", category="container", position=(.1,.3,0)),
                                 object_(9, "bottle", category="container", position=(.2,.1,0))])
    q = SceneQueryIntent(query_type="position", target="m", reference="b",
                         entities=[TaskEntity(entity_id=k, semantic_name=n, category="container")
                                   for k,n in (("m","mug"), ("b","bottle"))])
    answer = SceneQueryEngine().query(q, scene)
    assert (answer.reference_object_id, answer.object_ids) == (9, [2])
    assert "左侧" in answer.reply and "前侧" in answer.reply
    assert "left of" in query_reply(answer) and "in front of" in query_reply(answer)


@pytest.mark.parametrize("op",["open","close"])
@pytest.mark.parametrize("label,owner", [("door","drawer"),("item42","microwave"),("m","cabinet")])
def test_whole_mechanism_can_have_any_entity_id(op,label,owner):
    value={"v":ROLE_VERSION,"s":"accepted","k":"robot_task",
           "e":[{"id":label,"n":owner,"c":"furniture","al":[owner],"ct":1}], "o":[{"op":op,"t":label,"dp":[]}]}
    p,_=provider(value)
    t=p.understand_turn(TaskUnderstandingRequest(instruction=op+" the "+owner,route_hint="robot_task"))
    assert t.task_intent.operations[0].target==label and t.task_intent.operations[0].reference is None
    value["e"][0].update(id=owner,n="door",al=["door"])
    value["o"][0]["t"]=owner
    p,_=provider(value)
    t=p.understand_turn(TaskUnderstandingRequest(instruction=op+" the door",route_hint="robot_task"))
    assert t.status=="clarification_required" and t.task_intent is None


@pytest.mark.parametrize("language", ["除了香蕉还有哪些水果？","Which fruits are there besides the bananas?"])
def test_named_exclusion_filters_by_metadata_and_preserves_remaining_members(language):
    from test_transfer_category import fixture
    from robot_agent_brain.semantics.noun_index import bind_query_categories
    scene,catalog=fixture()
    raw={"v":ROLE_VERSION,"s":"accepted","k":"scene_query","sq":{
        "qt":"state","t":{"n":"fruit","c":"fruit","cl":None,"co":True,"by":[{"om":"banana"}]}}}
    q,req=provider(raw)
    parsed=q.understand_turn(TaskUnderstandingRequest(instruction=language,asset_catalog=catalog,route_hint="scene_query"))
    filtered=bind_query_categories(parsed,catalog,{},scene=scene)
    assert filtered.scene_query.entities[0].exclude_scene_object_ids==[8]
    assert SceneQueryEngine().query(filtered.scene_query,scene).object_ids==[7]
    assert parsed.scene_query.entities[0].exclude_scene_object_ids==[]


@pytest.mark.parametrize("text,predicate", [("左边那个。","left"),("右边的","right"),
                                             ("前面那个","front"),("the back one","back")])
def test_recovery_ranking_is_validated_without_rewriting_it_in_python(text,predicate):
    from jsonschema import Draft202012Validator
    from robot_agent_brain.models.failure_context import (
        failure_context_wire_schema, expand_revision, FailureContextRequest)
    request = FailureContextRequest(root_failure_turn_id="t",current_user_text=text)
    schema = Draft202012Validator(failure_context_wire_schema(fusion=True,current_text=text))
    value = {"relation":predicate+"most","reference":None}
    data = dict(decision="continue_task",resolved_instruction="Pick the "+predicate+" one",
                amendments=[dict(subject_role="source",field="selection",value=value,
                                 evidence={"source":"current_user_text","text":text})])
    assert schema.is_valid(data)
    assert expand_revision(data,request).amendments[0].value == value
    value["relation"] = predicate
    assert not schema.is_valid(data)  # a half has to have a reference
    value["reference"] = "table"
    assert not schema.is_valid(data)  # no table in this reply
    assert Draft202012Validator(failure_context_wire_schema(fusion=True,
        current_text="桌面上的物体")).is_valid(data)


@pytest.mark.parametrize("user,axis", [
    ("左边的扳手。", "left"), ("改成右边的扳手", "right"), ("前面的扳手", "front"),
    ("后面的扳手", "back"), ("Actually, the right wrench.", "right"),
])
def test_fast_closed_selection_and_legacy_interpreter_agree(user,axis):
    from robot_agent_brain.semantics.recovery_selection import bare_comparison
    from robot_agent_brain.models.qwen_http import _normalize_recovery_comparative_selection
    names = ["扳手", "Wrench"]
    predicate, noun = bare_comparison(user,asset_names=names)
    assert predicate == axis+"most" and noun
    u=dict(status="accepted",turn_kind="robot_task",entities=[dict(entity_id="anchor",semantic_name="wrench",
           tags=["扳手"])],operations=[dict(source="src",destination="anchor")],
           relations=[dict(subject="anchor",relation=axis,scope="selection",reference=None)])
    result=_normalize_recovery_comparative_selection(u,user, preserve_anchor=True)
    assert result["relations"][0]["relation"] == predicate
    for other in ["桌面左边的扳手", "左侧的扳手", "扳手后面的", "右边的扳手和左边的杯子",
                  "the right side of the workbench", "前面的某个未知名词"]:
        assert bare_comparison(other,asset_names=names) is None


def test_new_planar_landing_after_physics_overlapping_table_fits_only_target():
    from test_query_scene_continuity import supported_scene
    from robot_agent_brain.config import BrainConfig
    from robot_agent_brain.scene.editor import SceneEditor
    from robot_agent_brain.scene.component_access import SceneIndex
    from robot_agent_brain.scene.scene_manager import SceneManager
    from robot_agent_brain.contracts.turn import SceneEditPlan
    original=supported_scene()
    source=SceneIndex(original)
    source.component(2,"Transform").properties["position"]=[.25,0,.022]
    source.component(2,"Semantic").properties["support"]=None
    editor=SceneEditor(BrainConfig().load_assets())
    assert editor._overlap_ids(source.object(2),original)==[0]
    plan=SceneEditPlan(entities=[dict(entity_id=n,semantic_name=n,category="fruit") for n in ("apple","banana")],
        operations=[dict(operation="move_relative",target="banana",relation="near",reference="apple")])
    result=SceneManager(original).apply_patch(editor.edit_result(plan,original).patch)
    after=SceneIndex(result)
    assert after.semantic(2).support==0 and after.transform(2).position[2]==pytest.approx(.025)
    assert editor._overlap_ids(after.object(2),result)==[]
    assert source.transform(2).position[2]==.022
    assert source.object(1)==after.object(1)


@pytest.mark.parametrize("text", [
    "把桌上的水果都放进托盘里。", "把桌面上的水果放到托盘。",
    "Place all the fruits on the desk into the tray.", "Move fruit from the table into the tray."
])
def test_table_category_excludes_items_on_other_supports(text):
    from test_transfer_category import fixture, intent, SceneGrounder
    from robot_agent_brain.semantics.transfer_selection import bind_transfer_category
    scene, catalog = fixture()
    for obj in scene.objects:
        if obj.object_id_in_scene in (7,8):
            comp = next(c for c in obj.components if c.component_type=="Semantic")
            comp.properties["support"] = 0 if obj.object_id_in_scene==7 else 13
    task=bind_transfer_category(intent(text, ["fruit"]), scene, catalog, {}, table_scope=True)
    assert task.entities[0].category_only
    assert 8 in task.entities[0].exclude_scene_object_ids
    plan=SceneGrounder().ground(task,scene)
    assert sorted(o.scene_object_id for o in plan.entities)==[7,13]


def test_robot_unknown_translation_uses_only_exact_mentioned_ols_tags_and_keeps_variants():
    from test_transfer_category import intent
    from robot_agent_brain.semantics.robot_language_binding import bind_language_roles
    from robot_agent_brain.contracts.turn import BrainTurn
    catalog = AssetCatalogSnapshot(revision="sha256:"+"c"*64, models=tuple(
        CatalogAsset(asset_key=f"model:{i}", name=kind, tags=tags, selectable_for_add=True)
        for i,(kind,tags) in enumerate((("long_stylus", ("触控笔", "蓝色")),
            ("short_stylus", ("触控笔", "白色")), ("stylus_cap", ("触控笔帽", "白色"))),1)))
    instruction="把触控笔放到托盘里"
    parsed=intent(instruction, ["stylus"])
    parsed.entities[0].category="object"
    parsed.entities[0].tags=["触控笔","白色"]
    turn=BrainTurn(turn_kind="robot_task",status="accepted",task_intent=parsed,instruction=instruction)
    def aliases(text):
        return bind_language_roles(turn,{},text,catalog,{}).task_intent.entities[0].aliases
    assert aliases(instruction)==["long_stylus","short_stylus"]
    assert aliases("把白色的东西放进托盘里")==[]
    assert aliases("Put a widget in the tray.")==[]


@pytest.mark.parametrize("problem",[
    {"qt":"count","rf":"unmentioned_furniture"},
    {"qt":"state","t":"wrong_id"},
    {"qt":"state","t":{"id":"cup_leftmost","n":"mug","c":"container","cl":None,"by":"any"}},
    {"qt":"state","t":{"n":"mug","c":"container","cl":None,"by":[{"rl":"nearest"}]}},
    {"qt":"count","e":[{"id":"unattached","n":"mug","c":"container"}]},
])
def test_unattached_query_roles_cannot_enter_the_generation_grammar(problem):
    from jsonschema import Draft202012Validator
    body={"v":ROLE_VERSION,"s":"accepted","k":"scene_query"}
    entity={"t":{"n":"mug","c":"container","cl":None,"by":"any"}}
    p, _=provider()
    stage=p.build_understanding_request(TaskUnderstandingRequest(instruction="工作室有几个杯子？",route_hint="scene_query"))
    validator=Draft202012Validator(stage.schema)
    assert not validator.is_valid(dict(body,sq={**entity,**problem}))
    validator.validate(dict(body,sq={**entity,"qt":"count"}))


@pytest.mark.parametrize("compact", [True, False])
def test_query_schema_rejects_borrowed_count_reference_before_decode(compact):
    from jsonschema import Draft202012Validator
    from robot_agent_brain.models.fusion_domains import specialize, constrain_query_fields
    from robot_agent_brain.models.task_understanding import task_understanding_v3_wire_schema
    from robot_agent_brain.models.understanding_wire import compact_schema, FIELDS

    base = compact_schema() if compact else task_understanding_v3_wire_schema()
    schema = specialize(base, "scene_query", compact)[0]
    constrain_query_fields(schema, compact)
    query = schema["$defs"]["SceneQueryWire"]
    draft = Draft202012Validator({"$defs":schema["$defs"], **query})
    def mapped(values):
        return {FIELDS[k] if compact else k: v for k, v in values.items()}

    def accepts(kind, **fields):
        if not compact:
            fields = {"reference":None, "predicate":None, "relations":[], "evidence_source":"scene", **fields}
        items = [mapped({"entity_id":k,"semantic_name":n,"category":"object"})
                 for k, n in (("v","marker"),("other","tray"))]
        return draft.is_valid(mapped({"query_type":kind, "entities":items, "target":"v", **fields}))

    assert accepts("state")
    assert not accepts("state", reference="table")
    assert accepts("count", reference="table")
    assert accepts("position", reference="other")
    assert not accepts("position", reference="other", predicate="above")
    assert not accepts("relation", reference="other")
    assert accepts("relation", reference="other", predicate="above")


def test_robot_translation_evidence_is_scoped_to_each_entity_and_current_utterance():
    from test_transfer_category import intent,fixture
    from robot_agent_brain.semantics.robot_language_binding import bind_language_roles
    from robot_agent_brain.contracts.turn import BrainTurn
    _,catalog=fixture()
    instruction="把记号笔和苹果放到托盘里"
    parsed=intent(instruction, ["felt_pen","apple"])
    parsed.entities[0].tags=["记号笔","香蕉"]
    parsed.entities[0].category="object"
    turn=BrainTurn(turn_kind="robot_task",status="accepted",task_intent=parsed,instruction=instruction)
    bound=bind_language_roles(turn,{},instruction,catalog,{})
    assert [e.semantic_name for e in bound.task_intent.entities]==["marker","apple","tray"]
    assert bind_language_roles(turn,{},"把书放到托盘里",catalog,{}).task_intent.entities[0].semantic_name=="felt_pen"


@pytest.mark.parametrize("instr, nested, expected", [
    ("在桌面中央加一根香蕉", {"rl":"on","rf":"table","re":"center"}, "center"),
    ("在桌子右边加一根香蕉", {"rl":"on","rf":"table","re":"right_half"}, "right_half"),
    ("Add a banana to the center of the table.", {"rl":"on","rf":"table","re":"center"}, "center"),
    ("在桌面右半边加一根香蕉", {"rl":"on","rf":"table","re":"right_half"}, "right_half"),
])
def test_structured_add_goals_do_not_receive_conflicting_fallbacks(instr, nested, expected):
    value = creation()
    value["se"]["o"] = [{"op":"add","t":value["se"]["o"][0]["t"],"pl":nested}]
    p, calls = provider(value)
    turn = p.understand_turn(TaskUnderstandingRequest(
        instruction=instr, route_hint="scene_edit", asset_catalog=known()))
    op, = turn.scene_edit.operations
    assert op.reference == "table" and op.relation == "on"
    assert (op.placement_region or op.placement_hint) == expected
    assert len(calls) == 1


@pytest.mark.parametrize("text,region", [("Add a banana.", "center"), ("加一根香蕉", "right_half")])
def test_unrequested_regions_are_legacy_replay_only(text, region):
    # Preserve the stored record verbatim on the legacy path. Fusion live
    # generation cannot silently narrow an unspecified part of the table.
    value = creation()
    value["se"]["o"] = [{"op":"add","t":value["se"]["o"][0]["t"],
                         "pl":{"rl":"on","rf":"table","re":region}}]
    request = TaskUnderstandingRequest(instruction=text, route_hint="scene_edit", asset_catalog=known())
    legacy = dict(deepcopy(value), v="u.compact.v1")
    entity = dict(n="banana",c="object",ct=1,id="source")
    legacy["se"]["e"]=[entity]
    legacy["se"]["o"][0]["t"]="source"
    legacy["se"]["ch"] = [{"id":entity["id"],"ak":"model:2"}]
    old, _ = provider(legacy)
    old.fusion_router = None
    op, = old.understand_turn(request).scene_edit.operations
    assert (op.placement_region or op.placement_hint) == region
    fresh, _ = provider(deepcopy(value))
    with pytest.raises(QwenProviderError) as err:
        fresh.understand_turn(request)
    assert err.value.code == "provider_output_schema_invalid"


@pytest.mark.parametrize("compact",[True,False])
def test_context_handle_cannot_qualify_another_object_or_duplicate_a_marker(compact):
    from jsonschema import Draft202012Validator
    from robot_agent_brain.models.understanding_wire import FIELDS
    provider_, _ = provider(compact=compact)
    context = {"focus_markers":{"dialogue_ref":["mug"]}, "focus":{
        "handle1":{"ids":[6],"names":["mug"]},"handle2":{"ids":[8,9],"names":["cup","plate"]}}}
    req = TaskUnderstandingRequest(instruction="在它后面加水果 [dialogue_ref=mug]",
        asset_catalog=known(),route_hint="scene_edit",scene_context=context)
    schema = provider_.build_understanding_request(req).schema
    Draft202012Validator.check_schema(schema)
    validator=Draft202012Validator({"$defs":schema["$defs"],"$ref":"#/$defs/TaskEntityWire"})
    def accepts(name,handle=None,**kw):
        data={"entity_id":"e","category":"object","semantic_name":name,"focus_handle":handle,"count":1,**kw}
        if compact:
            data.pop("entity_id")
            base="previous" if data.pop("dialogue_ref",False) else "scene"
            return validator.is_valid(dict({FIELDS[k]:v for k,v in data.items()},base=base,by="any"))
        return validator.is_valid({FIELDS[k] if compact else k:v for k,v in data.items()})
    a, b = ("r1", "r2.all") if compact else ("handle1", "handle2")
    assert accepts("mug",a) and accepts("plate",b) and accepts("cup",b)
    assert accepts("mug",dialogue_ref=True) and accepts("banana")
    assert not accepts("banana",a)
    assert not accepts("mug",a,dialogue_ref=True)
    assert not accepts("mug",b) and not accepts("mug","forged")


@pytest.mark.parametrize("text",["Move them forward 3 cm","Move both items forward 3 cm",
                                 "把这批物体向前移动3 cm","把两个东西一起向前移动3 cm"])
def test_confirmed_mixed_group_is_a_single_edit_target_with_one_distance(text):
    previous = {"fh":"r2.all"}
    message = {"v":ROLE_VERSION, "s":"accepted", "k":"scene_edit",
               "se":{"o":[{"op":"translate","t":previous,"di":"front","me":"3 cm"}]}}
    p,calls = provider(message)
    request = TaskUnderstandingRequest(
        instruction=text, asset_catalog=known(), route_hint="scene_edit",
        scene_context={"focus":{"recent":{"ids":[8],"names":["mug"]},
                                "earlier":{"ids":[8,9],"names":["mug","banana"]}},
                       "focus_markers":{"dialogue_ref_set":["mug"]},"focused_member_counts":{"mug":1}})
    decision = p.understand_turn(request)
    subject, = decision.scene_edit.entities
    assert subject.scene_object_ids == [8,9] and subject.count == 2
    assert not subject.semantic_name and subject.quantity_mode == "all"
    assert decision.scene_edit.operations[0].measurement.metres == .03
    assert len(calls)==1 and "group_binding" not in json.loads(calls[0]["messages"][-1]["content"])
    # Neither an ungranted, singular nor stale reference can select that group.
    for cmd,ref in (("Move it forward 3 cm","r2.all"),("Move them forward 3 cm","forged"),
                    ("Move a mug forward 3 cm","r1"),("Move them forward 3 cm","earlier")):
        previous["fh"] = ref
        q,_ = provider(message,message)
        with pytest.raises(QwenProviderError):
            q.understand_turn(request.model_copy(update={"instruction":cmd}))


def test_current_focus_is_marked_once_and_history_is_not_coalesced():
    from robot_agent_brain.session.dialogue_state import DialogueState, FocusTurn
    from test_query_scene_continuity import supported_scene
    scene = supported_scene()
    history = DialogueState(last_entity_ids=[2], last_entity_id=2, recent_focus=[
        FocusTurn(turn_id="first", scene_id=scene.scene_id, roles={"focus":[1]}),
        FocusTurn(turn_id="second", scene_id=scene.scene_id, roles={"focus":[2]})])
    def projected():
        req = TaskUnderstandingRequest(instruction="Change its color to blue.",
            asset_catalog=known(), route_hint="scene_edit",
            scene_context={"focus":history.published_focus(scene)})
        stage = provider()[0].build_understanding_request(req)
        return json.loads(stage.content)["scene_context"]["focus"]

    focus = projected()
    assert focus["r1"]["current"] and focus["r1"]["names"] == ["banana"]
    assert "current" not in focus["r2"] and focus["r2"]["names"] == ["apple"]
    history.recent_focus.append(FocusTurn(turn_id="third", scene_id=scene.scene_id, roles={"focus":[1,2]}))
    history.last_entity_ids = [1, 2]
    assert [key for key,row in projected().items() if row.get("current")] == ["r1.all"]
    history.incomplete_focus_set = True
    assert not any(row.get("current") for row in projected().values())


def test_possessive_focus_is_an_authorized_role_not_an_inferred_subject():
    from robot_agent_brain.models.request_schema import has_focus_language
    from robot_agent_brain.session.dialogue_state import DialogueState
    for word in ("it", "its", "they", "them", "their", "theirs"):
        assert has_focus_language(word)
    assert not has_focus_language("two kitchen items and a toolkit")
    assert not DialogueState.PRONOUN_PLURAL.search("its side")
    msg = {"v": ROLE_VERSION, "s": "accepted", "k": "scene_edit", "se": {"o": [{
        "op":"add", "t":{"ak":"banana@model:2","ct":1},
        "pl":{"rl":"right_of","rf":{"fh":"r1"}}}]}}
    q, calls = provider(msg)
    turn = q.understand_turn(TaskUnderstandingRequest(
        instruction="Add a banana to its right.", asset_catalog=known(), route_hint="scene_edit",
        scene_context={"focus":{"recent":{"ids":[17],"names":["mug"]}},
                       "focus_markers":{"dialogue_ref":["mug"]}}))
    edit = turn.scene_edit
    action, = edit.operations
    members = {e.entity_id:e for e in edit.entities}
    assert members[action.reference].scene_object_ids == [17]
    assert members[action.target].semantic_name == "banana"
    assert not members[action.target].scene_object_ids
    assert len(calls) == 1
    request = calls[0]
    assert list(json.loads(request["messages"][-1]["content"])["scene_context"]["focus"]) == ["r1"]
    placement = request["response_format"]["json_schema"]["schema"]["$defs"]["PlacementGoal"]
    assert all(opt["required"][:2] == ["rf", "rl"] for opt in placement["anyOf"])


def test_local_focus_slot_is_scoped_to_the_exact_turn_and_reuses_the_same_grammar():
    original = {"v": ROLE_VERSION, "s":"accepted","k":"scene_edit","se":{
        "o":[{"op":"translate","t":{"fh":"r1"},"di":"front","me":"2 cm"}]}}
    requests = []
    for handle, oid in (("f9abc345",11),("f4def456",23)):
        q,calls = provider(deepcopy(original))
        request = TaskUnderstandingRequest(instruction="Move it forward 2 cm", asset_catalog=known(),
            route_hint="scene_edit", scene_context={"focus":{
                handle:{"ids":[oid], "names":["banana"], "turn_id":oid}}})
        subject, = q.understand_turn(request).scene_edit.entities
        assert subject.scene_object_ids == [oid]
        assert list(request.scene_context["focus"]) == [handle]
        assert handle not in json.dumps(calls)
        requests.append(calls[0])
    assert requests[0] == requests[1]


def test_confirmed_group_can_supply_a_named_subset_and_an_independent_landmark():
    from jsonschema import Draft202012Validator
    req = TaskUnderstandingRequest(
        instruction="把这些杯子移动到香蕉右边", asset_catalog=known(), route_hint="scene_edit",
        scene_context={"focus":{"opaque":{"ids":[8,12,9],"names":["mug","banana","mug"]}},
                       "focus_markers":{"dialogue_ref_set":["mug","banana"]}})
    op = {"op":"move_relative","t":{"fh":"r1.of.mug"},
          "pl":{"rf":{"fh":"r1.of.banana"},"rl":"right_of"}}
    msg = {"v":ROLE_VERSION,"s":"accepted","k":"scene_edit","se":{"o":[op]}}
    q,calls = provider(msg)
    turn = q.understand_turn(req)
    assert len(calls)==1
    action, = turn.scene_edit.operations
    members = {e.entity_id:e.scene_object_ids for e in turn.scene_edit.entities}
    assert members[action.target] == [8,9] and members[action.reference] == [12]
    validator = Draft202012Validator(calls[0]["response_format"]["json_schema"]["schema"])
    for ref in ("r1.all", "r1.of.mug", "r1.of.out_of_group", "opaque"):
        op["pl"]["rf"] = {"fh":ref}
        assert not validator.is_valid(msg)


@pytest.mark.parametrize("text", ["把这两个物体都改成绿色", "让那三支向前移动", "选这12件", "those objects"])
def test_numbered_reference_grants_the_previous_group_without_inventing_an_id(text):
    from robot_agent_brain.models.request_schema import has_focus_language
    assert has_focus_language(text)


@pytest.mark.parametrize("instruction,allowed",[
    ("把红色的香蕉改成黄色",False), ("Delete the yellow banana",False),
    ("把黄色香蕉全删掉",True), ("Turn all yellow bananas green",True)])
def test_attribute_selection_alone_does_not_authorize_all(instruction, allowed):
    from jsonschema import Draft202012Validator
    q,_=provider()
    stage = q.build_understanding_request(TaskUnderstandingRequest(
        instruction=instruction, asset_catalog=known(), route_hint="scene_edit"))
    noun = {"n":"banana","c":"fruit","cl":None,"by":"any","ct":"all"}
    identity = Draft202012Validator({"$defs":stage.schema["$defs"], "$ref":"#/$defs/TaskEntityWire"})
    assert identity.is_valid(noun) is allowed


def test_nested_goal_never_cancels_explicit_region_or_its_reference():
    from robot_agent_brain.models.task_understanding import _normalize_scene_edit_layout_output
    op = {"operation": "add", "target": "a",
          "placement_goal": {"relation": "on", "reference": "table", "region": "right_half"}}
    value = {"protocol_version":"task_understanding.v3.1", "scene_edit":{"operations":[op]}}
    with pytest.raises(ValueError, match="scene_edit_placement_goal_conflict"):
        _normalize_scene_edit_layout_output(value, "在桌子左侧加一个零件")
    op["placement_goal"] = {"relation":"inside", "reference":"another_entity"}
    assert _normalize_scene_edit_layout_output(value, "新增一个零件") == value


@pytest.mark.parametrize("ref", ["anchor", {"use":1}, {"use":2}])
def test_selection_cannot_reference_itself_or_be_dropped_to_force_acceptance(ref):
    good = creation()
    good["se"]["o"][0].update(pl={"rf":{"n":"mug","c":"container","base":"previous","by":"any","ct":1}, "rl":"behind"})
    bad = deepcopy(good)
    bad["se"]["o"][0]["pl"]["rf"]["by"] = [{"rl":"nearest","rf":ref}]
    p, calls = provider(bad, bad)
    request = TaskUnderstandingRequest(instruction="在它后面增加一个香蕉 [dialogue_ref=mug]",
        asset_catalog=known(), route_hint="scene_edit", scene_context={"focus_markers":{"dialogue_ref":["mug"]}})
    with pytest.raises(QwenProviderError):
        p.understand_turn(request)
    assert len(calls) <= 2
    p, calls = provider(good)
    turn = p.understand_turn(request)
    anchor = turn.scene_edit.entities[1]
    assert turn.scene_edit.operations[0].reference == anchor.entity_id and anchor.dialogue_ref
    assert len(calls) == 1


@pytest.mark.parametrize("text", ["把香蕉换成杯子", "Replace the banana with a cup."])
def test_replacement_requires_both_roles_and_rejects_unbound_ref(text):
    from jsonschema import Draft202012Validator
    good=creation()
    good["se"]["o"]=[{"op":"replace","t":{"n":"banana","c":"fruit","ct":1,"by":"any"},
                     "rp":{"ak":"mug@model:14","ct":1}}]
    bad=deepcopy(good)
    bad["se"]["o"][0]["rp"]="mug"
    p,calls=provider(good)
    request=TaskUnderstandingRequest(instruction=text,asset_catalog=known(),route_hint="scene_edit")
    schema=p.build_understanding_request(request).schema
    assert not {"ch","e"} & set(schema["$defs"]["SceneEditWire"]["properties"])
    assert not Draft202012Validator(schema).is_valid(bad)
    reply=p.understand_turn(request)
    assert reply.scene_edit.operations[0].replacement_entity==reply.scene_edit.entities[1].entity_id
    assert len(calls)==1


def test_query_allocates_acyclic_local_roles_for_each_anchored_selector():
    anchor={"n":"mug","c":"container","cl":None,"by":[{"rl":"leftmost"}]}
    target={"n":"banana","c":"fruit","cl":None,"by":[{"rl":"on","rf":"table"},{"rl":"nearest","rf":anchor}]}
    good={"v":ROLE_VERSION,"s":"accepted","k":"scene_query","sq":{"qt":"position","t":target}}
    p,calls=provider(good)
    req=TaskUnderstandingRequest(instruction="Where is the banana on the table nearest the leftmost mug?",
                                 asset_catalog=known(),route_hint="scene_query")
    query=p.understand_turn(req).scene_query
    assert len(calls)==1 and query.target=="q"
    assert [(e.entity_id,e.semantic_name) for e in query.entities]==[("q","banana"),("ref1","mug")]
    assert [(r.subject,r.relation,r.reference) for r in query.relations]==[
        ("q","on","table"),("q","nearest","ref1"),("ref1","leftmost",None)]
    assert "id" not in target and "id" not in anchor


def creation(count=1, name="banana", key="model:2", color=None):
    entity = {"ak": f"{name}@{key}","ct":count}
    op = {"op": "add", "t":entity, "pl": {"rf": "table", "rl": "on"}}
    if color:
        entity["cl"] = color
    return {"v":ROLE_VERSION, "s":"accepted", "k":"scene_edit", "se":{"o":[op]}}


def test_edit_role_reuses_prior_result_without_exposing_local_symbols():
    message = creation(name="mug", key="model:14")
    second = creation(count=2)["se"]["o"][0]
    second["pl"] = {"rl":"left_of", "rf":{"use":1}}
    message["se"]["o"].append(second)
    original = deepcopy(message)
    p, _ = provider(message)
    req = TaskUnderstandingRequest(instruction="Add a cup and two bananas to its left",
                                   route_hint="scene_edit", asset_catalog=known())
    request = p.build_understanding_request(req)
    defs = request.schema["$defs"]
    assert "e" not in defs["SceneEditWire"]["properties"]
    assert "se.e" not in request.prompt
    assert "id" not in defs["TaskEntityWire"].get("properties", {})
    edit = p.understand_turn(req).scene_edit
    first, second = edit.operations
    assert first.target == second.reference and second.target != first.target
    assert [(e.semantic_name, e.count) for e in edit.entities] == [("mug",1), ("banana",2)]
    assert message == original


def test_edit_role_chooses_a_corner_per_action_without_assuming_a_default():
    answer = creation()
    first, = answer["se"]["o"]
    first["pl"]["re"] = "left_back"
    second = deepcopy(first)
    second["pl"]["re"] = "right_back"
    answer["se"]["o"].append(second)
    q, _ = provider(answer)
    result = q.understand_turn(TaskUnderstandingRequest(
        instruction="Add a banana to each rear corner.", route_hint="scene_edit", asset_catalog=known()))
    assert [op.placement_region for op in result.scene_edit.operations] == ["left_back", "right_back"]
    assert len({op.target for op in result.scene_edit.operations}) == 2


@pytest.mark.parametrize("extra", [{"rf":"unbound"}, {"rl":"left_of"}, {"ph":"center"},
                                     {"rg":"right_half"}, {"pe":None}])
def test_edit_does_not_accept_a_second_landing_channel(extra):
    answer = creation()
    answer["se"]["o"][0].update(extra)
    q,_ = provider(answer, answer)
    with pytest.raises(QwenProviderError):
        q.understand_turn(TaskUnderstandingRequest(instruction="把一根香蕉加到桌子左边",
            route_hint="scene_edit", asset_catalog=known()))


@pytest.mark.parametrize("language", ["在一个香蕉左侧增加两个香蕉", "Add two bananas to the left of one banana"])
def test_creation_does_not_add_the_landmark_to_the_quantity(language):
    answer = creation(count=2)
    answer["se"]["o"][0].update(pl={"rl":"left_of","rf":{"n":"banana","c":"object","ct":1,"by":"any"}})
    q, calls = provider(answer)
    result = q.understand_turn(TaskUnderstandingRequest(instruction=language, route_hint="scene_edit",
                                                       asset_catalog=known()))
    assert [entity.count for entity in result.scene_edit.entities] == [2, 1]
    assert len(calls) == 1


@pytest.mark.parametrize("words", ["右手拿瓶子，左手拿杯子，双手配合倒水",
                                   "左手拿杯子，右手拿瓶子，双手配合倒水"])
def test_pour_owners_belong_to_their_vessel_not_the_text_order(words):
    answer = {"v": ROLE_VERSION, "s":"accepted", "k":"robot_task",
              "e":[{"id":"a","n":"bottle","c":"object","al":["瓶子"],"ct":1},
                   {"id":"b","n":"cup","c":"object","al":["杯子"],"ct":1}],
              "o":[{"op":"pour_water","dp":[],"sr":{"id":"a","hand":"right"},
                    "ds":{"id":"b","hand":"left"}}]}
    p, calls = provider(answer)
    request = TaskUnderstandingRequest(instruction=words, route_hint="robot_task")
    op, = p.understand_turn(request).task_intent.operations
    assert (op.source, op.destination, op.arm, op.target) == ("a", "b", "right", None)
    assert len(calls) == 1
    answer["o"][0]["sr"]["hand"] = "left"
    p, _ = provider(answer,answer)
    with pytest.raises(QwenProviderError):
        p.understand_turn(request)


@pytest.mark.parametrize("bad,command,good,error", [
    (creation(count=2), "再增加一根香蕉", creation(), "explicit_creation_quantity_mismatch"),
    (creation(), "Create two bananas", creation(count=2), "explicit_creation_quantity_mismatch"),
    (creation(), "加十二根香蕉",creation(count=12), "explicit_creation_quantity_mismatch"),
    (creation(), "再增加一根香蕉",creation(), "duplicate_creation_target"),
])
def test_incorrect_creation_may_be_repaired_exactly_once(bad,command,good,error,tmp_path):
    if error == "duplicate_creation_target":
        bad["se"]["o"] *= 2
    p, calls = provider(bad, good, root=tmp_path)
    t = p.understand_turn(TaskUnderstandingRequest(instruction=command, asset_catalog=known(),route_hint="scene_edit"))
    assert len(calls)==2 and p.calls[-1]["retry_reason"]==error
    assert t.scene_edit.entities[0].count == good["se"]["o"][0]["t"]["ct"]
    assert t.scene_edit.entities[0].semantic_name == good["se"]["o"][0]["t"]["ak"].rsplit("@",1)[0]
    assert len(t.scene_edit.operations)==1
    evidence = [json.loads(f.read_text()) for f in tmp_path.glob("task_understanding/*.json")]
    assert len(evidence) == 2 and {d["call"]["status"] for d in evidence} == {"succeeded","failed"}
    assert json.loads(calls[1]["messages"][1]["content"])["previous_output"] == bad


def test_same_effect_twice_is_not_two_participants_or_permission_to_apply_it_twice(tmp_path):
    op = {"op":"scale", "t":{"n":"mug","c":"object","by":"any","ct":1},
          "sm":"multiply", "sx":[1.1]*3}
    good = {"v":ROLE_VERSION, "s":"accepted", "k":"scene_edit", "se":{"o":[op]}}
    bad = {**good, "se":{"o":[op, dict(reversed(list(op.items())))]}}
    request = TaskUnderstandingRequest(instruction="把杯子放大10%", asset_catalog=known(), route_hint="scene_edit")
    p, calls = provider(bad, good, root=tmp_path)
    result = p.understand_turn(request)
    assert len(calls) == 2 and p.calls[-1]["retry_reason"] == "duplicate_edit_effect"
    assert json.loads(calls[-1]["messages"][-1]["content"])["previous_output"] == bad
    assert len(result.scene_edit.operations) == 1
    p, calls = provider(bad, bad)
    with pytest.raises(QwenProviderError) as exc:
        p.understand_turn(request)
    assert len(calls) == 2 and exc.value.code == "duplicate_edit_effect"
    # A later explicit step can repeat the same effect. The earlier step
    # never blacklists a user instruction or an object.
    p, calls = provider(good, good)
    assert all(p.understand_turn(request).status == "accepted" for _ in range(2))
    assert len(calls) == 2


def test_same_action_on_distinct_roles_is_one_atomic_edit():
    op = {"op":"scale", "sm":"multiply", "sx":[1.1]*3}
    operations = [{**op, "t":{"n":"mug","c":"object","by":[{"rl":direction}],"ct":1}}
                  for direction in ("leftmost", "rightmost")]
    value = {"v":ROLE_VERSION, "s":"accepted", "k":"scene_edit", "se":{"o":operations}}
    p, calls = provider(value)
    result = p.understand_turn(TaskUnderstandingRequest(
        instruction="把最左边和最右边的杯子放大10%", asset_catalog=known(), route_hint="scene_edit"))
    assert len(calls) == 1 and len(result.scene_edit.operations) == 2


def test_never_trim_unrequested_appearance_to_force_execution():
    p, calls = provider(creation(color="blue"))
    with pytest.raises(QwenProviderError, match="color|Additional properties|schema"):
        p.understand_turn(TaskUnderstandingRequest(instruction="Create one banana", asset_catalog=known(),route_hint="scene_edit"))
    assert len(calls)==1


def test_explicit_color_allowed():
    p, calls=provider(creation(color="blue"))
    t=p.understand_turn(TaskUnderstandingRequest(instruction="Add a blue banana",asset_catalog=known(),route_hint="scene_edit"))
    assert t.scene_edit.entities[0].color == "blue" and len(calls)==1


def test_no_third_attempt_or_silent_substitution():
    p, calls = provider(creation(name="cup",key="model:14"), creation(name="cup",key="model:14"))
    with pytest.raises(QwenProviderError) as err:
        p.understand_turn(TaskUnderstandingRequest(instruction="Add a cup", asset_catalog=known(),route_hint="scene_edit"))
    # A mismatched literal used to reach the semantic asset validator.
    # The per-catalogue wire now rejects it before that point.
    assert err.value.code == "provider_output_schema_invalid"
    assert len(calls)==1


def test_unavailable_valid_catalogue_item_still_has_one_bounded_repair():
    original = known()
    blocked = original.models[1].model_copy(update={"asset_key":"model:48","selectable_for_add":False})
    catalog = original.model_copy(update={"models":(*original.models, blocked)})
    p,calls = provider(creation(name="mug", key="model:48"), creation(name="mug",key="model:14"))
    result = p.understand_turn(TaskUnderstandingRequest(instruction="Add a cup",
                                asset_catalog=catalog, route_hint="scene_edit"))
    assert len(calls)==2 and p.calls[-1]["retry_reason"]=="asset_catalog_key_invalid"
    assert result.scene_edit.asset_choices[0].asset_key=="model:14"


def test_two_catalogue_variants_never_resolve_by_the_first_matching_name():
    from jsonschema import Draft202012Validator
    original = known()
    second = original.models[1].model_copy(update={"asset_key":"model:49", "tags":("striped",)})
    catalog = original.model_copy(update={"models":(*original.models, second)})
    message = creation(name="mug",key="model:49",count=2)
    p, calls = provider(message)
    req = TaskUnderstandingRequest(instruction="Add two striped mugs", route_hint="scene_edit",
                                   asset_catalog=catalog)
    schema = p.build_understanding_request(req).schema
    candidates = schema["$defs"]["NewRole"]["properties"]["ak"]["enum"]
    assert set(candidates)=={"mug@model:14","mug@model:49","banana@model:2"}
    answer = p.understand_turn(req)
    entity, = answer.scene_edit.entities
    selection, = answer.scene_edit.asset_choices
    assert (entity.semantic_name, entity.count, selection.entity_id, selection.asset_key) == (
        "mug",2,entity.entity_id,"model:49")
    assert len(calls)==1
    # Rotating the same template to a different catalogue removes, rather than
    # guessing a substitute for, a key absent from that snapshot.
    old = req.model_copy(update={"asset_catalog":original})
    assert not Draft202012Validator(p.build_understanding_request(old).schema).is_valid(message)
    for term in ("model:49", "mug", "cup@model:14", "banana@model:14"):
        mutated = creation(name="mug",key="model:49")
        mutated["se"]["o"][0]["t"]["ak"] = term
        assert not Draft202012Validator(schema).is_valid(mutated)


def test_earlier_inline_edit_still_replays_without_assigning_new_ids_or_distances():
    from robot_agent_brain.models.fusion_roles import expand_roles
    old = {"v":"u.roles.v11","s":"accepted","k":"scene_edit","se":{"o":[
        {"op":"add","t":{"n":"mug","c":"container","ct":2},"ak":"model:14"},
        {"op":"translate","t":{"use":1},"di":"left","me":"5 centimeters"}]}}
    projected = expand_roles(old, {}, [], [])["se"]
    assert projected["ch"] == [{"id":"e1","ak":"model:14"}]
    assert projected["o"][1]["t"] == projected["o"][0]["t"] == "e1"
    assert projected["o"][1]["me"]["oi"] == "op-2"
    assert old["se"]["o"][1]["me"] == "5 centimeters"


def test_state_reads_override_with_localized_reply_without_mutating():
    item = object_(1, "banana", metadata_ref="$DEMO_LIBRARY/2")
    item.components.append(SceneComponent(component_type="MeshRenderer", properties={"forceOverrideColor":"#800080"}))
    s=SceneConfig(scene_schema_version=1,scene_id=1, scene_version=4, scene_name="Test",objects=[item])
    before=deepcopy(s.model_dump())
    q=SceneQueryIntent(query_type="state",target="a",
        entities=[TaskEntity(entity_id="a",semantic_name="banana",category="fruit")])
    r=SceneQueryEngine().query(q,s)
    assert r.states[1]["color_hex"]=="#800080"
    assert "紫色" in r.reply and "purple" in query_reply(r)
    assert s.model_dump()==before


@pytest.mark.parametrize("measured",[None,0.,0.12])
def test_mechanism_query_does_not_guess_from_limits(measured):
    obj=object_(9, "drawer", category="articulated_object")
    driver={"role":"passive", "joint_sequence":{"model":["slide"]},"joint_limits":{"slide":[0,.21]}}
    if measured is not None:
        driver["now_joint_positions_rad"]={"slide":measured}
    obj.components.append(SceneComponent(component_type="RobotDriver",properties=driver))
    scene=SceneConfig(scene_schema_version=1,scene_id=1,scene_version=1,scene_name="Test",objects=[obj])
    q=SceneQueryIntent(query_type="state",target="a",entities=[
        TaskEntity(entity_id="a",semantic_name="drawer",category="articulated_object")])
    result=SceneQueryEngine().query(q,scene)
    assert result.states[9]["joints"]["slide"]["current"]==measured
    assert ("无法确定" in result.reply)==(measured is None)
    if measured is not None:
        assert ("已开启" if measured else "已关闭") in result.reply


@pytest.mark.parametrize("instruction,allow_replace",[
    ("把绿色的球换成蓝色",False),("把它换成#FFC0CB",False),
    ("Change the red parcel to yellow.",False),
    ("把球换成绿色的杯子",True),("Replace the blue box with a green cup",True),
    ("把杯子换成橙子",True),
])
def test_color_adjective_and_replacement_object_have_distinct_contracts(instruction,allow_replace):
    p,_=provider()
    request=TaskUnderstandingRequest(instruction=instruction,asset_catalog=known(),route_hint="scene_edit")
    stage=p.build_understanding_request(request)
    ops={b["properties"]["op"]["const"] for b in stage.schema["$defs"]["SceneEditIntent"]["anyOf"]}
    assert ("replace" in ops) == allow_replace and "update_properties" in ops


@pytest.mark.parametrize("instruction,region",[
    ("把它移到桌子左后角","left_back"),
    ("将最左侧的移到桌面右前方","right_front"),
    ("Move the left block to the upper right corner of the table.","right_front"),
    ("Shift it to the left rear of the desk.","left_back"),
    ("把它挪到台面中间","center"),
    ("把桌面左侧的球向后移一点",None),
    ("把它挪到桌面右前方的纸盒里",None),
    ("Move the mug to the right of the other mug.",None),
])
def test_single_landing_without_forcing_source_region_on_destination(instruction, region):
    p,_=provider()
    req=TaskUnderstandingRequest(instruction=instruction,asset_catalog=known(),route_hint="scene_edit")
    schema=p.build_understanding_request(req).schema
    branches=[x for x in schema["$defs"]["SceneEditIntent"]["anyOf"]
              if x["properties"]["op"]["const"]=="move_relative"]
    b, = branches
    assert "pl" in b["required"]
    assert not {"rl", "rf", "ph", "pe", "rg"}.intersection(b["properties"])
    landings = schema["$defs"]["PlacementGoal"]["anyOf"]
    target, = [b["properties"] for b in landings if "on" in b["properties"]["rl"]["enum"]]
    assert all("re" not in b["properties"] or b["properties"]["rl"]["enum"] == ["on"]
               for b in landings)
    assert "default" not in target.get("re", {})
    if region:
        assert region in target["re"]["enum"]
    assert "translate" in [a["properties"]["op"]["const"]
                           for a in schema["$defs"]["SceneEditIntent"]["anyOf"]]


def test_referent_marker_is_distinct_from_tags_and_wildcards():
    p,_=provider()
    req=TaskUnderstandingRequest(instruction="把它换成杯子",asset_catalog=known(),route_hint="scene_edit",
        scene_context={"focus_markers":{"dialogue_ref":["banana"],"dialogue_ref_set":["banana"]}})
    schema=p.build_understanding_request(req).schema
    choices=schema["$defs"]["TaskEntityWire"]["anyOf"]
    assert len(choices)==3
    for branch in choices:
        prop=branch["properties"]
        assert prop["co"]["const"] is False
        if prop["base"]["const"] in {"previous", "previous_set"}:
            assert prop["tg"]["maxItems"]==0
        else:
            assert prop["tg"].get("maxItems") != 0
        if prop["base"]["const"] == "previous_set":
            assert prop["ct"]["const"] == "all" and "ct" in branch["required"]


def test_concrete_edit_has_no_unrestricted_category_authority():
    p,_=provider()
    request=TaskUnderstandingRequest(instruction="删除所有香蕉",asset_catalog=known(),route_hint="scene_edit")
    stage=p.build_understanding_request(request)
    flag=stage.schema["$defs"]["TaskEntityWire"]["properties"]["co"]
    assert flag["const"] is False
    from robot_agent_brain.models.fusion_domains import validate_named_scope
    unsafe=TaskEntity(entity_id="a",semantic_name="banana",category="fruit",category_only=True)
    with pytest.raises(ValueError,match="category_conflict"):
        validate_named_scope([unsafe],known())
    category=unsafe.model_copy(update={"semantic_name":"fruit"})
    validate_named_scope([category],known())


def test_creation_count_is_finite_and_alias_is_a_hint_not_a_key_assignment():
    p,_=provider()
    stage=p.build_understanding_request(TaskUnderstandingRequest(instruction="加两个杯子",
        asset_catalog=known(),route_hint="scene_edit"))
    assert json.loads(stage.content)["mentioned_names"]=={"杯子":["mug"]}
    assert {"type": "string", "const": "all"} not in stage.schema["$defs"]["TaskEntityWire"]["properties"]["ct"]["anyOf"]


@pytest.mark.parametrize("route",["scene_edit","robot_task"])
@pytest.mark.parametrize("compact",[True,False])
def test_measurement_citations_are_verbatim_across_domains(route,compact):
    p,_=provider(compact=compact)
    stage=p.build_understanding_request(TaskUnderstandingRequest(
        instruction="向左移三厘米，再往前挪25mm",asset_catalog=known(),route_hint=route))
    if compact:
        assert stage.schema["$defs"]["MeasuredLength"]=={"type":"string","enum":["三厘米","25mm"]}
        return
    props=stage.schema["$defs"]["MeasuredLength"]["properties"]
    assert props["qp" if compact else "phrase"]["enum"]==["三厘米","25mm"]
    assert "向左移三厘米" in props["cs" if compact else "clause"]["enum"]
    assert "from_above" not in str(props)


def test_reading_current_omits_duplicate_original_and_robot_contract():
    p,_=provider()
    q=TaskUnderstandingRequest(instruction="怎么放的？", route_hint="scene_query",
        scene_context={"objects":[{"semantic_name":"banana"}],
           "robot_mode":"private","task_recipes":{"unrelated":"other"},
           "original_snapshot":{"objects":["private"]}})
    req=p.build_understanding_request(q)
    data=json.loads(req.content)
    assert data["scene_context"]=={"objects":[{"semantic_name":"banana"}]}


def test_nested_value_error_keeps_missing_or_incorrect_measurement_for_repair():
    value = {"v":ROLE_VERSION,"s":"accepted","k":"scene_edit","se":{
      "o":[{"op":"move_relative","t":{"n":"banana","c":"fruit","by":"any","ct":1},
            "pl":{"rf":{"n":"mug","c":"container","by":"any","ct":1},"rl":"right_of"}}]}}
    fixed=deepcopy(value)
    fixed["se"]["o"][0]["pl"]["of"]={"me":"5 cm","bs":"edge_to_edge"}
    p,calls=provider(value,fixed)
    out=p.understand_turn(TaskUnderstandingRequest(instruction="Move the banana to the right of the mug with a 5 cm gap",
        route_hint="scene_edit",asset_catalog=known()))
    assert len(calls)==2 and p.calls[-1]["retry_reason"]=="measurement_binding_invalid"
    assert out.scene_edit.operations[0].placement_offset.measurement.metres==.05
def test_simulation_acceptance_requires_all_motion_receipts_even_when_last_query():
    from robot_agent_brain.batch_oracle import confirmed_simulation, evaluate_turn
    from robot_agent_brain.batch_service import _check_expectation
    from robot_agent_brain.batch import BatchSession
    base = BatchSession(instructions=["mixed"], expected_outcome="simulation_completed")
    routes = ["robot_task", "scene_edit", "robot_task", "scene_query"]
    steps = [{"decomposition_kind": kind, "state": "completed", "executed": kind == "robot_task",
              "commits": int(kind != "scene_query")} for kind in routes]
    for i in (0, 2):
        steps[i]["execution"] = {"effect":"completed", "request_id": str(i), "command_ids":[1,2],
                                  "writeback_status":"committed", "not_run_command_ids":[]}
    result = {"outcome":"scene_updated", "executed":True,
              "metrics":{"steps":steps}, "commitReceipts":[{"status":"committed", "transactionID":str(i)}
                                                            for i in range(3)]}
    def oracle():
        return evaluate_turn(expected={"expected_routes":routes}, expected_outcome="simulation_completed",
                             result=result, before_scene={"scene_version":1}, after_scene={"scene_version":2})
    assert confirmed_simulation(result)
    assert _check_expectation(base, result, {})[0] == "passed"
    assert oracle()["status"] == "passed"
    steps[0]["execution"]["not_run_command_ids"] = [2]
    assert not confirmed_simulation(result)
    assert "simulation_commit_unconfirmed" in oracle()["errors"]
    steps[0]["execution"]["not_run_command_ids"] = []
    steps[2]["execution"]["request_id"] = "0"
    assert not confirmed_simulation(result)
    steps[2]["execution"]["request_id"] = "2"
    steps[2]["state"] = "not_run"
    assert not confirmed_simulation(result)
    steps[2]["state"] = "completed"
    result["commitReceipts"] = [{"status":"rejected", "transactionID":"t"}]
    assert not confirmed_simulation(result)


@pytest.mark.parametrize("message", [
    "加8到12个玩偶", "加十到十二个玩偶", "Create twenty-one to twenty-four blocks",
    "Make 2 to 3 blocks", "Add a tool 5 cm to the left", "再加一支或两支",
    "加至少5个零件", "Add 3 apples and 1 pear",
])
def test_non_scalar_counts_are_not_reinterpreted(message):
    from robot_agent_brain.models.literal_evidence import ClauseLiterals
    assert ClauseLiterals(message).single_count is None


def test_number_literal_agrees_between_quantity_and_group_size():
    from robot_agent_brain.models.literal_evidence import ClauseLiterals
    text = "Place twenty-one blocks 12 millimeters apart."
    literals = ClauseLiterals(text)
    assert literals.pools == [21]
    assert literals.single_count == 21


@pytest.mark.parametrize("plain,qualified,color", [
    ("盘子", "红盘子", "red"), ("盒子", "紫色的盒子", "purple"), ("bag", "black bag", "black"),
])
def test_qualified_role_evidence_does_not_change_the_unqualified_one(plain, qualified, color):
    from types import SimpleNamespace
    from robot_agent_brain.semantics.attribute_evidence import verify_attributes
    a = SimpleNamespace(entity_id="a", semantic_name="holder", aliases=[plain], color=None)
    b = SimpleNamespace(entity_id="b", semantic_name="holder", aliases=[qualified], color=color)
    payload = SimpleNamespace(entities=[a, b])
    request = SimpleNamespace(instruction=f"{plain}, {qualified}", route_hint="robot_task")
    assert verify_attributes(payload, request) is None
    a.color, b.color = color, None
    assert verify_attributes(payload, request) == "task_understanding_attribute_unbound"
