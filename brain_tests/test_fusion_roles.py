"""U owns meaning. The simulator binds typed role filters to this snapshot."""
from copy import deepcopy
import json

import pytest
from jsonschema import ValidationError

from robot_agent_brain.models.fusion_domains import decode_output
from robot_agent_brain.models.fusion_roles import VERSION
from robot_agent_brain.models.request_schema import explicit_exclusion_ids, explicit_scene_ids
from robot_agent_brain.models.task_understanding import TaskUnderstandingRequest
from robot_agent_brain.semantics.robot_language_binding import bind_omissions
from test_fusion_evidence import creation, known
from test_fusion_router import provider


def test_historical_query_ids_remain_readable_only_with_the_recorded_protocol():
    from robot_agent_brain.models.fusion_roles import expand_roles
    raw={"v":"u.roles.v9", "k":"scene_query","s":"accepted",
         "sq":{"qt":"members","t":"x","e":[{"id":"x","n":"widget","c":"object",
                                             "by":[{"rl":"lowest"}]}]}}
    out=expand_roles(raw,{},[],[])
    assert out["sq"]["t"]=="x"
    assert out["sq"]["r"]==[dict(su="x",sc="selection",rl="lowest")]
    new_schema=grammar("Which widget is lowest?", "scene_query").schema
    with pytest.raises(ValidationError):
        decode_output("scene_query",new_schema,raw,True)
    assert "by" in raw["sq"]["e"][0]


@pytest.mark.parametrize("text,denied", [
    ("把玩具放到箱子里，别关了", "close"),
    ("拿起小瓶子，不用打开它", "open"),
    ("Put the parcel inside without closing it.", "close"),
    ("Pick up the scarf but don't release it.", "release"),
])
def test_negative_modifier_is_subtractive_in_the_protocol(text, denied):
    from robot_agent_brain.semantics.action_language import motion_conflict
    assert not motion_conflict(text, {"R"})
    operators = [branch["properties"]["op"] for branch in
                 grammar(text).schema["$defs"]["RobotOperationWire"]["anyOf"]]
    allowed = {kind for op in operators for kind in op.get("enum", [op.get("const")])}
    assert denied not in allowed and {"pick_and_place", "grasp"} <= allowed


@pytest.mark.parametrize("text", [
    "不要打开", "不要把物体放进柜子", "Don't close it", "别动机械臂",
    "拿起这个但不要碰另外一个", "Don't put anything into the drawer.",
])
def test_a_veto_alone_is_not_a_request_for_motion(text):
    from robot_agent_brain.semantics.action_language import motion_conflict
    assert motion_conflict(text, {"R"})


def test_local_reuse_requires_all_operands_named_and_no_cross_turn_refs():
    from types import SimpleNamespace as Row
    from robot_agent_brain.semantics.robot_language_binding import self_contained_roles
    tray, tool = [Row(entity_id=name, aliases=[name], semantic_name=name, dialogue_ref=False,
                      dialogue_ref_set=False) for name in ("bin", "tool")]
    intent = Row(entities=[tray, tool], operations=[
        Row(source="tool", destination="bin", target=None, reference=None),
        Row(source=None, destination=None, target="bin", reference=None)])
    assert self_contained_roles(intent, "Place the tool into the bin and close it.")
    assert not self_contained_roles(intent, "Place it inside the bin and close it.")
    tool.dialogue_ref = True
    assert not self_contained_roles(intent, "Place the tool into the bin and close it.")


def grammar(text="Pick up the tools.", route="robot_task"):
    service, _ = provider()
    return service.build_understanding_request(TaskUnderstandingRequest(
        instruction=text, route_hint=route, asset_catalog=None if route=="robot_task" else known()))


