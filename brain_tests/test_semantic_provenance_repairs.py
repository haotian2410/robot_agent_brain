"""General semantic preservation: attributes, membership and dialogue sets."""
import pytest
from jsonschema import Draft202012Validator, ValidationError
from robot_agent_brain.contracts.asset_catalog import AssetCatalogSnapshot, CatalogAsset
from robot_agent_brain.contracts.task_intent import TaskEntity, TaskIntent
from robot_agent_brain.contracts.turn import BrainTurn, SceneEditPlan, SceneEditIntent
from robot_agent_brain.models.task_understanding import TaskUnderstandingRequest
from robot_agent_brain.models.understanding_wire import encode, compact_schema
from robot_agent_brain.models.request_schema import reference_schema
from robot_agent_brain.semantics.attribute_evidence import preserve_edit_colors
from robot_agent_brain.session.dialogue_state import DialogueState
from robot_agent_brain.scene.scene_manager import SceneManager
from robot_agent_brain.scene.component_access import SceneIndex
from robot_agent_brain.contracts.arrangement import ArrangementSpec
from robot_agent_brain.planning.layout_planner import plan_arrangement
from test_layout_transaction import setup
from test_query_scene_continuity import supported_scene
from test_component_runtime import object_


def catalog():
    return AssetCatalogSnapshot(revision='sha256:'+'0'*64, models=tuple(
        CatalogAsset(asset_key=f'model:{i}', name=name, aliases=aliases, category='object', selectable_for_add=True)
        for i,(name,aliases) in enumerate([('apple',('苹果',)),('banana',('香蕉',)),
            ('arbitrary_part',('测试零件',))],1)))


def replacement(name='banana', color=None):
    return BrainTurn(status='accepted', turn_kind='scene_edit', instruction='replace',
        scene_edit=SceneEditPlan(entities=[TaskEntity(entity_id='old',semantic_name='apple',category='fruit'),
            TaskEntity(entity_id='new',semantic_name=name,category='fruit',color=color)],
            operations=[SceneEditIntent(operation='replace',target='old',replacement_entity='new')]))


@pytest.mark.parametrize('name,text,expected', [
    ('banana','把苹果替换成蓝色香蕉','#0000FF'),
    ('arbitrary_part','将旧零件换成绿色的测试零件','#00FF00'),
    ('banana','Replace the apple with a purple banana','#800080'),
    ('arbitrary_part','add a #12AB34 arbitrary_part','#12AB34'),
])
def test_explicit_modifier_is_preserved_for_any_catalog_noun(name,text,expected):
    turn,evidence=preserve_edit_colors(replacement(name), TaskUnderstandingRequest(instruction=text,asset_catalog=catalog()))
    assert turn.scene_edit.entities[1].color==expected
    assert turn.scene_edit.entities[0].color is None
    assert evidence[0]['source']=='explicit_noun_modifier'
    assert evidence[0]['evidence'][0]['text'] in text


def test_source_colour_does_not_leak_to_replacement_or_unrequested_default():
    turn,evidence=preserve_edit_colors(replacement(), TaskUnderstandingRequest(
        instruction='把红色苹果替换成香蕉',asset_catalog=catalog()))
    assert turn.scene_edit.entities[1].color is None
    assert turn.scene_edit.entities[0].color == "红色"
    assert evidence[0]["field"] == "selection_color"


@pytest.mark.parametrize('text,code', [('换成红色香蕉和蓝色香蕉','task_understanding_attribute_unbound'),
                                     ('换成蓝色香蕉','task_understanding_attribute_conflict')])
def test_conflicting_or_unbound_colours_are_not_guessed(text,code):
    from robot_agent_brain.errors import BrainError
    with pytest.raises(BrainError,match=code):
        preserve_edit_colors(replacement(color='red' if code.endswith('conflict') else None),
                             TaskUnderstandingRequest(instruction=text,asset_catalog=catalog()))


