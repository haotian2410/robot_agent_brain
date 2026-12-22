"""An English mention of a compound name does not become a required material."""
from types import SimpleNamespace as Item

import pytest

from robot_agent_brain.contracts.scene import SceneConfig
from robot_agent_brain.contracts.task_intent import TaskEntity
from robot_agent_brain.grounding.semantic_entity_selector import discover_candidates
from test_component_runtime import object_


def match(tags, *, noun="paper_clip", category_only=False):
    models={"m/1": Item(semantic_name="paper_clip",category="tool",tags=["文具","曲别针","metal"]),
            "m/2": Item(semantic_name="paper_clip",category="tool",tags=["文具","曲别针","plastic"]),
            "m/3": Item(semantic_name="hair_clip",category="tool",tags=["发卡","metal"])}
    assets=Item(typed_namespaces=True, resolve=lambda ref, kind=None:models[ref])
    world=SceneConfig(scene_schema_version=1,scene_id=42,scene_version=1,scene_name="tools",
        objects=[object_(i,"Clip","tool",metadata_ref=f"m/{i}") for i in (1,2,3)])
    entity=TaskEntity(entity_id="subject", semantic_name=noun, tags=tags,category="tool",
                      category_only=category_only)
    return [o.object_id_in_scene for o in discover_candidates(entity,world,assets=assets)]


@pytest.mark.parametrize("tags,expected", [
    (["clip"],[1,2]), (["CLIPS"],[1,2]), (["曲别针"],[1,2]), (["clip","plastic"],[2]),
    (["clip","missing_style"],[]), (["lip"],[]), (["paper"],[]), (["metal"],[1])])
def test_identification_and_attribute_evidence_are_separate(tags, expected):
    assert match(tags)==expected


def test_a_common_suffix_does_not_authorize_substitution():
    assert match(["clip"],noun="hardware_clip")==[]
    assert match(["clip"],noun="clip")==[]
    assert match(["clip"],noun="",category_only=True)==[]


def _catalog(share=True):
    from robot_agent_brain.contracts.asset_catalog import AssetCatalogSnapshot, CatalogAsset
    return AssetCatalogSnapshot(revision="sha256:" + "a"*64, models=(
        CatalogAsset(asset_key="model:1", name="clip", display_name="Paper Clip",
                     display_name_chinese="长尾夹", tags=("夹","长尾夹"), category="tool", selectable_for_add=True),
        CatalogAsset(asset_key="model:2", name="hair_clip", display_name="Hair Clip",
                     display_name_chinese="发夹", tags=("夹","发夹") if share else ("发夹",),
                     category="tool", selectable_for_add=True),
        CatalogAsset(asset_key="model:3", name="board", display_name="Board",
                     display_name_chinese="底板", tags=("夹具底板",), category="surface", selectable_for_add=True)))


@pytest.mark.parametrize("action", ["把所有的夹改成蓝色", "Turn all clips blue"])
def test_edited_family_has_one_scoped_name_and_cannot_shrink_to_a_variant(action):
    import json
    from jsonschema import Draft202012Validator
    from robot_agent_brain.models.fusion_roles import VERSION
    from robot_agent_brain.models.task_understanding import TaskUnderstandingRequest
    from robot_agent_brain.semantics.noun_index import (
        reference_vocabulary, reference_names, bind_existing_roles)
    from test_fusion_router import provider
    catalog = _catalog()
    vocab = reference_vocabulary(catalog)
    dict_ = reference_names(action, vocab, catalog, {}, canonical_singles=True)
    symbol, = dict_["groups"]
    assert dict_["groups"][symbol] == ["clip", "hair_clip"]
    msg = {"v":VERSION,"k":"scene_edit","s":"accepted","se":{"o":[{
        "op":"update_properties","t":{"n":symbol,"cl":None,"by":"any","ct":"all"},
        "p":{"color":"blue"}}]}}
    client, calls = provider(msg)
    request = TaskUnderstandingRequest(instruction=action, route_hint="scene_edit",asset_catalog=catalog,
                                       scene_context={"reference_names":dict_})
    stage = client.build_understanding_request(request)
    assert json.loads(stage.content)["name_sets"] == dict_["groups"]
    verifier = Draft202012Validator(stage.schema)
    verifier.validate(msg)
    result = bind_existing_roles(client.understand_turn(request),catalog,{},
                                 vocabulary=vocab,groups=dict_["groups"])
    selected, = result.scene_edit.entities
    assert selected.all_available and selected.aliases == ["clip", "hair_clip"]
    assert not selected.semantic_name and not selected.category_only
    assert len(calls) == 1
    target = msg["se"]["o"][0]["t"]
    for extra in ({"n":"hair_clip"},{"n":"object"},{"c":"tool"},{"co":True},{"al":["hair_clip"]}):
        msg["se"]["o"][0]["t"] = {**target, **extra}
        assert not verifier.is_valid(msg)


def test_no_shared_tag_does_not_expand_a_concrete_name_or_created_product():
    from robot_agent_brain.models.fusion_roles import VERSION
    from robot_agent_brain.models.task_understanding import TaskUnderstandingRequest
    from robot_agent_brain.semantics.noun_index import (
        reference_vocabulary, reference_names, bind_existing_roles)
    from test_fusion_router import provider
    assert reference_vocabulary(_catalog(share=False))[1]["clip"] == {"clip"}
    catalog = _catalog()
    vocab = reference_vocabulary(catalog)
    text = "Add two clips."
    terms = reference_names(text, vocab, catalog, {}, canonical_singles=True)
    assert terms["groups"]["clip"] == ["clip","hair_clip"]
    msg = {"v":VERSION,"k":"scene_edit","s":"accepted","se":{"o":[{
        "op":"add","t":{"ak":"clip@model:1","ct":2}}]}}
    client, _ = provider(msg)
    turn = client.understand_turn(TaskUnderstandingRequest(instruction=text, route_hint="scene_edit",
        asset_catalog=catalog,scene_context={"reference_names":terms}))
    bound = bind_existing_roles(turn,catalog,{},vocabulary=vocab,groups=terms["groups"])
    new, = bound.scene_edit.entities
    assert new.semantic_name == "clip" and not new.aliases and new.count == 2
    assert bound.scene_edit == turn.scene_edit