@pytest.mark.parametrize("text", ["拿起另一把扳手", "Pick up the other spanner"])
def test_robot_selection_can_exclude_a_focus_without_assigning_a_side(text):
    from robot_agent_brain.models.fusion_roles import parse_turn
    client, _ = provider()
    prior = ["Move the rightmost spanner to the front."]
    stage = client.build_understanding_request(TaskUnderstandingRequest(
        instruction=text, task_memory=prior, route_hint="robot_task"))
    content = json.loads(stage.content)
    assert list(content) == ["task_memory", "instruction"]
    assert content["task_memory"] == prior and content["instruction"] == text
    raw = {"v":VERSION, "k":"robot_task", "s":"accepted",
           "e":[{"id":"m", "n":"spanner", "al":["扳手" if not text.isascii() else "spanner"],
                 "c":"object", "base":"except_focus", "ct":1}],
           "o":[{"op":"grasp", "t":"m", "dp":[]}]}
    turn = parse_turn(decode_output("robot_task", stage.schema, raw, True), text,
                      explicit_roles=True)
    assert turn.focus_complements == ["m"]
    assert not turn.task_intent.spatial_relations


@pytest.mark.parametrize("text", ["把最左边的杯子改成蓝色。", "Make the leftmost mug blue."])
def test_requested_paint_does_not_grant_arbitrary_old_colors(text):
    from jsonschema import Draft202012Validator
    schema = grammar(text, "scene_edit").schema
    data = {"v":VERSION, "k":"scene_edit", "s":"accepted", "se":{"o":[{
        "op":"update_properties", "t":{"n":"mug","c":"container","cl":None,
                                       "by":[{"rl":"leftmost"}],"ct":1},
        "p":{"color":"#0000FF"}}]}}
    validator = Draft202012Validator(schema)
    validator.validate(data)
    op = data["se"]["o"][0]
    op["t"]["cl"] = "#FF0000"
    assert not validator.is_valid(data)
    op["t"]["cl"] = None
    op["p"]["color"] = "yellow"
    assert not validator.is_valid(data)


@pytest.mark.parametrize("route,text", [
    ("scene_edit", "Add a yellow mug behind the red banana."),
    ("scene_query", "How many yellow mugs are near the red banana?"),
    ("robot_task", "把黄色的杯子放到红色香蕉旁。"),
])
def test_palette_is_shared_evidence_across_roles_and_never_assigned_by_order(route, text):
    from jsonschema import Draft202012Validator
    schema = grammar(text, route).schema
    role = schema["$defs"]["TaskEntityWire"]
    for branch in role.get("anyOf", [role]):
        cl = branch["properties"]["cl"]
        allowed = Draft202012Validator(cl).is_valid
        assert allowed("red") and allowed("#FFFF00") and allowed(None)
        assert not allowed("blue") and not allowed("#0000FF")


def test_explicit_hex_remains_exact_and_does_not_become_a_palette_family():
    from jsonschema import Draft202012Validator
    schema = grammar("Add a mug in #00ab22ff", "scene_edit").schema
    allowed = Draft202012Validator(schema["$defs"]["NewRole"]["properties"]["cl"]).is_valid
    assert allowed("#00AB22FF") and allowed("#00ab22ff")
    assert not allowed("#00AB22") and not allowed("green")


def test_one_exclusion_cannot_also_authorize_previous_focus_subtraction():
    from robot_agent_brain.models.fusion_roles import may_change_members
    assert not may_change_members("Repaint the cups other than the tall one.")
    assert may_change_members("Repaint the other cups.")
    assert may_change_members("Of the remaining cups, choose all except the blue one.")