def test_new_instance_colour_is_written_as_add_property():
    turn=BrainTurn(status='accepted',turn_kind='scene_edit',instruction='add',scene_edit=SceneEditPlan(
        entities=[TaskEntity(entity_id='a',semantic_name='arbitrary_part',category='object')],
        operations=[SceneEditIntent(operation='add',target='a')]))
    resolved,evidence=preserve_edit_colors(turn,TaskUnderstandingRequest(
        instruction='生成一个黄色测试零件',asset_catalog=catalog()))
    assert resolved.scene_edit.operations[0].properties=={'color':'#FFFF00'}
    assert not turn.scene_edit.operations[0].properties


def wire_entity(**updates):
    return {'entity_id':'a','semantic_name':'apple','category':'fruit',**updates}


def compact_edit(entity):
    return encode({'status':'accepted','turn_kind':'scene_edit','scene_edit':{
        'entities':[entity], 'operations':[{'operation':'remove','target':'a'}]}})


def test_live_schema_cannot_emit_untrusted_exclusions_or_reference_flags():
    schema=reference_schema(compact_schema(),'把这些苹果改色',compact=True, markers={'dialogue_ref_set':['apple']})
    for entity in [wire_entity(exclude_scene_object_ids=[8]),
                   wire_entity(semantic_name='banana',dialogue_ref=True),
                   wire_entity(semantic_name='banana',dialogue_ref_set=True)]:
        with pytest.raises(ValidationError):
            Draft202012Validator(schema).validate(compact_edit(entity))
    Draft202012Validator(schema).validate(compact_edit(wire_entity(
        dialogue_ref_set=True,quantity_mode='all',all_available=True)))


def mixed_scene():
    scene=supported_scene()
    scene.objects.append(object_(3,'apple',position=(-.2,.2,.045),metadata_ref='$DEMO_LIBRARY/2',support=0))
    return scene


def test_plural_focus_is_filtered_by_noun_without_binding_destination():
    scene=mixed_scene()
    focus=DialogueState(last_entity_ids=[1,2,3])
    assert focus.contextualize('把这些苹果移动到香蕉右边',scene,aliases={'苹果':'apple','香蕉':'banana'}).endswith('[dialogue_ref_set=apple]')
    intent=TaskIntent(instruction='move',entities=[TaskEntity(entity_id='a',semantic_name='apple',category='fruit',
        dialogue_ref_set=True,all_available=True),TaskEntity(entity_id='b',semantic_name='banana',category='fruit')],operations=[])
    assert focus.bindings(intent,scene)=={'a':[1,3]}
    assert focus.last_entity_ids==[1,2,3]


def test_all_available_does_not_require_a_single_member_when_mode_defaulted():
    from robot_agent_brain.grounding.scene_grounder import SceneGrounder
    intent=TaskIntent(instruction='all',entities=[TaskEntity(entity_id='a',semantic_name='apple',category='fruit',all_available=True)],operations=[])
    assert SceneGrounder().ground(intent,mixed_scene()).entities[0].scene_object_ids==[1,3]


def test_ordinary_existing_objects_rearrange_without_creating_or_losing_attributes():
    from robot_agent_brain.pipeline import BrainPipeline
    from robot_agent_brain.session.brain_session import BrainSession
    from robot_agent_brain.adapters.local_scene_platform import LocalScenePlatform
    scene,base,editor=setup()
    populated=SceneManager(scene).apply_patch(editor.layout_result(base,plan_arrangement(base),scene).patch)
    before=populated.model_dump()
    spec=ArrangementSpec.model_validate({**base.model_dump(),'operation':'rearrange',
        'pattern':{'kind':'line','axis':'x'},'spacing':{'mode':'auto','auto':True},
        'members':[{'entity_id':'apples','semantic_name':'apple','category':'fruit','quantity_mode':'all','count':6}]})
    session=BrainSession(populated,BrainPipeline(None,editor.assets,scene_editor=editor),LocalScenePlatform())
    result=session.process_turn('reorder',BrainTurn(status='accepted',turn_kind='scene_layout',instruction='rearrange',arrangement_spec=spec))
    assert {o.object_id_in_scene for o in session.scene.objects}=={o['object_id_in_scene'] for o in before['objects']}
    assert session.scene.scene_version==populated.scene_version+1
    assert session.arrangement_index.get(spec.arrangement_id)
    assert not any(op.action == 'add_object' for op in result.scene_patch.operations)
    for obj in session.scene.objects:
        original=next(o for o in populated.objects if o.object_id_in_scene==obj.object_id_in_scene)
        assert [c for c in obj.components if c.component_type not in {'Transform','Semantic'}]==[
            c for c in original.components if c.component_type not in {'Transform','Semantic'}]
    assert populated.model_dump()==before


