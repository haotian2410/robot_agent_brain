"""The model describes a layout once. Counts, group members and slots agree."""
from copy import deepcopy
import json

import pytest
from jsonschema import Draft202012Validator, ValidationError

from robot_agent_brain.models.fusion_domains import decode_output
from robot_agent_brain.models.layout_roles import VERSION
from robot_agent_brain.models.qwen_http import QwenProviderError
from robot_agent_brain.models.task_understanding import TaskUnderstandingRequest
from test_fusion_evidence import known
from test_fusion_router import provider


def sample(items, op="create"):
    if isinstance(items, dict) and items.get("mo"):
        items.setdefault("c", None)
        if items["mo"] != "single":
            items.setdefault("nd", None)
    return {"v":VERSION,"k":"scene_layout","s":"accepted",
            "at":{"ai":"arr-1","op":op,"bs":"current","pn":{"ki":"line","ax":"row"},
                  "it":items,"re":{"ki":"surface_region","sv":"table","yd":"any"},
                  "sp":{"mo":"auto","ao":True}}}


def request(instruction="Arrange some pieces", **kwargs):
    return TaskUnderstandingRequest(instruction=instruction,asset_catalog=known(),
                                    route_hint="scene_layout", **kwargs)


@pytest.mark.parametrize("basis", ["current", "original"])
def test_region_binds_names_from_the_same_snapshot_as_members(basis):
    q, _ = provider()
    context = {"basis": basis, "primary_table_object_id": 5, "objects": [
        {"object_id": 5, "semantic_name": "table", "object_name": "WorkTable"},
        {"object_id": 7, "semantic_name": "mug", "object_name": "SpringCup"},
        {"object_id": 8, "semantic_name": "banana", "object_name": "$LIBRARY_SERVER/19"},
        {"object_id": 9, "semantic_name": "camera", "category":"sensor"},
        {"object_id": 10, "object_name":"SomeLight"},
    ]}
    def schema(text):
        result = q.build_understanding_request(request(text,scene_context=context)).schema
        Draft202012Validator.check_schema(result)
        return Draft202012Validator(result["$defs"]["ArrangementRegion"])
    check = schema("围着杯子排一圈")
    base = {"ki":"around", "sv":"table", "ah":"mug"}
    assert check.is_valid(base)
    assert check.is_valid(dict(base,ah="SpringCup"))
    for bad in ("table","5","WorkTable","camera","7","$LIBRARY_SERVER/19","unobserved","SomeLight"):
        assert not check.is_valid(dict(base,ah=bad))
    assert not check.is_valid(dict(base,sv="$LIBRARY_SERVER/19"))
    assert not check.is_valid(dict(base,mg=.18))
    assert not check.is_valid(dict(ki="surface_region",sv="table",yd="center"))
    measured = schema("围着对象编号7排一圈，边距12厘米")
    assert measured.is_valid(dict(base,ah="7",mg=.12))
    assert schema("在桌子中心排一列").is_valid(dict(ki="surface_region",sv="table",yd="center"))


def test_empty_layout_can_use_the_table_but_has_no_invented_anchor():
    q, _ = provider()
    schema = q.build_understanding_request(request()).schema
    check = Draft202012Validator(schema["$defs"]["ArrangementRegion"])
    assert check.is_valid(dict(ki="surface_region",sv="table",yd="any"))
    assert not check.is_valid(dict(ki="around",sv="table",ah="fake"))


