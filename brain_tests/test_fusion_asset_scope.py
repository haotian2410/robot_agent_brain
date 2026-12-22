"""The user's noun, its domain role and a catalogue key are different things."""
from types import SimpleNamespace

import pytest

from robot_agent_brain.contracts.asset_catalog import AssetCatalogSnapshot, CatalogAsset
from robot_agent_brain.contracts.turn import BrainTurn
from robot_agent_brain.models.fusion_roles import VERSION
from robot_agent_brain.models.task_understanding import TaskUnderstandingRequest
from robot_agent_brain.semantics.robot_language_binding import bind_language_roles, bind_omissions
from robot_agent_brain.web.service import AgentService
from test_fusion_chain_lifecycle import isolated_service, dialogue
from test_fusion_router import provider
from test_recolored_selection import item, scene_


def catalogue(*rows):
    return AssetCatalogSnapshot.from_items([CatalogAsset(asset_key=f"model:{i}", name=name,
        display_name=en, tags=tags, category="object", metadata_ref=str(i))
        for i, (name,en,tags) in enumerate(rows,1)], [])


def robot(command, entity, op="grasp"):
    raw = {"v":VERSION,"s":"accepted","k":"robot_task",
           "e":[dict(id="a",c="object",ct=1,**entity)] if "ct" not in entity else [dict(id="a",c="object",**entity)],
           "o":[{"op":op,"t":"a","dp":[]}]}
    p,_ = provider(raw)
    return p.understand_turn(TaskUnderstandingRequest(instruction=command,route_hint="robot_task"))


@pytest.mark.parametrize("operation", ["open","close"])
def test_operable_role_survives_an_unrelated_object_with_the_same_tag(operation):
    assets = catalogue(("cabinet","Cabinet",("收纳柜",)),("practice_rig","Rig",("收纳柜",)))
    turn = robot(operation+" the cabinet 收纳柜",dict(n="cabinet",al=["收纳柜"]),operation)
    bound = bind_language_roles(turn,{},turn.instruction,assets,{})
    (owner,) = bound.task_intent.entities
    assert owner.semantic_name == "cabinet" and "practice_rig" not in owner.aliases
    assert BrainTurn.model_validate_json(bound.model_dump_json()) == bound


@pytest.mark.parametrize("operation", ["open","close"])
def test_preset_instance_is_referencable_but_does_not_enter_the_picker(operation):
    catalog = catalogue(("workbench","Workbench",("柜子",)))
    turn = robot(operation+" the cabinet",dict(n="cabinet",al=["cabinet"]),operation)
    obj = item(12,0,"cabinet",ref="$LIBRARY_SERVER/28",category="cabinet")
    ref = next(c.properties for c in obj.components if c.component_type=="MetadataRef")
    ref["type"] = "model"
    world = scene_(obj)
    hidden = SimpleNamespace(no_display=True,semantic_name="cabinet",tags=("柜子",),
                             display_name_english="Storage Cabinet",display_name_chinese="储物柜")
    assets = SimpleNamespace(resolve=lambda path, kind: hidden)
    def resolve(current):
        return bind_language_roles(turn,{},turn.instruction,catalog,{},scene=current,assets=assets)
    before = catalog.model_dump_json()
    with pytest.raises(ValueError,match="grounding_missing"):
        resolve(scene_())
    owner, = resolve(world).task_intent.entities
    assert owner.semantic_name == "cabinet" and not owner.aliases
    assert catalog.model_dump_json() == before
    ref["type"] = "robot"
    with pytest.raises(ValueError,match="grounding_missing"):
        resolve(world)


def test_an_attested_localised_name_beats_a_weaker_family_tag_on_the_same_phrase():
    assets = catalogue(("drum","Cable Reel",("轴",)),("lead","Lead",("电线",)),("core","Core",("电线",)))
    def bind(text):
        turn=robot(text,dict(n="cable_reel",al=["电线"]))
        return bind_language_roles(turn,{},text,assets,{}).task_intent.entities[0]
    assert bind("抓起这轴电线").semantic_name == "drum"
    # Do not borrow evidence from a different entity.
    assert set(bind("抓起轴旁边的电线").aliases) == {"lead","core"}


