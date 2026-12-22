import asyncio
import json
import threading
import time
import pytest

pytest.importorskip("aiohttp", reason="optional web integration dependencies not installed")
pytest.importorskip("rfc8785", reason="optional web integration dependencies not installed")
from aiohttp.test_utils import TestClient, TestServer
from robot_agent_brain.config import BrainConfig
from robot_agent_brain.contracts.turn import BrainTurn
from robot_agent_brain.web.protocol import StartTask, SessionRequest, digest
from robot_agent_brain.web.service import AgentService, create_http_app
from test_web_gateway import Browser, adapter
from test_scene_replace import plan
from test_application_artifacts import Provider


def configured(tmp_path):
    browser = Browser()
    turn = BrainTurn(status="accepted",turn_kind="scene_edit",instruction="把苹果向右移动10厘米",
        scene_edit=plan([{"operation":"translate","target":"old","direction":"right","distance_m":.1}]))
    service=AgentService(BrainConfig(provider="replay",planner="recipe",scene_id_bits=32,
        scene_platform_object_ids={0},output_dir=str(tmp_path),debug=True),provider=Provider(turn),
        platform_factory=lambda binding:adapter(browser,tmp_path / binding["id"] / "gateway_transactions"))
    return service,browser


def test_composite_artifact_scope_allows_recorded_child_not_other_task(tmp_path):
    from robot_agent_brain.web.service import task_artifact_is_scoped
    result={"request_id":"last", "metrics":{"steps":[{"request_id":"first"},{"request_id":"last"}]}}
    assert task_artifact_is_scoped(tmp_path/'first/scene_patch.json',tmp_path,result)
    assert task_artifact_is_scoped(tmp_path/'last/scene.json',tmp_path,result)
    assert not task_artifact_is_scoped(tmp_path/'another/scene_patch.json',tmp_path,result)
    assert not task_artifact_is_scoped(tmp_path/'../private.json',tmp_path,result)
    assert not task_artifact_is_scoped(tmp_path/'../private.json',tmp_path,{"request_id":".."})
    (tmp_path/'first').symlink_to(tmp_path.parent, target_is_directory=True)
    assert not task_artifact_is_scoped(tmp_path/'first/private.json',tmp_path,result)


def test_clarification_after_routing_proves_unchanged_browser_frame(tmp_path, monkeypatch):
    from robot_agent_brain.models.task_decomposition import DecompositionClarification

    def clarify(*args, **kwargs):
        raise DecompositionClarification("请补充明确的动作。")

    service, browser = configured(tmp_path)
    try:
        service.app.provider.fusion_router = True
        sid = service.activate(SessionRequest(browserID="b"))["sessionID"]
        session = service._bind(sid)
        service.app.accept_browser_scene(sid, browser.scene)
        original = digest(browser.scene)
        monkeypatch.setattr(session.pipeline, "decompose", clarify)
        record, _ = service.tasks.submit(StartTask(command="那一个", scene=browser.scene,
            sceneDigest=original, sessionID=sid, browserID="b", clientRequestID="clarify"))
        service.execute(record["id"])
        result = service.tasks.get(record["id"])["result"]
        assert result["outcome"] == "clarification_required", result
        assert result["error"]["code"] == "decomposition_ambiguous"
        assert result["sceneDigest"] == digest(browser.scene) == original
        assert result["commitReceipts"] == []
        assert ("POST", "/commitWorld") not in browser.calls
    finally:
        service.tasks.close()


def test_plan_ready_unexecuted_is_not_a_failure_chain(tmp_path):
    service,browser=configured(tmp_path)
    sid=service.activate(SessionRequest(browserID="b"))["sessionID"]
    session=service._bind(sid)
    service.app.accept_browser_scene(sid,browser.scene)
    request=StartTask(sessionID=sid,browserID="b",clientRequestID="plan-only",command="把苹果放进篮子",
                      scene=session.scene.model_dump(mode="json"),sceneDigest=digest(session.scene))
    result={"outcome":"plan_ready","executed":False,"reply":"计划已生成未执行","artifacts":[]}
    before=digest(session.scene)
    service._record_conversation_turn(request,999,result,before,False)
    assert session.conversation_memory.active_failure_chain is None
    assert session.conversation_memory.recent_turns[-1].final_outcome=='plan_ready'
    assert session.conversation_memory.recent_turns[-1].execution_status=='not_executed'
    assert digest(session.scene)==before