def test_group_is_a_reference_not_a_second_list_of_members_or_counts():
    msg = sample("previous_group", "rearrange")
    req = request("把它们从左到右排成一行 [dialogue_ref_set=banana,mug]",
                  layout_operation_hint="rearrange", scene_context={
                      "focused_member_counts":{"banana":2,"mug":1},
                      "focus_markers":{"dialogue_ref_set":["banana","mug"]},
                      "focus":{"opaque":{"names":["banana","banana","mug"],"ids":[11,14,12]}}})
    q, calls = provider(msg)
    stage = q.build_understanding_request(req)
    assert "opaque" not in stage.content and "[dialogue_" not in stage.content
    Draft202012Validator.check_schema(stage.schema)
    for key,value in (("mb",[]),("ls",[]),("it",{}),("op","create")):
        assert not Draft202012Validator(stage.schema).is_valid(
            dict(msg, at={**msg["at"], key:value}))
    with pytest.raises(ValueError,match="previous_group_unavailable"):
        decode_output("scene_layout",stage.schema,msg,True)
    spec = q.understand_turn(req).arrangement_spec
    assert spec.items.requested_count == 3
    assert [(e.semantic_name,e.count) for e in spec.members] == [("banana",2),("mug",1)]
    assert all(e.dialogue_ref_set and not e.scene_object_ids for e in spec.members)
    assert len(calls)==1
    plain = q.build_understanding_request(request("Arrange a group"))
    assert not Draft202012Validator(plain.schema).is_valid(msg)


def test_unknown_count_requests_input_and_is_not_one_object():
    msg = sample({"via":"missing"})
    turn = provider(msg)[0].understand_turn(request("用零件围一个圈"))
    assert turn.status=="clarification_required" and "多少" in turn.clarification_question
    assert turn.arrangement_spec is None


@pytest.mark.parametrize("instruction,items,count",[
    ("Use four bananas in a row",dict(via="given",mo="single",rc=4,
                                     **{"as":[{"ay":"banana"}]}),4),
    ("用一些香蕉排成一行",dict(via="delegated",mo="single",rc=8,
                                **{"as":[{"ay":"banana"}]}),8),
    ("Arrange two mugs and three bananas",dict(via="given",mo="counts",
                              **{"as":[{"ay":"mug","ct":2},{"ay":"banana","ct":3}]}),5)
])
def test_single_owner_of_a_layout_quantity(instruction,items,count):
    msg = sample(items)
    q, calls = provider(msg)
    req = request(instruction)
    spec = q.understand_turn(req).arrangement_spec
    assert spec.items.requested_count == sum(a.count for a in spec.items.assets) == count
    assert spec.items.auto_count == (items["via"] == "delegated")
    assert len(calls) == 1
    bad = deepcopy(msg)
    fields = bad["at"]["it"]
    if fields["mo"] == "single":
        fields["as"][0]["ct"] = 1
    else:
        fields["rc"] = 1
    assert not Draft202012Validator(q.build_understanding_request(req).schema).is_valid(bad)


def test_grid_count_cannot_be_claimed_without_a_grid():
    msg = sample({"via":"grid","mo":"single","as":[{"ay":"banana"}]})
    with pytest.raises(QwenProviderError,match="grid_dimensions_required"):
        provider(msg, msg)[0].understand_turn(request("Use some fruit"))
    msg["at"]["pn"] = {"ki":"grid", "rw":2, "cx":3}
    req = request("用香蕉摆两行三列")
    q,_ = provider(msg)
    assert q.understand_turn(req).arrangement_spec.items.requested_count == 6
    msg["at"]["it"]["rc"] = 6
    assert not Draft202012Validator(q.build_understanding_request(req).schema).is_valid(msg)


def test_mixed_inventory_summary_identifies_alternatives_without_supplied_ids():
    from robot_agent_brain.models.layout_roles import inventory_summary
    mixed = [("utensil", 10), ("tool", 11), ("utensil", 14)]
    assert inventory_summary({"previous:all": mixed,
                              "previous:asset:utensil": [mixed[0], mixed[2]]}) == {
        "previous:all": {"count": 3, "by_asset": {"utensil": 2, "tool": 1}},
        "previous:asset:utensil": 2}


def test_grid_dimensions_are_structured_even_when_automatic():
    msg = sample({"via":"given", "mo":"single", "as":[{"ay":"banana"}], "rc":6})
    msg["at"]["pn"] = {"ki":"grid", "rw":None, "cx":None}
    req = request("Arrange 6 bananas in a grid")
    schema = provider(msg)[0].build_understanding_request(req).schema
    Draft202012Validator(schema).validate(msg)
    msg["at"]["pn"] = {"ki":"grid", "de":"2 rows of 3"}
    with pytest.raises(ValidationError):
        Draft202012Validator(schema).validate(msg)