def test_a_declared_colour_is_a_filter_and_does_not_hide_the_role_noun():
    assets = catalogue(("ceramic_jar","Ceramic Jar",("罐",)))
    turn = robot("取蓝罐",dict(n="jar",al=["蓝罐"],cl="blue"))
    entity, = bind_language_roles(turn,{},turn.instruction,assets,{}).task_intent.entities
    assert (entity.semantic_name,entity.color) == ("ceramic_jar","blue")
    assert turn.task_intent.entities[0].semantic_name == "jar"


@pytest.mark.parametrize("positions, expected", [
    ([-1,0,1],[23]), ([0,1,-1],[21]), ([-1,1],"grounding_candidate_count_mismatch"),
    ([-1,.5,.5],"grounding_ambiguous"),
])
def test_rank_exclusions_bind_to_a_unique_member_of_the_original_group(positions, expected):
    text="Pick all three tools except the middle one."
    raw = robot(text,dict(n="driver",al=["tools"],ct="all",by=[{"om":{"rl":"middle","pool":3}}]))
    turn = BrainTurn.model_validate_json(raw.model_dump_json())
    catalog = catalogue(("driver","Driver",("tools",)))
    scene = scene_(*(item(21+2*i, x, "driver","driver","object",None) for i,x in enumerate(positions)))
    def apply():
        return bind_omissions(turn,turn.task_intent.entities,catalog,scene)
    if isinstance(expected,str):
        with pytest.raises(ValueError, match=expected):
            apply()
    else:
        (role,) = apply()
        assert role.exclude_scene_object_ids == expected
        assert not turn.task_intent.entities[0].exclude_scene_object_ids


@pytest.mark.parametrize("word,quote", [("clips","clip"),("夹子","夹子"),("clips","clips")])
def test_omitted_ols_family_uses_the_same_terms_and_instances_as_positive_mentions(
        word, quote, monkeypatch):
    catalog = catalogue(("test_clip","Metal retainer",("夹子","clip")),
                        ("new_clip","Plastic retainer",("夹子","clip")),("driver","Driver",()))
    raw = robot(f"Pick all tools except the {word}.",dict(n="tool",al=["tools"],ct="all",by=[{"om":quote}]))
    from robot_agent_brain.semantics import noun_index, robot_language_binding
    hits = []
    def scan(*args):
        hits.append(args[0])
        return noun_index.term_spans(*args)
    monkeypatch.setattr(robot_language_binding, "term_spans", scan)
    monkeypatch.setattr(noun_index, "named_assets", lambda *_:pytest.fail("second dictionary pass"))
    turn = bind_language_roles(raw,{},raw.instruction,catalog,{})
    assert hits == [raw.instruction]
    assert turn.role_exclusions == {"a":["new_clip","test_clip"]}
    turn = BrainTurn.model_validate_json(turn.model_dump_json())
    scene = scene_(*(item(i+10, .05*i, key,key,"object",None)
                     for i,key in enumerate(("test_clip","driver","new_clip","test_clip"))))
    role, = bind_omissions(turn,turn.task_intent.entities,catalog,scene)
    assert role.exclude_scene_object_ids == [10,12,13]
    assert raw.role_exclusions == {"a":[quote]}


@pytest.mark.parametrize("unquoted", ["test_clip","driver","lip"])
def test_exclusion_may_not_introduce_another_name_or_choose_one_family_member(unquoted):
    catalog = catalogue(("test_clip","Metal retainer",("clip",)),
                        ("new_clip","Plastic retainer",("clip",)),("driver","Driver",()))
    raw = robot("Pick all tools except the clips.",dict(n="tool",al=["tools"],ct="all",
                                                      by=[{"om":unquoted}]))
    with pytest.raises(ValueError, match="exclusion_asset_unknown"):
        bind_language_roles(raw,{},raw.instruction,catalog,{})


def test_a_superlative_with_an_asset_is_not_a_complete_action(tmp_path):
    agent, session = isolated_service(tmp_path)
    cmd="Pick up a nut."
    dialogue(agent, session, cmd, 1,
        {"outcome":"clarification_required","error":{"code":"grounding_ambiguous"},
         "clarification_question":"Which nut?"})
    agent.app.pipeline=SimpleNamespace(asset_catalog=catalogue(("bolt","Bolt",("bolt",))))
    session.fusion_context={}
    answer=AgentService._maybe_recover(agent,session,
        SimpleNamespace(sessionID="A",clientRequestID="2",command="The one closest to the bolt."))
    assert answer["error"]["code"]=="failure_context_provider_missing"