def test_initial_browser_bootstrap_ignores_stale_robot_idle_fields(tmp_path):
    """A fresh session may import its first scene after a failed reconnect.

    There is no established scene/platform binding yet, so stale in-memory
    carrying/unknown-arm fields cannot safely describe the browser snapshot
    and must not block bootstrap.  The same gate remains active after import.
    """
    from types import SimpleNamespace
    from robot_agent_brain.contracts.scene import SceneSnapshot
    from robot_agent_brain.session.brain_session import BrainSession
    from test_query_scene_continuity import supported_scene

    class Platform:
        next_object_id = 3
        def load_scene(self, scene, *, change_kind="scene_edit"):
            return SceneSnapshot(scene_id=scene.scene_id, scene_version=scene.scene_version,
                                 scene_sub_version=scene.scene_sub_version)
        adopt = load_scene

    scene = supported_scene()
    session = BrainSession(None, SimpleNamespace(), Platform())
    session.holding_object = 99
    assert session.accept_browser_scene(
        scene, platform_object_ids={o.object_id_in_scene for o in scene.objects}
    ) is True
    assert session.scene is not None
    session.holding_object = 99
    # Re-sending the authoritative scene unchanged is not an overwrite and
    # must remain allowed so a failed execution does not block the next task.
    assert session.accept_browser_scene(
        session.scene, platform_object_ids={o.object_id_in_scene for o in session.scene.objects}
    ) is False
    candidate = session.scene.model_copy(deep=True)
    candidate.scene_version += 1
    with pytest.raises(ValueError, match="browser_sync_robot_not_idle"):
        session.accept_browser_scene(candidate, platform_object_ids={o.object_id_in_scene for o in candidate.objects})


def test_http_lifecycle_results_and_artifact_whitelist(tmp_path):
    async def scenario():
        service,browser=configured(tmp_path)
        async with TestClient(TestServer(create_http_app(service))) as client:
            response=await client.post('/sessions',json={"browserID":"b"})
            session=(await response.json())["sessionID"]
            payload={"sessionID":session,"clientRequestID":"r1","browserID":"b","scene":browser.scene.model_dump(mode="json"),
                "sceneDigest":digest(browser.scene),"command":"把苹果向右移动10厘米","language":"zh-CN"}
            response=await client.post('/startTask',json=payload)
            assert response.status==200,await response.text()
            identifier=(await response.json())["taskID"]
            for _ in range(100):
                response=await client.get('/queryTaskState',params={"taskID":identifier})
                if (await response.json())["state"] in {"任务完成","任务失败"}:break
                await asyncio.sleep(.01)
            response=await client.get('/queryTaskResult',params={"taskID":identifier})
            result=await response.json()
            assert result["outcome"]=="scene_updated", result
            assert result["executed"] is False and "_artifact_paths" not in result
            assert result["commitReceipts"]
            timing = result["metrics"]["task_timing"]
            assert 0 <= timing["acquire_lease_s"] <= timing["agent_through_release_s"]
            assert 0 <= timing["understand_plan_s"] <= timing["agent_through_release_s"]
            response=await client.get(next(a["url"] for a in result["artifacts"] if a["name"] == "scene_config"))
            assert response.status==200 and (await response.json())["scene_version"]==1
            response=await client.get(f'/tasks/{identifier}/artifacts/session_state')
            assert response.status==404
            response=await client.post('/startTask',json=payload)
            assert (await response.json())["taskID"]==identifier
            assert browser.calls.count(("POST","/commitWorld"))==1
            response=await client.post('/startTask',json=payload|{"command":"different"})
            assert response.status==409
            assert json.loads((tmp_path/session/'original_scene.json').read_text(encoding="utf-8"))["scene_version"]==0
    asyncio.run(scenario())