def test_rearrange_does_not_arbitrarily_choose_a_subset_or_mutate_index():
    from robot_agent_brain.scene.arrangement_index import ArrangementIndex
    scene,base,editor=setup()
    populated=SceneManager(scene).apply_patch(editor.layout_result(base,plan_arrangement(base),scene).patch)
    data={**base.model_dump(),'operation':'rearrange','members':[
        {'entity_id':'a','semantic_name':'apple','category':'fruit','quantity_mode':'all','count':2}]}
    index=ArrangementIndex()
    with pytest.raises(ValueError,match='grounding_ambiguous'):
        index.validate_operation(ArrangementSpec.model_validate(data),populated,selector=editor.selector)
    assert index.snapshot()==[]


def test_other_objects_exclude_only_confirmed_focus_in_python():
    scene=mixed_scene()
    focus=DialogueState(last_entity_id=1,last_entity_ids=[1])
    turn=BrainTurn(status='accepted',turn_kind='scene_edit',instruction='把其他苹果都改成绿色',
        scene_edit=SceneEditPlan(entities=[TaskEntity(entity_id='a',semantic_name='apple',category='fruit')],
            operations=[SceneEditIntent(operation='update_properties',target='a',properties={'color':'green'})]))
    resolved=focus.apply_exclusions(turn,scene,aliases={'苹果':'apple'})
    assert resolved.scene_edit.entities[0].exclude_scene_object_ids==[1]
    assert resolved.scene_edit.entities[0].all_available is True
    assert turn.scene_edit.entities[0].exclude_scene_object_ids==[]
    from robot_agent_brain.scene.editor import SceneEditor
    from robot_agent_brain.config import BrainConfig
    edited=SceneEditor(BrainConfig().load_assets()).edit_result(resolved.scene_edit,scene,dialogue=focus)
    changed=SceneManager(scene).apply_patch(edited.patch)
    assert SceneIndex(changed).component(3,'MeshRenderer').properties['forceOverrideColor']=='#00FF00'
    assert SceneIndex(changed).component(1,'MeshRenderer') is None


def test_plural_relative_move_preserves_offsets_and_does_not_stack_members():
    from robot_agent_brain.scene.editor import SceneEditor
    from robot_agent_brain.config import BrainConfig
    from robot_agent_brain.scene.scene_graph import world_transform
    scene=supported_scene()
    scene.objects.append(object_(3,'apple',position=(-.1,0,.045),metadata_ref='$DEMO_LIBRARY/2',support=0))
    plan=SceneEditPlan(entities=[TaskEntity(entity_id='a',semantic_name='apple',category='fruit',dialogue_ref_set=True,all_available=True),
                               TaskEntity(entity_id='b',semantic_name='banana',category='fruit')],
        operations=[SceneEditIntent(operation='move_relative',target='a',relation='right_of',reference='b')])
    focus=DialogueState(last_entity_ids=[1,2,3])
    editor=SceneEditor(BrainConfig().load_assets())
    before=scene.raw_document()
    changed=SceneManager(scene).apply_patch(editor.edit_result(plan,scene,dialogue=focus).patch)
    p1,p3=(world_transform(changed,i).position for i in [1,3])
    assert p3[0]-p1[0]==pytest.approx(.15)
    assert p1[0]>.25
    assert p1[2]==p3[2]==.045
    assert SceneIndex(changed).object(2)==SceneIndex(scene).object(2)
    assert scene.raw_document()==before


