import base64
import json
import struct
import zlib
import httpx
import pytest

pytest.importorskip("rfc8785", reason="optional web integration dependencies not installed")
from robot_agent_brain.web.gateway import GatewayScenePlatformAdapter
from robot_agent_brain.web.protocol import digest
from robot_agent_brain.contracts.camera import CameraRequest
from robot_agent_brain.contracts.scene import SceneComponent
from test_query_scene_continuity import supported_scene


def test_machine_callback_selects_browser_profile_even_without_json_body():
    seen = []
    def respond(request):
        seen.append(request)
        return httpx.Response(200, json={})
    adapter = GatewayScenePlatformAdapter('http://127.0.0.1:8097', 'browser-a',
        session_id='session-a', client=httpx.Client(transport=httpx.MockTransport(respond)))
    adapter._call('POST', '/updateTraj', files={'trajs': ('execution.traj', b'traj')})
    assert seen[0].headers['X-WebEditor-Browser-ID'] == 'browser-a'
    assert seen[0].headers['X-Brain-Session'] == 'session-a'


class Browser:
    """Explicit test double, NOT the supplied WebEditor release."""

    def world(self):
        # §1.2: the editor owns the bytes it serves and writes a zero scene_sub_version as an absent
        # key.  A candidate that materialises "scene_sub_version": 0 therefore commits a digest the
        # read-back world never reports, which quarantines the lease against the real browser.
        document = self.scene.model_dump(mode="json")
        if document.get("scene_sub_version") == 0:
            document.pop("scene_sub_version", None)
        return document

    def __init__(self, scene=None):
        self.scene = scene or supported_scene()
        self.calls, self.receipt = [], None
        self.fault = None
        self.trajectories = []
        self.next_id = max(o.object_id_in_scene for o in self.scene.objects) + 1

    def handle(self, request):
        route = request.url.path
        self.calls.append((request.method,route))
        document = self.world()
        identity = {"browserID":"b","scene_id":self.scene.scene_id,"scene_version":self.scene.scene_version,
                    "sceneDigest":digest(document),"playback_state":"stopped"}
        if self.fault == "paused":identity["playback_state"] = "paused"
        if route == "/brainCapabilities":
            return httpx.Response(200,json={"protocol":"brain-web/2","browserID":"b","capabilities":[
                "atomic_commit","sub_versioned_scene_identity","setup_only_local_edits",
                "bound_browser","task_edit_lock","canonical_scene","agent_owned_phase",
                "uncertain_recovery"]})
        if route == "/acquireSceneLease":
            if self.fault == "lease_timeout":raise httpx.ReadTimeout("lost lease",request=request)
            return httpx.Response(200,json={"browserID":"b","leaseToken":"lease"})
        if route == "/releaseSceneLease":
            return httpx.Response(200,json={"browserID":"b","state":"quarantined" if json.loads(request.content).get("keepLocked") else "released"})
        if route == "/getWorld":
            self.next_id = max(self.next_id, max(o.object_id_in_scene for o in self.scene.objects) + 1)
            headers={"X-World-Source":"live","X-Browser-ID":"b","X-Playback-State":"stopped","X-Scene-Digest":digest(document), "X-Next-Object-ID":str(self.next_id)}
            if self.fault == "cache":headers["X-World-Source"]="cache"
            if self.fault == "browser":headers["X-Browser-ID"]="other"
            if self.fault == "playing":headers["X-Playback-State"]="playing"
            if self.fault == "paused":headers["X-Playback-State"]="paused"
            return httpx.Response(200,json=document,headers=headers)
        if route == "/commitWorld":
            body=json.loads(request.content)
            if self.fault == "reject":return httpx.Response(409,json={
                "transactionID": body["transactionID"], "browserID": "b", "status": "rejected",
                **body["expected"], "rejected_objects": [], "reason": "invalid object"})
            self.scene=type(self.scene).model_validate(body["scene"])
            # The gateway acknowledges the bytes it was handed (§3 of the digest spec), so the
            # receipt alone cannot expose a non-canonical submission; only the served world can.
            self.receipt={"transactionID":body["transactionID"],"browserID":"b","status":"committed",
                "scene_id":self.scene.scene_id,"scene_version":self.scene.scene_version,"sceneDigest":digest(body["scene"]),"rejected_objects":[]}
            if self.fault == "partial":self.receipt['rejected_objects']=[1]
            if self.fault == "wrong_receipt":self.receipt['browserID']='other'
            if self.fault in {"timeout","unknown"}:raise httpx.ReadTimeout("lost acknowledgement",request=request)
            return httpx.Response(200,json=self.receipt)
        if route == "/queryWorldCommit":
            return httpx.Response(404,json={}) if self.fault in {"unknown","reject"} else httpx.Response(200,json=self.receipt)
        if route == "/captureScene":
            def chunk(kind, data):
                return struct.pack('>I',len(data))+kind+data+struct.pack('>I',zlib.crc32(kind+data))
            png=(b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('>IIBBBBB',640,480,8,2,0,0,0))+
                 chunk(b'IDAT',zlib.compress(b'\x00'*(640*3+1)*480))+chunk(b'IEND',b''))
            data=identity|{"width":640,"height":480,"image_encoding":"png","image_base64":base64.b64encode(png).decode()}
            if self.fault == "stale_frame":data["scene_version"]-=1
            if self.fault == "bad_size":data["width"]=320
            if self.fault == "bad_png":data['image_base64']=base64.b64encode(png[:24]).decode()
            return httpx.Response(200,json=data)
        if route == "/get2DAABB":
            return httpx.Response(200,json=identity|{"width":640,"height":480,"visible":self.fault!="invisible",
                "box":{"x_min":64,"y_min":48,"x_max":128,"y_max":96}})
        if route == "/updateTraj":
            # The real gateway refuses any part not named "trajs" and any body whose
            # part count disagrees with ?count=; counting the dispositions here keeps
            # both rules checkable without reimplementing multipart parsing.
            parts = request.content.count(b'name="trajs"')
            declared = request.url.params.get("count")
            if self.fault == "traj_reject":
                return httpx.Response(400, json={"code": "INVALID_PARAM", "message": "trajectory rejected"})
            if declared is not None and not declared.isdigit():
                return httpx.Response(400, json={"code": "INVALID_PARAM", "message": "count must be a uint"})
            if declared is not None and int(declared) != parts:
                return httpx.Response(400, json={"code": "INVALID_PARAM",
                                                 "message": f"count={declared} but {parts} trajs parts"})
            self.trajectories.append(request.content)
            return httpx.Response(200, json={"ok": True, "count": parts, "ignored_objects": []})
        raise AssertionError(route)