@pytest.mark.parametrize("words,base", [
    ("把其余的物体涂成绿色", "remaining"),
    ("Recolour the other objects green.", "remaining"),
    ("另外把全部物体改成绿色", "including_previous"),
])
def test_scope_menu_does_not_apply_an_exclusion_or_change_colour_before_u(words, base):
    from robot_agent_brain.models.fusion_roles import parse_turn

    client, _ = provider()
    req = TaskUnderstandingRequest(
        instruction=words, route_hint="scene_edit", asset_catalog=known(),
        scene_context={"except_focus": {"excluded_counts": {"banana": 1}}},
    )
    stage = client.build_understanding_request(req)
    payload = json.loads(stage.content)
    assert payload["candidate_scopes"]["previous_selection"] == {"banana": 1}
    assert "except_focus" not in payload["scene_context"]
    assert client.build_understanding_request(req).content == stage.content
    raw = {"v":VERSION, "k":"scene_edit", "s":"accepted", "se":{"o":[{"op":"update_properties",
           "t":{"n":"banana","c":"fruit","cl":None,"by":"any","ct":"all","base":base},"p":{"color":"green"}}]}}
    turn = parse_turn(decode_output("scene_edit", stage.schema, raw, True), words)
    assert turn.focus_complements == ([turn.scene_edit.operations[0].target] if base == "remaining" else [])
    entity, = turn.scene_edit.entities
    assert entity.all_available and entity.color is None
    assert turn.scene_edit.operations[0].properties["color"] == "green"


@pytest.mark.parametrize("domain,words", [
    ("scene_edit", "把除了绿色以外的所有苹果变成白色"),
    ("scene_query", "Count all apples except the green ones."),
    ("robot_task", "Pick up all apples except the green ones."),
])
def test_negative_colour_binds_on_current_snapshot_in_all_three_domains(domain, words):
    from robot_agent_brain.models.fusion_roles import parse_turn
    from robot_agent_brain.semantics.role_exclusions import bind_omissions
    from test_recolored_selection import item, scene_, GREEN
    from test_transfer_category import fixture

    _, catalog = fixture()
    client, _ = provider()
    req = TaskUnderstandingRequest(instruction=words, route_hint=domain,
                                   asset_catalog=None if domain == "robot_task" else catalog)
    stage = client.build_understanding_request(req)
    entity = {"id":"a", "n":"apple", "c":"fruit", "ct":"all", "by":[{"om":{"cl":"green"}}]}
    data = {"v":VERSION, "k":domain, "s":"accepted"}
    if domain == "scene_edit":
        entity.pop("id")
        entity["cl"]=None
        data["se"] = {"o":[{"op":"update_properties","t":entity,"p":{"color":"white"}}]}
    elif domain == "robot_task":
        entity["al"] = ["apples"]
        data.update(e=[entity], o=[{"op":"grasp","t":"a","dp":[]}])
    else:
        data["sq"] = {"qt":"count","t":{"cl":None, **{k:v for k,v in entity.items() if k!="id"}}}
    turn = parse_turn(decode_output(domain, stage.schema, data, True), words)
    roles = (turn.scene_edit or turn.scene_query or turn.task_intent).entities
    def select(left, right):
        snapshot = scene_(item(31, -.1, colour=left), item(32, .2, colour=right),
                          item(33, .4, "cup", "cup", "container", GREEN))
        return bind_omissions(turn, roles, catalog, snapshot)[0].exclude_scene_object_ids

    assert select(GREEN, None) == [31]
    assert select(None, GREEN) == [32]
    with pytest.raises(ValueError, match="grounding_missing"):
        select(None, None)
    assert not roles[0].exclude_scene_object_ids
    assert roles[0].color is None
    assert turn.role_exclusions[roles[0].entity_id][0].cl == "green"