def test_layout_members_roundtrip_and_explicit_lifecycle_hint():
    from robot_agent_brain.models.understanding_wire import decode
    from robot_agent_brain.semantics.layout_membership import operation_hint
    _,base,_=setup()
    data={**base.model_dump(),'operation':'rearrange','members':[
        {'entity_id':'a','semantic_name':'apple','category':'fruit','color':'blue','quantity_mode':'all','count':6}]}
    compact=encode({'status':'accepted','turn_kind':'scene_layout','arrangement_spec':data})
    expanded=decode(compact)
    assert expanded['arrangement_spec']['members'][0]['color']=='blue'
    assert operation_hint('把已有物体排成一行')=='rearrange'
    assert operation_hint('将这些球按三列两行摆放', has_scene=True)=='rearrange'
    assert operation_hint('最后只把两个杯子排成一列', has_scene=True)=='rearrange'
    assert operation_hint('把四个杯子按2行2列摆放', has_scene=True)=='rearrange'
    assert operation_hint('新增四个杯子按2行2列摆放', has_scene=True) is None
    assert operation_hint('把四个杯子按2行2列摆放', has_scene=False) is None
    assert operation_hint('Rearrange the objects in a circle')=='rearrange'
    assert operation_hint('新增物体并排成一行') is None


def test_omitted_plural_flag_cannot_expand_a_confirmed_subset():
    scene=mixed_scene()
    focus=DialogueState(last_entity_ids=[3])
    turn=BrainTurn(status='accepted',turn_kind='scene_edit',instruction='把它们改色',scene_edit=SceneEditPlan(
        entities=[TaskEntity(entity_id='a',semantic_name='apple',category='fruit',all_available=True)],
        operations=[SceneEditIntent(operation='update_properties',target='a',properties={'color':'blue'})]))
    resolved=focus.apply_references(turn,'把它们改色 [dialogue_ref_set=apple]')
    assert resolved.scene_edit.entities[0].dialogue_ref_set
    assert focus.bindings(TaskIntent(instruction='select',entities=resolved.scene_edit.entities,operations=[]),scene)=={'a':[3]}
    assert turn.scene_edit.entities[0].dialogue_ref_set is False


def test_focus_reference_is_not_applied_to_new_same_asset_replacement():
    turn=replacement(name='apple')
    resolved=DialogueState(last_entity_id=1,last_entity_ids=[1]).apply_references(
        turn,'把它替换成红色苹果 [dialogue_ref=apple]')
    assert resolved.scene_edit.entities[0].dialogue_ref
    assert resolved.scene_edit.entities[1].dialogue_ref is False


def test_blank_member_description_is_rejected_and_explicit_exclusions_are_scoped():
    _,spec,_=setup()
    with pytest.raises(ValueError,match='member_description_missing'):
        ArrangementSpec.model_validate({**spec.model_dump(),'operation':'rearrange',
            'members':[{'entity_id':'a','category':'fruit'}]})
    schema=reference_schema(compact_schema(),'删除苹果，排除编号8',compact=True)
    Draft202012Validator(schema).validate(compact_edit(wire_entity(exclude_scene_object_ids=[8])))
    with pytest.raises(ValidationError):
        Draft202012Validator(schema).validate(compact_edit(wire_entity(exclude_scene_object_ids=[9])))