def adapter(browser, tmp_path=None):
    return GatewayScenePlatformAdapter("http://127.0.0.1:8099","b",camera_id=5,
        journal_dir=tmp_path,client=httpx.Client(transport=httpx.MockTransport(browser.handle)))


@pytest.mark.parametrize("fault",["cache","browser","playing"])
def test_stale_or_wrong_viewer_rejected(fault):
    browser=Browser();browser.fault=fault
    with pytest.raises(ValueError):adapter(browser).adopt(browser.scene)
    assert not any(method=="POST" for method,_ in browser.calls)


def test_a_paused_clip_reads_the_committed_world_but_not_its_pixels():
    # Watching the trajectory from the previous turn used to silence this one: the
    # frozen play bar reported "paused" and every world read refused.  The document
    # beside a paused frame is still the committed scene, so it reads -- while the
    # pixels of that same frame still show the arm mid-move and stay refused.
    from test_component_runtime import object_
    browser=Browser();browser.fault="paused"
    camera=object_(5,"camera","sensor")
    camera.components.append(SceneComponent(component_type="Camera",properties={"type":"rgb","resolution":[640,480],"fov":60,"near":.01,"far":10}))
    browser.scene.objects.append(camera)
    platform=adapter(browser)
    assert platform.read_live().scene_id==browser.scene.scene_id
    platform.adopt(browser.scene)
    with pytest.raises(ValueError,match="camera_frame_scene_mismatch"):platform.capture(CameraRequest())