def test_distinct_user_quota_must_still_match_grid():
    msg = sample({"via":"given", "mo":"single", "as":[{"ay":"banana"}], "rc":5})
    msg["at"]["pn"] = {"ki":"grid", "rw":2, "cx":3}
    with pytest.raises(QwenProviderError, match="count_conflict"):
        provider(msg)[0].understand_turn(request("用5根香蕉摆2行3列"))


def test_historical_inline_edits_still_expand_as_v13():
    from robot_agent_brain.models.fusion_roles import expand_roles
    raw = {"v":"u.roles.v13","s":"accepted","k":"scene_edit","se":{"o":[
        {"op":"add","t":{"ak":"banana@model:2","ct":2}}]}}
    projected = expand_roles(raw, {}, [], [])
    assert projected["se"]["ch"] == [{"id":"e1","ak":"model:2"}]
    assert projected["se"]["e"][0]["ct"] == 2


def test_named_layout_counts_are_the_member_declarations(monkeypatch):
    from robot_agent_brain.semantics import layout_membership, layout_selection
    def old_parser(*args, **kwargs):
        raise AssertionError("the sealed decoder must not parse the clause a second time")

    monkeypatch.setattr(layout_membership, "preserve_ordering", old_parser)
    monkeypatch.setattr(layout_selection, "selection_evidence", old_parser)
    items = {"via": "existing", "as": [{"ay": "banana", "ct": 3}, {"ay": "mug", "ct": 1}]}
    msg = sample(items, "rearrange")
    req = request("按从左到右顺序排列这三根香蕉和杯子")
    provider_, calls = provider(msg)
    stage = provider_.build_understanding_request(req)
    validator = Draft202012Validator(stage.schema)
    for forbidden in ({"it": dict(items, rc=4)}, {"mb": []}, {"op": "create"},
                      {"it": dict(items, uq=["mug", "banana", "banana"])},
                      {"it": dict(items, **{"as": [{"ay":"banana","ct":3,"si":[7]}]})}):
        altered = dict(msg, at={**msg["at"], **forbidden})
        with pytest.raises((ValueError, ValidationError)):
            decode_output("scene_layout", stage.schema, altered, True)
    assert validator.is_valid(msg)
    spec = provider_.understand_turn(req).arrangement_spec
    assert len(calls) == 1
    assert [(e.semantic_name, e.count) for e in spec.members] == [("banana", 3), ("mug", 1)]
    assert [a.count for a in spec.items.assets] == [3, 1] and spec.items.requested_count == 4
    assert not any(m.all_available for m in spec.members)


@pytest.mark.parametrize("ref,want", [("table:class:fruit", [3, 4]), ("scene:asset:banana", [3, 4, 5])])
def test_inventory_uses_snapshot_not_model_counts_or_a_new_language_match(ref, want):
    msg = sample(ref, "rearrange")
    q, _ = provider(msg)
    context = {"primary_table_object_id": 1, "objects": [
        {"object_id": oid, "semantic_name": "banana", "category":"fruit", "support":table}
        for oid,table in [(3,1), (4,1), (5,2)]]}
    req = request("Rearrange the whole set", scene_context=context)
    spec = q.understand_turn(req).arrangement_spec
    assert spec.items.requested_count == len(want)
    assert spec.members[0].scene_object_ids == want
    assert spec.items.sequence == ["banana"] * len(want)
    schema = q.build_understanding_request(req).schema
    with pytest.raises(ValueError, match="inventory_unavailable"):
        decode_output("scene_layout", schema, msg, True, layout_context={})
    invalid = deepcopy(msg)
    invalid["at"]["it"] = "scene:class:robots"
    assert not Draft202012Validator(schema).is_valid(invalid)