def test_plural_relative_packing_refuses_when_requested_half_plane_has_no_room():
    from robot_agent_brain.scene.editor import SceneEditor
    from robot_agent_brain.config import BrainConfig
    scene=supported_scene()
    SceneIndex(scene).component(2,'Transform').properties['position']=[.7,0,.025]
    scene.objects.append(object_(3,'apple',position=(-.1,0,.045),metadata_ref='$DEMO_LIBRARY/2',support=0))
    before=scene.raw_document()
    plan=SceneEditPlan(entities=[TaskEntity(entity_id='a',semantic_name='apple',category='fruit',all_available=True),
        TaskEntity(entity_id='b',semantic_name='banana',category='fruit')],
        operations=[SceneEditIntent(operation='move_relative',target='a',relation='right_of',reference='b')])
    with pytest.raises(ValueError,match='scene_edit_layout_collision'):
        SceneEditor(BrainConfig().load_assets()).edit_result(plan,scene)
    assert scene.raw_document()==before


def test_do_not_touch_others_does_not_invert_positive_plural_selection():
    focus=DialogueState(last_entity_ids=[1,3])
    text='把这些苹果都改成蓝色，其他不动'
    assert focus.contextualize(text,mixed_scene(),aliases={'苹果':'apple'}).endswith('[dialogue_ref_set=apple]')
    assert '[dialogue_exclude=' not in focus.contextualize(text,mixed_scene(),aliases={'苹果':'apple'})


def test_other_noun_cannot_apply_exclusion_to_an_unrelated_subject():
    focus=DialogueState(last_entity_id=1,last_entity_ids=[1])
    turn=BrainTurn(status='accepted',turn_kind='scene_edit',instruction='把其他香蕉移动到苹果旁边',scene_edit=SceneEditPlan(
        entities=[TaskEntity(entity_id='a',semantic_name='apple',category='fruit'),
                  TaskEntity(entity_id='b',semantic_name='banana',category='fruit')],
        operations=[SceneEditIntent(operation='move_relative',target='b',reference='a',relation='near')]))
    with pytest.raises(ValueError,match='dialogue_reference_ambiguous'):
        focus.apply_exclusions(turn,mixed_scene(),aliases={'苹果':'apple','香蕉':'banana'})


@pytest.mark.parametrize('text,axis,order_only',[
    ('把三个物体从左到右排成一行','x',True),
    ('把两个物体沿桌面前后方向排列','y',True),
    ('把最左边的两个物体从前到后排列','y',False),
    ('Arrange the objects from right to left','x',True),
    ('让它们一前一后排成一列','y',True),
    ('把两个杯子一左一右地摆成一行','x',True),
    ('请找出一前一后的两个杯子',None,False),
    ('最后只将两根铅笔摆在本子后面，从右到左排一行','x',True),
    ('把左侧的杯子从前到后排列到盘子右侧','y',False),
    ('让最后面的两个箱子排在桌面左侧，从左到右','x',False),
    ('Arrange the leftmost cubes in a row behind the tray from left to right','x',False),
])
def test_ordering_axis_is_not_member_selection(text,axis,order_only):
    from robot_agent_brain.semantics.layout_membership import ordering_evidence
    assert ordering_evidence(text)==(axis,order_only)


def test_request_grammar_rejects_ordering_used_as_extremum_filter():
    from robot_agent_brain.models.qwen_http import QwenHTTPProvider
    _,base,_=setup()
    provider=QwenHTTPProvider('http://example/v1','test',understanding_wire_format='compact_v1')
    request=TaskUnderstandingRequest(instruction='把已有物体从左到右排列',asset_catalog=catalog(),
        layout_operation_hint='rearrange',layout_order_hint='x',layout_order_only=True)
    schema=provider.build_understanding_request(request).schema
    data={**base.model_dump(),'operation':'rearrange','pattern':{'kind':'line','axis':'x'},'members':[
        {'entity_id':'a','semantic_name':'apple','category':'fruit','quantity_mode':'all','count':6}]}
    wire=encode({'status':'accepted','turn_kind':'scene_layout','arrangement_spec':data})
    Draft202012Validator(schema).validate(wire)
    invalid={**data,'selection_relations':[{'subject':'a','relation':'leftmost','scope':'selection'}]}
    with pytest.raises(ValidationError):
        Draft202012Validator(schema).validate(encode({'status':'accepted','turn_kind':'scene_layout','arrangement_spec':invalid}))