def test_creation_cannot_carry_an_exclusion_and_older_adds_preserve_their_asset_key():
    from robot_agent_brain.models.fusion_roles import expand_roles, parse_turn
    from robot_agent_brain.semantics.role_exclusions import bind_omissions
    from test_transfer_category import fixture
    scene, catalog = fixture()
    old = {"v":"u.roles.v7", "k":"scene_edit", "s":"accepted", "se":{
        "e":[{"id":"a","n":"apple","c":"fruit","ct":1}],
        "o":[{"op":"add","t":"a","ak":"model:1"}]}}
    assert expand_roles(old, {}, [], [])["se"]["ch"] == [{"id":"a","ak":"model:1"}]
    words = "Add an apple except the leftmost one."
    client, _ = provider()
    schema = client.build_understanding_request(TaskUnderstandingRequest(
        instruction=words, route_hint="scene_edit", asset_catalog=catalog)).schema
    fresh = creation(name="apple",key="model:1")
    fresh["se"]["o"][0]["t"]["by"] = [{"om":{"rl":"leftmost"}}]
    with pytest.raises(ValidationError):
        decode_output("scene_edit", schema, fresh, True)
    from types import SimpleNamespace
    unsafe = SimpleNamespace(role_exclusions={"a":["apple"]},
            scene_edit=SimpleNamespace(operations=[SimpleNamespace(operation="add",target="a")]))
    with pytest.raises(ValueError, match="exclusion requires an existing target"):
        bind_omissions(unsafe, [], catalog, scene)


def test_attribute_evidence_accepts_explicit_negative_filter_without_reparsing_polarity():
    from robot_agent_brain.contracts.turn import ExcludedColor
    from robot_agent_brain.semantics.attribute_evidence import verify_attributes
    from types import SimpleNamespace
    from test_transfer_category import fixture
    _, catalog = fixture()
    role = SimpleNamespace(entity_id="a", semantic_name="apple", color=None)
    payload = SimpleNamespace(entities=[role])
    for words in ("Exclude the green apples", "Leave out the green apples", "保留绿色苹果不动"):
        req = SimpleNamespace(instruction=words, route_hint="scene_edit", asset_catalog=catalog)
        assert verify_attributes(payload, req) == "task_understanding_attribute_unbound"
        assert verify_attributes(payload, req, {"a": [ExcludedColor(cl="green")]}) is None
        assert verify_attributes(payload, req, {"b": [ExcludedColor(cl="green")]}) == "task_understanding_attribute_unbound"


def grasp():
    return {"v":VERSION, "k":"robot_task", "s":"accepted",
            "e":[{"id":"s","n":"tool","c":"tool","al":["tools"],"ct":"all"}],
            "o":[{"op":"grasp","t":"s","dp":[]}]}


@pytest.mark.parametrize("word,ct,qm,unlimited", [
    (1,1,"single",False), (3,3,"all",False), ("all",1,"all",True), ({"pool":4},4,"candidate_pool",False)
])
def test_cardinality_has_one_source_across_language_roles(word,ct,qm,unlimited):
    stage = grammar("Pick up the frontmost of four tools." if isinstance(word, dict) else "Pick up the tools.")
    raw = grasp()
    raw["e"][0]["ct"] = word
    expect = deepcopy(raw)
    obj, = decode_output("robot_task",stage.schema,raw,True)["entities"]
    assert raw==expect
    assert (obj.get("count",1),obj.get("quantity_mode","single"),obj.get("all_available",False))==(ct,qm,unlimited)
    assert not obj.get("select_count_from_candidates")
    assert not {"aa","qm","sf","co"} & stage.schema["$defs"]["TaskEntityWire"]["properties"].keys()
    assert "quantity_mode" not in stage.prompt and "select_count_from_candidates" not in stage.prompt
    assert "co=true" not in stage.prompt and VERSION in stage.prompt
    assert '"material_or_style":"tg"' in stage.prompt
    assert '"noun_quote":"al"' in stage.prompt
    assert 'u.compact.v1' not in stage.prompt and '"qm"' not in stage.prompt
    import json
    sample = json.loads(stage.prompt.splitlines()[-1])
    ex = decode_output("robot_task", stage.schema, sample, True)
    assert ex["entities"][0].get("count", 1) == 1
    assert sample["e"][0]["ct"] == 1
    assert ex["entities"][0]["entity_id"] == ex["operations"][0]["source"] == ex["relations"][0]["subject"]