def test_registered_layout_uses_its_exact_slot_order():
    msg = sample("registered", "rearrange")
    q, _ = provider(msg)
    req = request("Rearrange my last row", scene_context={"arrangements": [{
        "arrangement_id": "arr-1", "members_complete": True, "slots": [
            {"object_id": i, "asset_alias": n} for i,n in enumerate(["banana","mug","banana"], 8)]}]})
    spec = q.understand_turn(req).arrangement_spec
    assert spec.items.sequence == ["banana", "mug", "banana"] and not spec.members


def test_current_and_original_snapshots_cannot_be_interchanged():
    msg = sample("scene:asset:banana", "rearrange")
    original = deepcopy(msg)
    original["at"]["bs"] = "original"
    q,_ = provider(original, msg)
    def scoped(basis, first):
        return request("在原始场景把香蕉摆成一排" if basis == "original" else "把香蕉排成一排",
                       scene_context={"basis":basis, "objects":[
                           {"object_id":i,"semantic_name":"banana"} for i in [first,first+1]]})
    now, then = scoped("current", 11), scoped("original", 3)
    assert not Draft202012Validator(q.build_understanding_request(now).schema).is_valid(original)
    assert not Draft202012Validator(q.build_understanding_request(then).schema).is_valid(msg)
    assert q.understand_turn(then).arrangement_spec.members[0].scene_object_ids == [3,4]
    assert q.understand_turn(now).arrangement_spec.members[0].scene_object_ids == [11,12]


def test_previous_group_subsets_do_not_include_unrelated_identical_objects():
    msg = sample("previous:asset:banana", "rearrange")
    context = {"objects": [{"object_id": oid, "semantic_name": name}
                           for oid, name in [(7,"banana"),(8,"banana"),(9,"mug"),(10,"banana")]],
               "focus": {"server-only": {"ids":[8,9,10], "current":True,
                                          "names":["banana","mug","banana"]}}}
    req = request("From the last group, arrange the bananas", scene_context=context)
    q, _ = provider(msg)
    public = json.loads(q.build_understanding_request(req).content)["scene_context"]
    assert [obj["object_id"] for obj in public["objects"] if obj.get("in_previous_selection")] == [8,9,10]
    assert not any("in_previous_selection" in obj for obj in req.scene_context["objects"])
    assert q.understand_turn(req).arrangement_spec.members[0].scene_object_ids == [8,10]
    whole = sample("previous:all", "rearrange")
    assert provider(whole)[0].understand_turn(req).arrangement_spec.items.sequence == ["banana","mug","banana"]
    context["objects"].pop()
    stale = q.build_understanding_request(request("Rearrange them", scene_context=context))
    assert not Draft202012Validator(stale.schema).is_valid(msg)
    assert not Draft202012Validator(stale.schema).is_valid(whole)


def test_number_words_are_unassigned_candidates_and_order_is_explicit():
    q, _ = provider({})
    form = q.build_understanding_request(request("Arrange two mugs and three bananas in a line."))
    validator = Draft202012Validator(form.schema)
    for n in (1, 2, 3, 17):
        msg = sample({"via":"given", "mo":"single", "as":[{"ay":"mug"}], "rc":n})
        assert validator.is_valid(msg) == (n in {2, 3})
        del msg["at"]["pn"]["ax"]
        assert not validator.is_valid(msg)