def test_mixed_existing_members_are_matched_to_slots_not_entity_list_order():
    from robot_agent_brain.scene.arrangement_index import ArrangementIndex
    from robot_agent_brain.scene.editor import SceneEditor
    from robot_agent_brain.config import BrainConfig
    scene=supported_scene()
    editor=SceneEditor(BrainConfig().load_assets())
    spec=ArrangementSpec(arrangement_id='arr-mixed',operation='rearrange',
        pattern={'kind':'line','axis':'x'},items={'mode':'sequence','assets':[{'alias':'banana'},{'alias':'apple'}],
            'sequence':['banana','apple'],'requested_count':2},region={'surface_ref':'table'},spacing={'mode':'auto','auto':True},
        members=[TaskEntity(entity_id='a',semantic_name='apple',category='fruit'),
                 TaskEntity(entity_id='b',semantic_name='banana',category='fruit')])
    record=ArrangementIndex().validate_operation(spec,scene,selector=editor.selector)
    assert list(record.slot_bindings.values())==[2,1]
    result=editor.layout_result(spec,plan_arrangement(spec),scene,instance_ids=list(record.slot_bindings.values()))
    changed=SceneManager(scene).apply_patch(result.patch)
    assert {o.object_id_in_scene for o in changed.objects}=={0,1,2}


def test_counts_cannot_authorize_model_generated_member_ids():
    from robot_agent_brain.models.request_schema import explicit_scene_ids
    assert explicit_scene_ids('把20个物体向右移动5厘米')==set()
    assert explicit_scene_ids('把8放到13右边')=={8,13}
    assert explicit_scene_ids('删除编号8')=={8}
    schema=reference_schema(compact_schema(),'把两个苹果改色',compact=True)
    with pytest.raises(ValidationError):
        Draft202012Validator(schema).validate(compact_edit(wire_entity(scene_object_ids=[8,9])))
    permitted=reference_schema(compact_schema(),'把编号8的苹果改色',compact=True)
    Draft202012Validator(permitted).validate(compact_edit(wire_entity(scene_object_ids=[8])))


def test_focus_handles_are_scoped_to_origin_turn_and_world_version():
    from robot_agent_brain.models.request_schema import validate_reference_authority, explicit_scene_ids
    from robot_agent_brain.models.qwen_http import QwenProviderError
    from robot_agent_brain.session.dialogue_state import FocusTurn
    scene = mixed_scene()
    focus = DialogueState(last_entity_id=1, last_entity_ids=[1],
        recent_focus=[FocusTurn(turn_id="first", scene_id=scene.scene_id, roles={"source":[1]})])
    published = focus.published_focus(scene)
    handle, = published
    entity = {"entity_id":"a","semantic_name":published[handle]["names"][0],"focus_handle":handle}
    value = {"entities":[entity]}
    assert validate_reference_authority(value, "Pick it up", focus=published)["entities"][0]["scene_object_ids"] == [1]
    assert "scene_object_ids" not in entity
    independent = DialogueState(recent_focus=focus.recent_focus)
    with pytest.raises(QwenProviderError):
        validate_reference_authority(value, "Pick it up", focus=independent.published_focus(scene))
    restored = DialogueState.model_validate_json(focus.model_dump_json())
    assert restored.published_focus(scene) == published
    new_scene = scene.model_copy(update={"scene_sub_version":scene.scene_sub_version+1})
    with pytest.raises(QwenProviderError):
        validate_reference_authority(value, "Pick it up", focus=focus.published_focus(new_scene))
    with pytest.raises(QwenProviderError):
        validate_reference_authority(value, "Pick up an apple", focus=published)
    assert not explicit_scene_ids("Move it right 5 cm")
    focus.incomplete_focus_set = True
    with pytest.raises(ValueError, match="dialogue_reference_missing"):
        focus.contextualize("Make them blue",scene)