@pytest.mark.parametrize("update", [
    {"ct":None}, {"ct":0}, {"ct":True}, {"ct":"3"}, {"ct":{"pool":0}}, {"ct":{"pool":1,"all":True}},
    {"ct":[]}, {"aa":True}, {"co":False}, {"qm":"single"}, {"sf":False}, {"al":[]}, {"om":[]}
])
def test_no_field_dropped_to_rescue_invalid_output(update):
    stage = grammar()
    raw = grasp()
    raw["e"][0].update(update)
    before=deepcopy(raw)
    with pytest.raises(ValidationError):
        decode_output("robot_task",stage.schema,raw,True)
    assert raw==before


@pytest.mark.parametrize("phrase, expected", [
    ("把最左边的物体放到最右边那个前面五厘米", []),
    ("Move the last one to 20 cm behind object #12", []),
    ("拿中间那个", []), ("第三个，转90度", []),
    ("拿起这4个物体里最高的", [4]), ("从六个当中选出最近的", [6]),
    ("Take the shortest of twenty-three posts.", [23]),
    ("Select the backmost of four.", [4]),
])
def test_rank_is_not_evidence_of_pool_size(phrase, expected):
    from robot_agent_brain.models.literal_evidence import ClauseLiterals
    assert ClauseLiterals(phrase).pools == expected
    raw = grasp()
    raw["e"][0]["ct"] = {"pool": 2}
    with pytest.raises(ValidationError):
        decode_output("robot_task", grammar(phrase).schema, raw, True)


def test_role_schema_rejects_missing_count_and_old_wire():
    stage=grammar()
    raw=grasp()
    for case in (dict(raw,v="u.compact.v1"), dict(raw,v="u.roles.v3"), deepcopy(raw)):
        if case["v"]==VERSION:
            del case["e"][0]["ct"]
        with pytest.raises(ValidationError):
            decode_output("robot_task",stage.schema,case,True)


def test_no_live_legacy_repairs_including_clarification(monkeypatch):
    from robot_agent_brain.models import qwen_http as adapter
    def legacy(*args, **kwargs):
        raise AssertionError("a legacy interpreter was called")
    monkeypatch.setattr(adapter.legacy_understanding, "adapt", legacy)
    for module in (adapter, adapter.legacy_understanding):
        for name in dir(module):
            if name.startswith("_repair_") or name=="_normalize_recovery_comparative_selection":
                monkeypatch.setattr(module,name,legacy)
    unclear = {"v":VERSION,"s":"clarification_required","q":"Which variant?","k":"scene_edit"}
    client,calls=provider(unclear,creation(count=3))
    req=TaskUnderstandingRequest(instruction="Add three bananas",route_hint="scene_edit",asset_catalog=known())
    assert client.understand_turn(req).status=="clarification_required"
    result=client.understand_turn(req)
    assert result.scene_edit.entities[0].count==3 and len(calls)==2
    assert client.calls[-1]["wire_protocol"]==VERSION


def test_transfer_has_one_destination_and_relation_owner():
    stage=grammar("Put the leftmost of two pens inside the box")
    sample=json.loads(stage.prompt.splitlines()[-1])
    original=deepcopy(sample)
    result=decode_output("robot_task", stage.schema, sample, True)
    assert sample==original
    op,=result["operations"]
    assert op["destination"]==op["placement_target"]["reference"]=="b"
    assert result["relations"][0]["subject"]==op["source"]=="a"
    for new in [dict(r=[]), dict(o=[{**sample['o'][0],"pt":{"ki":"container_interior","rf":"b"}}])]:
        with pytest.raises(ValidationError):
            decode_output("robot_task",stage.schema, {**sample,**new}, True)


@pytest.mark.parametrize("selector", [
    {"rl":"rightmost","rf":"missing"}, {"rl":"nearest"}, {"rl":"on","rf":None},
    {"rl":"near","rf":""}, {"rl":"left","su":"a"}])