def test_http_empty_scene_request_replay_after_initialization_is_read_only(tmp_path):
    async def scenario():
        service, browser = configured(tmp_path)
        async with TestClient(TestServer(create_http_app(service))) as client:
            sid = (await (await client.post('/sessions', json={"browserID": "b"})).json())["sessionID"]
            empty = {"scene_schema_version": 1, "scene_id": 0, "scene_version": 0, "objects": []}
            payload = {"sessionID": sid, "clientRequestID": "empty-first", "browserID": "b",
                       "command": "新增布局", "scene": empty, "sceneDigest": digest(empty)}
            record, fresh = service.tasks.submit(StartTask.model_validate(payload))
            assert fresh
            service.tasks.update(record["id"], "任务完成", terminal=True)
            service.app.accept_browser_scene(sid, browser.scene)
            session = service._bind(sid)
            before = session.scene.raw_document()
            with pytest.raises(ValueError, match="browser_scene_identity_invalid"):
                service.validate_scene(empty, session)
            response = await client.post('/startTask', json=payload)
            assert response.status == 200, await response.text()
            assert (await response.json())["taskID"] == record["id"]
            assert service.queue.empty()
            assert session.scene.raw_document() == before
            assert service.tasks.db.execute("SELECT count(*) FROM tasks").fetchone()[0] == 1
            response = await client.post('/startTask', json=payload | {"command": "不同的布局"})
            assert response.status == 409
            assert (await response.json())["error"]["code"] == "idempotency_conflict"
            response = await client.post('/startTask', json=payload | {"clientRequestID": "new-request"})
            assert response.status == 400
            assert (await response.json())["error"]["code"] == "browser_scene_identity_invalid"
            response = await client.post('/startTask', json=payload | {"browserID": "other-browser"})
            assert response.status == 409
            assert (await response.json())["error"]["code"] == "session_browser_not_active"
    asyncio.run(scenario())


def test_manual_edits_preserve_original_and_invalidate_exports(tmp_path):
    service,browser=configured(tmp_path)
    sid=service.activate(SessionRequest(browserID="b"))["sessionID"]
    session=service._bind(sid)
    service.app.accept_browser_scene(sid,browser.scene)
    original=(tmp_path/sid/'original_scene.json').read_bytes()
    revision = session.edit_notifications.revision
    session.dialogue.last_entity_id=1
    session.dialogue.last_entity_ids=[1,2]
    session.last_exported_request="old"
    # Persist only valid checkpoint state; stale export behavior tested in memory.
    session.last_exported_request=None
    browser.scene.scene_version+=1
    browser.scene.objects=[o for o in browser.scene.objects if o.object_id_in_scene!=1]
    service.app.accept_browser_scene(sid,browser.scene)
    assert session.edit_notifications.revision == revision + 1
    assert session.dialogue.last_entity_id is None and session.dialogue.last_entity_ids==[2]
    assert not session.exported_commands
    assert (tmp_path/sid/'original_scene.json').read_bytes()==original
    from test_query_scene_continuity import supported_scene
    reusing=supported_scene().model_copy(update={"scene_version":2})
    browser.scene=reusing
    with pytest.raises(ValueError,match="reused"):
        service.app.accept_browser_scene(sid,reusing)
    assert session.edit_notifications.revision == revision + 1
    service.tasks.close()


@pytest.mark.parametrize("fault",["same_version","old_version","new_scene","platform","metadata","unknown","pending"])
def test_browser_sync_gates_before_any_write(tmp_path,fault):
    service,browser=configured(tmp_path)
    sid=service.activate(SessionRequest(browserID="b"))["sessionID"]
    session=service._bind(sid)
    service.app.accept_browser_scene(sid,browser.scene)
    baseline=session.scene
    candidate=baseline.model_copy(deep=True)
    candidate.scene_version=2
    from robot_agent_brain.scene.component_access import SceneIndex
    if fault=="same_version":
        candidate.scene_version=0
        candidate.scene_name="changed"
    if fault=="old_version":
        session.scene_manager.scene.scene_version=3
    if fault=="new_scene":candidate.scene_id=2
    if fault=="platform":SceneIndex(candidate).component(0,"Transform").properties["position"]=[1,0,0]
    if fault=="metadata":SceneIndex(candidate).component(1,"MetadataRef").properties["path"]="$DEMO_LIBRARY/3"
    if fault=="unknown":session.sync_state="unknown"
    if fault=="pending":session.pending_execution_request="pending"
    browser.scene=candidate
    with pytest.raises(ValueError):service.app.accept_browser_scene(sid,candidate)
    assert not any(route=="/commitWorld" for _,route in browser.calls)
    service.tasks.close()


def test_restore_editor_session_never_loads_checkpoint(tmp_path):
    service,browser=configured(tmp_path)
    sid=service.activate(SessionRequest(browserID="b"))["sessionID"]
    service._bind(sid)
    service.app.accept_browser_scene(sid,browser.scene)
    service.app.sessions.clear()
    browser.calls.clear()
    service._bind(sid)
    assert browser.calls==[]
    service.app.accept_browser_scene(sid,browser.scene)
    assert browser.calls==[("GET","/getWorld")]
    service.tasks.close()