@pytest.mark.parametrize("text", ["将紫色的测试零件改蓝", "Paint the purple arbitrary_part blue."])
def test_selector_colour_is_separate_from_new_render_colour(text):
    turn = BrainTurn(status="accepted", turn_kind="scene_edit", instruction=text,
        scene_edit=SceneEditPlan(entities=[TaskEntity(entity_id="source", semantic_name="arbitrary_part", category="object")],
            operations=[SceneEditIntent(operation="update_properties", target="source", properties={"color":"blue"})]))
    resolved, evidence = preserve_edit_colors(turn, TaskUnderstandingRequest(instruction=text, asset_catalog=catalog()))
    from robot_agent_brain.scene.colors import ColorResolver
    assert ColorResolver.resolve(resolved.scene_edit.entities[0].color) == "#800080"
    assert resolved.scene_edit.operations[0].properties == {"color": "blue"}
    assert evidence[0]["field"] == "selection_color"


def test_decomposition_bare_catalog_noun_keeps_governing_verb():
    from robot_agent_brain.models.task_decomposition import nominal_fragment
    assert nominal_fragment("a green arbitrary_part", catalog())
    assert nominal_fragment("和一个紫色的测试零件", catalog())
    assert not nominal_fragment("remove a green arbitrary_part", catalog())


@pytest.mark.parametrize("clause,whole", [
    ("and finally arrange them into a spiral",True), ("然后将它们拼成一个字",True),
    ("arrange only the tallest ones",False), ("arrange them in a row except the leftmost one",False)])
def test_layout_focus_includes_sequence_prefix_but_preserves_subset(clause,whole):
    from robot_agent_brain.semantics.layout_membership import whole_focus_layout
    req=TaskUnderstandingRequest(instruction=clause,layout_operation_hint="rearrange",
                                scene_context={"focus_markers":{"dialogue_ref_set":["arbitrary_part"]}})
    assert whole_focus_layout(req) is whole


@pytest.mark.parametrize("instruction,qualitative_only", [
    ("把两个容器都缩小一点", True), ("Enlarge the tray slightly", True),
    ("把杯子沿 Y 轴放大一点", False), ("将托盘放大百分之十", False),
    ("把苹果改成蓝色，再把托盘缩小一点", False), ("把两个杯子挪近一点", False),
])
def test_qualitative_scale_has_no_invented_numeric_factor(instruction, qualitative_only):
    from robot_agent_brain.models.request_schema import constrain_qualitative_scale
    from robot_agent_brain.models.understanding_wire import compact_schema
    schema = compact_schema()
    constrain_qualitative_scale(schema, instruction)
    scales = [b["properties"] for b in schema["$defs"]["SceneEditIntent"]["anyOf"]
              if b["properties"]["op"].get("const") == "scale"]
    assert any("sa" in fields for fields in scales)
    assert any("sx" in fields for fields in scales) is not qualitative_only


@pytest.mark.parametrize("text, expected", [
    ("在黄色测试零件左边加一个蓝色测试零件", "黄色"),
    ("Add a blue arbitrary_part to the left of the yellow arbitrary_part", "yellow"),
])
def test_relative_add_preserves_different_colours_on_two_roles_of_same_asset(text, expected):
    entities = [TaskEntity(entity_id=role, semantic_name="arbitrary_part", category="object")
                for role in ("anchor", "new")]
    edit = SceneEditPlan(entities=entities, operations=[
        SceneEditIntent(operation="add", target="new", relation="left_of", reference="anchor")])
    turn = BrainTurn(status="accepted", turn_kind="scene_edit", instruction="add", scene_edit=edit)
    request = TaskUnderstandingRequest(instruction=text, asset_catalog=catalog())
    result, _ = preserve_edit_colors(turn, request)
    assert result.scene_edit.entities[0].color == expected
    assert result.scene_edit.operations[0].properties == {"color": "#0000FF"}
    assert not edit.operations[0].properties