@pytest.mark.parametrize("route", ["scene_query","scene_edit"])
def test_unmentioned_default_support_cannot_replace_an_explicit_anchor(route):
    from jsonschema import Draft202012Validator
    from robot_agent_brain.models.task_understanding import TaskUnderstandingRequest
    from robot_agent_brain.semantics.noun_index import reference_names, reference_vocabulary
    from test_fusion_router import provider
    catalog = _catalog()
    text = "Change the clips on the stand." if route == "scene_edit" else "How many clips are on the stand?"
    terms = reference_names(text,reference_vocabulary(catalog),catalog,{})
    client, _ = provider()
    stage = client.build_understanding_request(TaskUnderstandingRequest(
        instruction=text,route_hint=route,asset_catalog=catalog,
        scene_context={"reference_names":terms,"objects":[
            {"semantic_name":"stand_fixture","category":"support"}]}))
    defs = stage.schema["$defs"]
    validator = Draft202012Validator({"$defs":defs,"$ref":"#/$defs/TaskEntityWire"})
    anchor = {"n":"stand_fixture", "by":"any", "ct":1}
    if route == "scene_query":
        anchor["cl"] = None
    subject = dict(anchor,n="clip",by=[{"rl":"on","rf":anchor}],ct="all")
    validator.validate(subject)
    assert not validator.is_valid(anchor)
    assert not validator.is_valid(dict(subject,by=[{"rl":"on","rf":"table"}]))


@pytest.mark.parametrize("where", ["source","reference","addition","query"])
def test_one_known_noun_does_not_force_a_different_noun_to_use_it(where):
    from robot_agent_brain.models.fusion_roles import VERSION
    from robot_agent_brain.models.task_understanding import TaskUnderstandingRequest
    from robot_agent_brain.semantics.noun_index import reference_names, reference_vocabulary
    from robot_agent_brain.models.qwen_http import QwenProviderError
    from test_fusion_router import provider
    unknown = {"unlisted": "探测器"}
    known = {"n": "clip", "by":"any", "ct":1}
    route = "scene_query" if where == "query" else "scene_edit"
    text = {"source":"把探测器移动到长尾夹左边", "reference":"把长尾夹移到探测器左边",
            "addition":"加个长尾夹和一个探测器", "query":"长尾夹上有几个探测器"}[where]
    raw = {"v": VERSION,"k":route, "s":"accepted"}
    if where == "query":
        raw["sq"] = {"qt":"count","t":unknown}
    elif where == "addition":
        raw["se"] = {"o":[{"op":"add","t":{"ak":"clip@model:1","ct":1}},
                          {"op":"add","t":unknown}]}
    else:
        a, b = (known, unknown) if where == "reference" else (unknown, known)
        raw["se"] = {"o":[{"op":"move_relative","t":a,"pl":{"rf":b,"rl":"left_of"}}]}
    catalog = _catalog()
    terms = reference_names(text, reference_vocabulary(catalog), catalog, {}, canonical_singles=True)
    req = TaskUnderstandingRequest(instruction=text, route_hint=route, asset_catalog=catalog,
                                   scene_context={"reference_names":terms})
    client, calls = provider(raw)
    turn = client.understand_turn(req)
    assert turn.status == "clarification_required" and "探测器" in turn.clarification_question
    assert not turn.scene_edit and not turn.scene_query and len(calls) == 1
    unknown["unlisted"] = "invented phrase"
    with pytest.raises(QwenProviderError, match="unlisted_noun_not_quoted"):
        provider(raw,raw)[0].understand_turn(req)


def test_bootstrap_limits_variants_before_defaults_and_features():
    from robot_agent_brain.scene.asset_resolver import AssetResolver
    models = {key: Item(metadata_ref=key, semantic_name=key, asset_type="model", category="tool",
                        library_asset_id=i, no_display=key=="hidden", tags=[tag])
              for i,(key,tag) in enumerate((("clip","red"),("clamp","blue"),("stand","blue"),
                                          ("hidden","blue")))}
    catalog = Item(supports_features=True, typed_namespaces=True,
                   find_by_name=lambda name: [models[name]] if name in models else [])
    family = TaskEntity(entity_id="src", aliases=["clamp","clip","hidden"],category="tool")
    def choose(*keys, **fields):
        resolver = AssetResolver(catalog, default_refs={k:k for k in keys})
        return resolver.resolve(family.model_copy(update=fields),allow_default=True)
    for defaults in ((), ("stand",), ("clip","clamp")):
        with pytest.raises(ValueError, match="asset_ambiguous: clamp, clip"):
            choose(*defaults)
    result = choose("clip","hidden","stand")
    assert result.model is models["clip"] and "default_asset" in result.assumptions[0]
    assert choose("clip","stand",color="blue").model is models["clamp"]
    assert choose("clip","stand",tags=["blue"]).model is models["clamp"]
    with pytest.raises(ValueError, match="asset_feature_missing"):
        choose("clip",color="purple")
    assert family.semantic_name == "" and len(family.aliases) == 3