def test_filter_belongs_only_to_its_member_and_can_only_use_a_real_anchor():
    items = {"via":"existing", "as":[
        {"ay":"banana", "ct":1, "by":[{"rl":"nearest","rf":"mug"}]},
        {"ay":"banana", "ct":1, "by":[{"rl":"rightmost"}]}]}
    msg = sample(items, "rearrange")
    req = request("Arrange the banana nearest the mug and the rightmost banana",
                  scene_context={"objects":[{"semantic_name":"mug", "object_id":8}]})
    q,_ = provider(msg)
    spec = q.understand_turn(req).arrangement_spec
    assert [(r.subject, r.relation, r.reference) for r in spec.selection_relations] == [
        ("m1", "nearest", "mug"), ("m2", "rightmost", None)]
    validator = Draft202012Validator(q.build_understanding_request(req).schema)
    for condition in ({"rl":"inside"}, {"rl":"inside","rf":"previous:all"},
                      {"rl":"nearest","rf":"missing"}, {"rl":"leftmost","su":"m2"}):
        bad = deepcopy(msg)
        bad["at"]["it"]["as"][0]["by"] = [condition]
        assert not validator.is_valid(bad)
    bad = deepcopy(msg)
    bad["at"]["it"]["ls"] = [{"rl":"leftmost", "su":"unknown"}]
    assert not validator.is_valid(bad)


def test_delegated_range_and_variety_are_independent():
    msg = sample({"via": "range", "mo":"counts","ql":4,"qu":7,"c":"fruit","nd":2,
                  "as": [{"ay":"banana", "ct":3},{"ay":"apple","ct":2}]})
    q, _ = provider(msg)
    items = q.understand_turn(request("用4至7个水果排成一排，至少两种")).arrangement_spec.items
    assert (items.min_count, items.max_count, items.min_distinct, items.requested_count) == (4,7,2,5)
    assert items.auto_count and items.count_mode == "auto"


def test_delegated_plural_minimum_cannot_be_bypassed_with_a_single_count_row():
    schema = provider({})[0].build_understanding_request(request("用一些零件排成一列")).schema
    for payload in [{"mo": "single", "as":[{"ay":"mug"}], "rc":1},
                    {"mo":"counts", "as":[{"ay":"mug","ct":1}]}]:
        assert not Draft202012Validator(schema).is_valid(sample({"via":"delegated", **payload}))


def test_v4_requires_explicit_origin_permission_and_reads_prior_region_contract():
    from robot_agent_brain.models.layout_roles import expand_layout
    msg = sample({"via":"given","mo":"single","as":[{"ay":"banana"}],"rc":3})
    validator = Draft202012Validator(provider(msg)[0].build_understanding_request(
        request("Arrange three bananas in a line.")).schema)
    assert validator.is_valid(msg)
    msg["at"]["re"]["yd"] = "center"
    assert not validator.is_valid(msg)
    centered = provider(msg)[0].build_understanding_request(
        request("Arrange three bananas in a line in the center of the table.")).schema
    assert Draft202012Validator(centered).is_valid(msg)
    del msg["at"]["re"]["yd"]
    assert not validator.is_valid(msg)
    msg["v"] = "u.layout.v3"
    old = expand_layout(msg,None)["at"]
    assert old["pn"]["ax"] == "x" and "yd" not in old["re"]


def test_read_v2_members_without_appending_or_replacing_them():
    from robot_agent_brain.models.layout_roles import expand_layout
    msg = sample({"via":"existing", "mo":"single","rc":2,"as":[{"ay":"banana"}]}, "rearrange")
    msg["v"] = "u.layout.v2"
    msg["at"]["pn"]["ax"] = "x"
    original = [{"id":"legacy", "n":"banana", "c":"fruit", "ct":2,"qm":"all"}]
    msg["at"]["mb"] = original
    out = expand_layout(msg, None)["at"]
    assert out["mb"] == original and out["it"]["as"][0]["ct"] == 2
    assert msg["at"]["it"]["via"] == "existing"


@pytest.mark.parametrize(("label", "axis"), [("row","x"),("column","y")])
def test_line_axis_is_a_projection_of_the_declared_orientation(label, axis):
    msg = sample({"via":"given","mo":"single","as":[{"ay":"banana"}],"rc":3})
    msg["at"]["pn"]["ax"] = label
    q, _ = provider(msg)
    req = request("Use three bananas in a " + label)
    assert q.understand_turn(req).arrangement_spec.pattern.axis == axis
    msg["at"]["pn"]["ax"] = axis
    assert not Draft202012Validator(q.build_understanding_request(req).schema).is_valid(msg)