@pytest.mark.parametrize("fault",[None,"timeout","unknown","reject"])
def test_commit_receipt_and_timeout_never_resend(tmp_path,fault):
    browser=Browser();platform=adapter(browser,tmp_path);platform.adopt(browser.scene)
    candidate=browser.scene.model_copy(update={"scene_version":1})
    browser.fault=fault
    if fault in {"unknown","reject"}:
        expected = "gateway_commit_rejected" if fault == "reject" else "gateway_commit_unknown"
        with pytest.raises(ValueError,match=expected):platform.load_scene(candidate)
        assert platform.scene.scene_version==0
    else:
        assert platform.load_scene(candidate).scene_version==1
    assert browser.calls.count(("POST","/commitWorld"))==1
    assert not any(route=="/updateWorld" for _,route in browser.calls)
    assert list(tmp_path.glob('*.json'))


def test_multi_object_patch_single_commit():
    from robot_agent_brain.contracts.scene import ScenePatch
    browser=Browser();platform=adapter(browser);platform.adopt(browser.scene)
    patch=ScenePatch(scene_id=1,base_scene_version=0,operations=[{"action":"remove_object","object_id_in_scene":i} for i in (1,2)])
    platform.apply_patch(patch)
    assert browser.calls.count(("POST","/commitWorld"))==1
    assert len(browser.scene.objects)==1


@pytest.mark.parametrize("fault",[None,"stale_frame","bad_size","bad_png","invisible"])
def test_camera_uses_live_bound_scene(fault):
    browser=Browser()
    from test_component_runtime import object_
    camera=object_(5,"camera","sensor")
    camera.components.append(SceneComponent(component_type="Camera",properties={"type":"rgb","resolution":[640,480],"fov":60,"near":.01,"far":10}))
    browser.scene.objects.append(camera)
    # Demo metadata uses untyped refs; explicitly type models for box candidates.
    for o in browser.scene.objects:
        for c in o.components:
            if c.component_type=="MetadataRef":c.properties["type"]="model"
    arm = object_(91, "left arm", "arm", metadata_ref="$LIBRARY_SERVER/1")
    next(c for c in arm.components if c.component_type == "MetadataRef").properties["type"] = "robot"
    browser.scene.objects.append(arm)
    platform=adapter(browser);platform.adopt(browser.scene);browser.fault=fault
    if fault is None:
        assert 91 not in {b.scene_object_id for b in platform.capture(CameraRequest()).instance_boxes}
        requested = platform.capture(CameraRequest(arm_instance_ids=(91,)))
        assert 91 in {b.scene_object_id for b in requested.instance_boxes}
    if fault in {"stale_frame","bad_size","bad_png"}:
        with pytest.raises(ValueError):platform.capture(CameraRequest())
    else:
        frame=platform.capture(CameraRequest())
        assert frame.rgb
        assert bool(frame.instance_boxes)==(fault!="invisible")


@pytest.mark.parametrize('fault',['partial','wrong_receipt'])
def test_partial_or_wrong_commit_never_accepted(tmp_path,fault):
    browser=Browser();platform=adapter(browser,tmp_path);platform.adopt(browser.scene)
    browser.fault=fault
    with pytest.raises(ValueError,match='receipt_invalid'):
        platform.load_scene(browser.scene.model_copy(update={'scene_version':1}))
    assert platform.scene.scene_version==0
    assert browser.calls.count(('POST','/commitWorld'))==1


def test_lost_lease_and_unsupported_camera_are_not_success():
    browser=Browser();platform=adapter(browser);browser.fault='lease_timeout'
    with pytest.raises(httpx.ReadTimeout):platform.acquire_lease(1,browser.scene)
    assert platform.lease_uncertain
    with pytest.raises(ValueError,match='segmentation_unsupported'):
        platform.capture(CameraRequest(outputs=['segmentation']))
    with pytest.raises(ValueError,match='not_configured'):
        platform.capture(CameraRequest(camera_id='wrist'))