def test_demo_colour_filters_the_subject_without_becoming_the_new_colour():
    edit = SceneEditPlan(entities=[TaskEntity(entity_id="p", semantic_name="arbitrary_part", category="object")],
                         operations=[SceneEditIntent(operation="update_properties", target="p",
                                                     properties={"color": "green"})])
    turn = BrainTurn(status="accepted", turn_kind="scene_edit", instruction="edit", scene_edit=edit)
    result, _ = preserve_edit_colors(turn, TaskUnderstandingRequest(instruction="把黄色的那个改绿", asset_catalog=catalog()))
    assert result.scene_edit.entities[0].color == "黄色"
    assert result.scene_edit.operations[0].properties == {"color": "green"}


def test_unquantified_complement_does_not_reuse_focus_cardinality():
    from robot_agent_brain.contracts.turn import SceneEditPlan
    target = TaskEntity(entity_id="a", semantic_name="apple", category="fruit", count=2, select_count_from_candidates=True)
    edit = SceneEditPlan(entities=[target], operations=[SceneEditIntent(operation="remove", target="a")])
    turn = BrainTurn(status="accepted", turn_kind="scene_edit", instruction="删除其余的苹果", scene_edit=edit)
    result = DialogueState(last_entity_ids=[1,3]).apply_exclusions(turn, mixed_scene(), aliases={"苹果":"apple"})
    selected = result.scene_edit.entities[0]
    assert selected.exclude_scene_object_ids == [1, 3] and selected.all_available
    assert not selected.select_count_from_candidates


def test_regular_grid_aligns_world_footprint_centers_across_asset_types():
    from robot_agent_brain.scene.scene_graph import world_transform
    scene, base, editor = setup(.26)
    # Deliberately shift the banana mesh relative to its Transform origin.
    models = editor.assets._views
    key, banana = next((key, asset) for key, asset in models.items() if asset.semantic_name == "banana")
    models[key] = banana.model_copy(update={
        attr: (getattr(banana, attr)[0] + .04, *getattr(banana, attr)[1:])
        for attr in ("local_aabb_min_m", "local_aabb_max_m")})
    spec = ArrangementSpec.model_validate({**base.model_dump(), "items": {
        "mode":"counts", "assets": [{"alias":"apple","count":3},{"alias":"banana","count":3}], "requested_count":6}})
    result = editor.layout_result(spec, plan_arrangement(spec), scene)
    final = SceneManager(scene).apply_patch(result.patch)
    facts = editor._facts(None)
    centers = []
    for identifier in result.created_object_ids:
        obj = SceneIndex(final).object(identifier)
        lo, hi = facts.bounds(facts.asset(obj, final), world_transform(final, identifier))
        centers.append(tuple(round((lo[j] + hi[j]) / 2, 6) for j in (0, 1)))
    assert len({x for x,y in centers}) == 3 and len({y for x,y in centers}) == 2


def test_nested_center_goal_round_trip_and_conflicting_region():
    op = SceneEditIntent(operation="move_relative", target="subject", placement_goal={
        "reference":"table", "relation":"on", "region":"center"})
    assert op.placement_hint == "center" and op.placement_region is None
    assert SceneEditIntent.model_validate(op.model_dump()) == op
    from robot_agent_brain.models.understanding_wire import decode
    compact = compact_edit(wire_entity())
    compact["se"]["o"] = [{"op": "move_relative", "t":"a", "pl":{"rl":"on","rf":"table","re":"center"}}]
    decoded = decode(compact)["scene_edit"]["operations"][0]
    assert SceneEditIntent.model_validate(decoded).placement_hint == "center"
    with pytest.raises(ValueError, match="placement_goal_conflict"):
        SceneEditIntent.model_validate({**op.model_dump(), "placement_region":"left_half"})
