from types import SimpleNamespace
import pytest
from robot_agent_brain.config import BrainConfig
from robot_agent_brain.contracts.task_intent import TaskEntity
from robot_agent_brain.contracts.turn import SceneEditIntent, SceneEditPlan
from robot_agent_brain.scene.editor import SceneEditor
from robot_agent_brain.scene.scene_manager import SceneManager
from robot_agent_brain.scene.component_access import SceneIndex
from robot_agent_brain.scene.asset_resolver import AssetResolver
from robot_agent_brain.session.dialogue_state import DialogueState
from robot_agent_brain.batch_service import ServiceBatchRunner
from test_query_scene_continuity import supported_scene


def test_catalog_selected_asset_keeps_color_with_tags():
    model = BrainConfig().load_assets().resolve('$DEMO_LIBRARY/2')
    catalog = SimpleNamespace(catalog_snapshot=lambda **kw: SimpleNamespace(models=[SimpleNamespace(asset_key='model:2', metadata_ref=model.metadata_ref)]), resolve=lambda *a, **kw: model)
    entity = TaskEntity(entity_id='a', semantic_name='apple', category='fruit', color='blue', tags=['apple'])
    # Catalog name/tag validation is orthogonal to the instance rendering color.
    import robot_agent_brain.scene.asset_resolver as module
    original = module.tag_overlap_score
    module.tag_overlap_score = lambda *a: 1
    try:
        assert AssetResolver(catalog).resolve(entity, asset_key='model:2', allow_color_override=True).color_override == '#0000FF'
        assert AssetResolver(catalog).resolve(entity, asset_key='model:2').color_override is None
    finally:
        module.tag_overlap_score = original


def test_replacement_applies_requested_instance_color():
    assets = BrainConfig().load_assets()
    scene = supported_scene()
    plan = SceneEditPlan(entities=[TaskEntity(entity_id='a', semantic_name='apple', category='fruit'), TaskEntity(entity_id='b', semantic_name='banana', category='fruit', color='blue')], operations=[SceneEditIntent(operation='replace', target='a', replacement_entity='b')])
    result = SceneEditor(assets).edit_result(plan, scene)
    changed = SceneManager(scene).apply_patch(result.patch)
    renderer = SceneIndex(changed).component(result.created_object_ids[0], 'MeshRenderer')
    assert renderer.properties['forceOverrideColor'] == '#0000FF'


@pytest.mark.parametrize('phrase', ['把这个物体改成蓝色', '把上一个物体向右移动'])
def test_recent_object_phrases_use_dialogue_focus(phrase):
    state = DialogueState(last_entity_id=1, last_entity_ids=[1])
    assert '[dialogue_ref=apple]' in state.contextualize(phrase, supported_scene())


def test_scene_confirmation_waits_for_expected_stable_identity(tmp_path):
    runner = ServiceBatchRunner(agent_url='http://agent', gateway_url='http://gateway', output_dir=tmp_path)
    old = {'scene_id':0, 'scene_version':1, 'objects':[]}
    new = {'scene_id':2, 'scene_version':2, 'objects':[]}
    worlds = iter([old,new,new])
    runner._world = lambda _: next(worlds)
    try:
        assert runner._confirmed_world('browser', {'scene_id':2,'scene_version':2}) == new
    finally:
        runner.client.close()


def test_gateway_session_request_carries_browser_auth_context(tmp_path):
    import httpx
    seen = []
    runner = ServiceBatchRunner(agent_url='http://agent', gateway_url='http://gateway', output_dir=tmp_path)
    runner.client.close()
    def respond(request):
        seen.append(request)
        return httpx.Response(200, json={'sessionID': 's'})
    runner.client = httpx.Client(transport=httpx.MockTransport(respond))
    try:
        runner._activate('browser-a', {'objects': []})
        assert seen[0].headers['X-WebEditor-Browser-ID'] == 'browser-a'
    finally:
        runner.client.close()


def test_authenticated_ui_health_uses_authorized_machine_probe(tmp_path):
    import httpx
    runner = ServiceBatchRunner(agent_url='http://agent', gateway_url='http://gateway', output_dir=tmp_path)
    runner.client.close()
    def respond(request):
        if request.url.path == '/health':
            return httpx.Response(200, json={'browser_id': 'b', 'qwen': 'ready',
                'asset_detail': {'matched': True}, 'tasks': {}})
        if request.url.path == '/api/health':
            return httpx.Response(401, json={'error': {'code': 'AUTH_REQUIRED'}})
        assert request.headers['X-WebEditor-Browser-ID'] == 'b'
        if request.url.path == '/brainCapabilities':
            return httpx.Response(200, json={'protocol': 'brain-web/2', 'browserID': 'b'})
        assert request.url.path == '/getWorld'
        return httpx.Response(200, json={'scene_id': 0, 'objects': []})
    runner.client = httpx.Client(transport=httpx.MockTransport(respond))
    try:
        health = runner._health()
        assert health['gateway']['evidence_source'] == ['brainCapabilities', 'getWorld']
    finally:
        runner.client.close()


def test_web_result_retains_layout_evidence_without_raw_debug_data():
    from robot_agent_brain.web.service import AgentService
    from robot_agent_brain.contracts.run_report import BrainRunReport
    from robot_agent_brain.errors import BrainIssue
    report = BrainRunReport(session_id='s', request_id='r', provider='replay', run_status='failed',
        error=BrainIssue(code='scene_layout_collision', stage='scene.layout', category='geometry_layout',
            message='candidate rejected', details={'conflict_object_ids': [8, 9], 'candidate_attempts': 2,
                'search_exhaustive': False, 'raw_response': 'private', 'metadata_path': '/private'}))
    value = AgentService.result(None, report, 1)
    assert value['error']['details'] == {'conflict_object_ids': [8, 9], 'candidate_attempts': 2,
        'search_exhaustive': False, 'diagnostic_id': 'r'}


def test_scene_move_is_not_forced_into_robot_suffix_by_composite_grammar():
    from robot_agent_brain.web.service import AgentService
    from robot_agent_brain.contracts.decomposition import Subtask
    # Deliberately wrong D classification. No composite model call may be
    # used to force the product's scene-edit verb into the robot suffix.
    def forbidden(*args, **kwargs):
        raise AssertionError('composite model must not be called')
    session = SimpleNamespace(pipeline=SimpleNamespace(understanding=SimpleNamespace(understand_composite=forbidden)),
                              last_recovery_evidence=None)
    steps = [Subtask(kind='scene_edit', instruction='增加物体'),
             Subtask(kind='robot_task', instruction='最后把两个物体移动到容器内部')]
    assert AgentService._prepare_scene_robot_composite(None, None, session, steps) == (None, None)
