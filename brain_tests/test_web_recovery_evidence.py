import asyncio
import json
import httpx
import pytest
pytest.importorskip("aiohttp", reason="optional web integration dependencies not installed")
pytest.importorskip("rfc8785", reason="optional web integration dependencies not installed")
from aiohttp.test_utils import TestClient, TestServer
from test_web_service import configured
from robot_agent_brain.web.protocol import SessionRequest, StartTask, digest
from robot_agent_brain.web.service import create_http_app


@pytest.mark.parametrize('verified', [False, True])
@pytest.mark.parametrize('resolution', ['resume', 'new_session'])
@pytest.mark.parametrize('cold_restore', [False, True])
def test_brain_only_uncertain_requires_gateway_proof(tmp_path, monkeypatch, verified, resolution, cold_restore):
    service, browser = configured(tmp_path)
    sid = service.activate(SessionRequest(browserID='b'))['sessionID']
    session = service._bind(sid)
    service.app.accept_browser_scene(sid, browser.scene)
    record, _ = service.tasks.submit(StartTask(command='query', sessionID=sid, browserID='b',
        clientRequestID='failed', scene=browser.scene, sceneDigest=digest(browser.scene)))
    service.tasks.update(record['id'], 'failed', {'outcome':'failed','executed':False,
        'recovery_context':{'lease_state':'unknown','write_attempted':False}}, uncertain=True, terminal=True)
    session.sync_state = 'unknown'
    service.app._save_session(sid)
    if cold_restore:
        service.app.sessions.clear()
        service.binding = None
    calls = []
    def respond(request):
        import json
        payload = json.loads(request.content)
        calls.append(payload)
        assert 'late_write_excluded' not in payload
        return httpx.Response(200, json={'state':'resolved' if verified else 'kept_locked',
            'sessionID':sid,'browserID':'b','taskID':record['id'],
            'sceneDigest':digest(browser.scene),'resolutionID':'verified-fence' if verified else None,
            'retired': resolution == 'new_session',
            'reason':'recovery_write_evidence_missing'})
    factory = httpx.Client
    def recovery_client(**kwargs):
        kwargs.setdefault('transport', httpx.MockTransport(respond))
        return factory(**kwargs)
    monkeypatch.setattr('robot_agent_brain.web.service.httpx.Client',
        recovery_client)
    async def scenario():
        async with TestClient(TestServer(create_http_app(service))) as client:
            response = await client.post('/resolveUncertain', json={'sessionID':sid,'browserID':'b',
                'late_write_excluded':True, 'resolution':resolution})
            value = await response.json()
            assert response.status == 200, value
            assert value['state'] == ('resolved' if verified else 'kept_locked')
            assert bool(service.tasks.binding(sid)['uncertain']) is not verified
    asyncio.run(scenario())
    assert len(calls) == 1 and calls[0]['taskID'] == record['id']


def test_unknown_task_effects_are_not_recorded_as_confirmed_empty(tmp_path):
    service, browser = configured(tmp_path)
    sid = service.activate(SessionRequest(browserID='b'))['sessionID']
    session = service._bind(sid)
    service.app.accept_browser_scene(sid, browser.scene)
    request = StartTask(command='把苹果放进篮子', sessionID=sid, browserID='b',
                        clientRequestID='unknown-1', scene=browser.scene,
                        sceneDigest=digest(browser.scene))

    conversation = service._record_conversation_turn(
        request, 'unknown-task',
        {'outcome': 'failed', 'executed': False,
         'reply': '提交回执未知',
         'error': {'code': 'gateway_transport_error'},
         'recovery_context': {'lease_state': 'unknown', 'transactionID': 'tx-1'}},
        digest(session.scene), True)

    assert conversation['chain_state'] == 'blocked_reconciliation'
    turn = session.conversation_memory.recent_turns[-1]
    assert turn.effect_evidence.scene_effect == 'unknown'
    assert turn.effect_evidence.execution_effect == 'unknown'
    assert turn.effect_evidence.lease_state == 'unknown'


@pytest.mark.parametrize('case', ['verified', 'wrong_request', 'physical', 'gateway_conflict'])
def test_reconcile_legacy_simulation_before_accepting_next_turn(tmp_path, monkeypatch, case):
    from robot_agent_brain.adapters.subprocess_execution import SubprocessExecutionAdapter
    from test_web_execution import world

    service, browser, session, commands, row, sid = world(tmp_path, None)
    task = StartTask.model_validate(row['payload'])
    rid = commands.request_id
    runner = SubprocessExecutionAdapter(python='python', control_root='', library='', asset_root='',
                                        object_library_url='', workspace_root=str(tmp_path/'runs'),
                                        backend='physical' if case == 'physical' else 'mujoco')
    monkeypatch.setattr(service, 'execution', lambda: runner)
    out = tmp_path/'runs'/rid/'output'
    runtime = out/'runtime/mujoco'
    runtime.mkdir(parents=True)
    (runtime/'scene.mjcf.xml').touch()
    (out.parent/'commands.json').write_text(json.dumps({'request_id': rid, 'scene_digest': digest(session.scene)}))
    (out/'summary.json').write_text(json.dumps({'request_id': 'other' if case == 'wrong_request' else rid,
                                              'success': False, 'status': 'error'}))
    result = {'outcome': 'failed', 'executed': False, 'execution': {'request_id': rid},
              'recovery_context': {'write_attempted': False, 'lease_state': 'granted'}}
    session.mark_dispatched(commands)
    session.execution_reconciliation = {'request_id': rid, 'input_scene_digest': digest(session.scene),
                                        'control_started': True}
    session.sync_state = 'unknown'
    service._record_conversation_turn(task, row['id'], result, digest(session.scene), True)
    service.tasks.update(row['id'], 'failed', result, uncertain=True, terminal=True)
    checkpoint = tmp_path/sid/'session_state.json'
    legacy = json.loads(checkpoint.read_text())
    for document in (legacy['exported_commands'][rid], legacy['pending_commands']):
        for cmd in document['commands']:
            del cmd['arm'], cmd['depends_on']
    checkpoint.write_text(json.dumps(legacy))
    service.app.sessions.clear()
    factory = httpx.Client

    def gateway(request):
        assert case in {'verified', 'gateway_conflict'}
        return httpx.Response(200, json={'state': 'resolved', 'sessionID': sid, 'browserID': 'b',
            'taskID': row['id'], 'resolutionID': 'receipt',
            'sceneDigest': 'stale' if case == 'gateway_conflict' else digest(browser.scene)})
    def client_for_test(**kwargs):
        kwargs.setdefault('transport', httpx.MockTransport(gateway))
        return factory(**kwargs)

    monkeypatch.setattr('robot_agent_brain.web.service.httpx.Client', client_for_test)

    async def scenario():
        async with TestClient(TestServer(create_http_app(service))) as client:
            response = await client.post('/resolveUncertain', json={'browserID': 'b', 'sessionID': sid})
            value = await response.json()
            restored = service.app.get_session(sid)
            if case != 'verified':
                assert value.get('state') != 'resolved'
                assert service.tasks.binding(sid)['uncertain']
                assert restored.pending_execution_request == rid
                return
            assert value['state'] == 'resolved'
            assert restored.pending_execution_request is None and restored.execution_reconciliation is None
            assert restored.conversation_memory.active_failure_chain.state.value == 'cancelled'
            assert service.activate(SessionRequest(browserID='b', sessionID=sid))['sessionID'] == sid
            _, fresh = service.tasks.submit(task.model_copy(update={'clientRequestID': 'retry'}))
            assert fresh

    asyncio.run(scenario())