def test_two_original_derivations_remap_camera_and_keep_frozen_import(tmp_path):
    service,browser=configured(tmp_path)
    service.config.allow_scene_reset=True
    from test_component_runtime import object_
    from robot_agent_brain.contracts.scene import SceneComponent
    camera=object_(5,'camera','sensor')
    camera.components.append(SceneComponent(component_type='Camera',properties={
        'type':'rgb','resolution':[640,480],'fov':60,'near':.01,'far':10}))
    browser.scene.objects.append(camera)
    service.app.provider.turn.scene_edit.scene_basis='original'
    sid=service.activate(SessionRequest(browserID='b'))['sessionID']
    frozen=None
    for index in range(2):
        task=StartTask(command='在原始场景把苹果右移10厘米',scene=browser.scene,
            sceneDigest=digest(browser.scene),sessionID=sid,browserID='b',clientRequestID=f'original-{index}')
        record,_=service.tasks.submit(task)
        service.execute(record['id'])
        result=service.tasks.get(record['id'])['result']
        assert result['outcome']=='scene_updated',result
        assert browser.scene.scene_version==1 and browser.scene.scene_id < 2**32
        original=(tmp_path/sid/'original_scene.json').read_bytes()
        assert frozen is None or original==frozen
        frozen=original
        assert service.app.get_session(sid).platform.camera_id in {o.object_id_in_scene for o in browser.scene.objects}
    assert browser.calls.count(('POST','/commitWorld'))==2
    service.tasks.close()


def test_http_rejects_cross_origin_and_missing_context(tmp_path):
    async def scenario():
        service,_=configured(tmp_path)
        async with TestClient(TestServer(create_http_app(service))) as client:
            response=await client.post('/sessions',json={'browserID':'b'},headers={'Origin':'https://evil.example'})
            assert response.status==400
            response=await client.post('/sessions',data='{"browserID":"b"}')
            assert response.status==400
            response=await client.post('/startTask',json={'command':'x','scene':{}})
            assert (await response.json())['error']['code']=='session_context_required'
    asyncio.run(scenario())


def test_cold_asset_health_probe_returns_while_refresh_runs(tmp_path):
    service, _ = configured(tmp_path)
    service.config.asset_library_root = str(tmp_path)
    started, release = threading.Event(), threading.Event()

    def slow_verdict():
        started.set()
        release.wait(timeout=2)
        return {"assets": "ok", "asset_detail": {"matched": True}}

    service._asset_verdict = slow_verdict
    try:
        result = service._probe_assets()
        assert result["assets"] == "checking"
        assert started.wait(timeout=1)
        release.set()
        deadline = time.monotonic() + 1
        while service.assets_check is None and time.monotonic() < deadline:
            time.sleep(.01)
        assert service._probe_assets()["assets"] == "ok"
    finally:
        release.set()
        service.tasks.close()


def test_startup_primes_assets_before_health_requests(tmp_path):
    async def scenario():
        service, _ = configured(tmp_path)
        service.config.asset_library_root = str(tmp_path)
        service._asset_verdict = lambda: {"assets": "ok", "asset_detail": {"matched": True}}
        async with TestClient(TestServer(create_http_app(service))):
            deadline = time.monotonic() + 1
            while service.assets_check is None and time.monotonic() < deadline:
                await asyncio.sleep(.01)
            assert service._probe_assets()["assets"] == "ok"
    asyncio.run(scenario())


def test_editor_freezes_even_empty_platform_before_first_edit(tmp_path):
    service,browser=configured(tmp_path)
    browser.scene.objects=browser.scene.objects[:1]
    sid=service.activate(SessionRequest(browserID='b'))['sessionID']
    session=service._bind(sid)
    service.app.accept_browser_scene(sid,browser.scene)
    assert session.original_scene_manifest.task_object_ids==[]
    frozen=json.loads((tmp_path/sid/'original_scene.json').read_text(encoding="utf-8"))
    assert digest(frozen)==digest(browser.scene)
    from test_component_runtime import object_
    browser.scene.objects.append(object_(3,'apple',metadata_ref='$DEMO_LIBRARY/2'))
    browser.scene.scene_version+=1
    service.app.accept_browser_scene(sid,browser.scene)
    assert json.loads((tmp_path/sid/'original_scene.json').read_text(encoding="utf-8"))==frozen
    service.tasks.close()