def test_selection_never_accepts_cross_role_alias_or_wrong_arity(selector):
    raw=grasp()
    raw["e"][0]["by"]=[selector]
    with pytest.raises(ValidationError):
        decode_output("robot_task",grammar().schema,raw,True)


def test_unqualified_transfer_is_not_permission_to_operate_on_all_instances():
    stage=grammar("把水果放进容器")
    sample=json.loads(stage.prompt.splitlines()[-1])
    sample["e"][0].pop("by")
    sample["e"][0].update(n="fruit",c="fruit",al=["水果"],ct="auto")
    sample["e"][1].update(n="container",c="container",al=["容器"],ct="auto")
    client,_=provider(sample)
    turn=client.understand_turn(TaskUnderstandingRequest(instruction="把水果放进容器",route_hint="robot_task"))
    assert turn.implicit_quantities==["a","b"]
    from robot_agent_brain.semantics.robot_language_binding import bind_language_roles
    sample_catalog=known()
    catalog=sample_catalog.model_copy(update={"models": tuple(
        row.model_copy(update={"category":c})
        for row,c in zip(sample_catalog.models, ["fruit","container"])
    )})
    result=bind_language_roles(turn,{},turn.instruction,catalog,{})
    src,dst=result.task_intent.entities
    assert src.category_only and src.all_available and not dst.all_available
    for e in sample["e"]:
        e.update(ct="all")
    with pytest.raises(ValidationError):
        decode_output("robot_task",stage.schema,sample,True)


def test_context_only_projects_usable_handles_not_transaction_proof():
    from robot_agent_brain.models.fusion_domains import scene_payload
    data={"objects":[{"id":8}],"scene_identity":[1,11,34],"focus":{
        "f1":{"ids":[8],"role":"focus","turn_id":"private"}}}
    assert scene_payload(data,"What is on the table?")=={"objects":[{"id":8}]}
    assert scene_payload(data,"它呢？")["focus"]=={"f1":{"ids":[8],"role":"focus"}}
    assert "turn_id" in data["focus"]["f1"]


def test_two_occurrences_of_one_type_cannot_borrow_quantity():
    raw=creation(count=2)
    edit=raw["se"]
    edit["o"].append(dict(edit["o"][0], t=dict(edit["o"][0]["t"],ct=3)))
    data=decode_output("scene_edit",grammar("Add two bananas and three bananas","scene_edit").schema,raw,True)
    assert [(e["entity_id"],e["count"]) for e in data["scene_edit"]["entities"]]==[("e1",2),("e2",3)]


@pytest.mark.parametrize("literal", ["#33AA01","#000001","#22aa0033","#123abc","＃3377cc"])
def test_colour_literal_is_not_numeric_identity_authority(literal):
    assert explicit_scene_ids(f"Paint #8 {literal} except #11")=={8,11}
    assert explicit_exclusion_ids(f"except #11 and {literal}")=={11}


def test_omissions_are_role_scoped_and_independent_of_word_order():
    from test_transfer_category import fixture
    scene,catalog=fixture()
    raw={"v":VERSION,"k":"scene_query","s":"accepted",
         "sq":{"qt":"count","t":{"n":"fruit","c":"fruit","cl":None,"by":[{"om":"banana"}]},
               "rf":{"n":"apple","c":"fruit","cl":None,"by":"any"}}}
    client,_=provider(raw)
    req=TaskUnderstandingRequest(instruction="Count the fruit on the apple without bananas.",
                                 asset_catalog=catalog, route_hint="scene_query")
    result=client.understand_turn(req)
    assert result.role_exclusions == {"q":["banana"]}
    result.instruction = "unavailable"
    g,anchor=bind_omissions(result,result.scene_query.entities,catalog,scene)
    assert g.exclude_scene_object_ids == [8] and anchor.exclude_scene_object_ids == []
    assert result.scene_query.reference=="ref1"
    assert not result.scene_query.entities[0].exclude_scene_object_ids
    assert json.loads(result.model_dump_json())["role_exclusions"] == {"q":["banana"]}