def test_terminal_state_names_what_actually_landed(tmp_path):
    """A refused capability or an open question is not a completed task."""
    class Refusing:
        def understand_turn(self, request):
            raise ValueError("capability_unsupported")

    async def one(root, provider, command):
        browser = Browser()
        service = AgentService(BrainConfig(provider="replay", planner="recipe", scene_id_bits=32,
            scene_platform_object_ids={0}, output_dir=str(root), debug=True), provider=provider,
            platform_factory=lambda binding: adapter(browser, root / binding["id"] / "gateway_transactions"))
        async with TestClient(TestServer(create_http_app(service))) as client:
            session = (await (await client.post("/sessions", json={"browserID": "b"})).json())["sessionID"]
            started = await client.post("/startTask", json={"sessionID": session, "clientRequestID": "r1",
                "browserID": "b", "scene": browser.scene.model_dump(mode="json"),
                "sceneDigest": digest(browser.scene), "command": command})
            identifier = (await started.json())["taskID"]
            for _ in range(100):
                state = await (await client.get("/queryTaskState", params={"taskID": identifier})).json()
                if state["terminal"]:
                    break
                await asyncio.sleep(.01)
            result = await (await client.get("/queryTaskResult", params={"taskID": identifier})).json()
        service.tasks.close()
        return state["state"], result

    async def scenario():
        state, result = await one(tmp_path / "refused", Refusing(), "把魔方放到托盘里")
        assert state == "任务失败", state
        assert (result["outcome"], result.get("failure_class")) == ("failed", "capability_unsupported")

        asking = BrainTurn(status="clarification_required", turn_kind="robot_task",
            instruction="把苹果放进篮子", clarification_question="哪一个苹果？")
        state, result = await one(tmp_path / "asking", Provider(asking), "把苹果放进篮子")
        assert state == "等待澄清", state
        assert result["outcome"] == "clarification_required"
        assert result["reply"] == "哪一个苹果？"
    asyncio.run(scenario())


def test_empty_scene_bootstrap_is_only_allowed_before_session_initialization(tmp_path):
    service, browser = configured(tmp_path)
    sid = service.activate(SessionRequest(browserID="b"))["sessionID"]
    session = service._bind(sid)
    empty = browser.scene.model_copy(deep=True)
    empty.scene_id = 0
    empty.scene_version = 0
    empty.objects = []
    # A brand-new session may use the protocol's empty document to request a
    # Brain bootstrap.
    assert service.validate_scene(empty, session) == empty
    service.app.accept_browser_scene(sid, browser.scene)
    with pytest.raises(ValueError, match="browser_scene_identity_invalid"):
        service.validate_scene(empty, session)
    service.tasks.close()


def test_effective_locale_pinned_per_queued_task_including_legacy_retry(tmp_path):
    from robot_agent_brain.web.task_store import TaskStore
    from robot_agent_brain.response_language import localize_public
    store = TaskStore(tmp_path / "locale.sqlite")
    scene = {}
    def req(session, rid, **fields):
        return StartTask(command="Pick it up", scene=scene, sceneDigest=digest(scene),
                         browserID="browser",sessionID=session,clientRequestID=rid,**fields)
    try:
        sid = store.activate("browser")
        first, _ = store.submit(req(sid,"old"))
        assert first["response_language"] == "zh-CN"
        store.update(first["id"], "任务完成", terminal=True)
        second, _ = store.submit(req(sid,"en",language="en-US"))
        store.update(second["id"], "任务完成", terminal=True)
        third, _ = store.submit(req(sid,"inherit"))
        assert second["response_language"] == third["response_language"] == "en-US"
        assert store.get(first["id"])["response_language"] == "zh-CN"
        with pytest.raises(ValueError,match="idempotency_conflict"):
            store.matching_request(req(sid,"inherit",language="en-US"))
        old = req(sid,"old")
        store.db.execute("UPDATE tasks SET request_format=0, fingerprint=? WHERE id=?",
                         (digest(dict(store._payload(old),language="en-US")), first["id"]))
        assert store.matching_request(old)["id"] == first["id"]
        for fields,word in [({"outcome":"plan_ready"},"No robot motion"),({"handoff_status":"prepared"},"4.1"),
                            ({"execution_status":"unknown"},"unknown"),({"executed":True},"executed")]:
            reply = localize_public(dict(fields), "en-US")
            assert word in reply["reply"]
    finally:
        store.close()


def test_browser_version_only_save_preserves_edit_notice(tmp_path):
    service, browser = configured(tmp_path)
    sid = service.activate(SessionRequest(browserID="b"))["sessionID"]
    session = service._bind(sid)
    service.app.accept_browser_scene(sid, browser.scene)
    revision = session.edit_notifications.revision
    browser.scene.scene_version += 1
    service.app.accept_browser_scene(sid, browser.scene)
    assert session.edit_notifications.revision == revision
    service.tasks.close()
