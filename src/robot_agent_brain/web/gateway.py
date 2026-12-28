"""Strict, browser-bound ScenePlatformPort. Never falls back to updateWorld."""
import base64
from ..perf_trace import timed, span
import json
import math
import os
import struct
import tempfile
import uuid
import zlib
from contextlib import ExitStack
from pathlib import Path

import httpx
from ..contracts.camera import CameraFrame, CameraInstanceBox
from ..contracts.scene import SceneSnapshot
from ..filelock import sync_directory
from ..reliability import advance
from ..errors import SceneCommitRejected
from ..scene.component_access import SceneIndex
from ..scene.scene_manager import SceneManager
from .protocol import PROTOCOL_VERSION, digest, loopback_url, validate_web_scene


def durable_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".write-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, allow_nan=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        sync_directory(path.parent)
    finally:
        Path(temporary).unlink(missing_ok=True)


class GatewayScenePlatformAdapter:
    restore_read_only = True

    def __init__(self, base_url, browser_id, *, camera_id=5, session_id=None, joint_inventory=None,
                 reference_registry=None, journal_dir=None, client=None, read_timeout=20):
        self.base_url = loopback_url(base_url)
        self.browser_id, self.camera_id = browser_id, camera_id
        self.session_id = session_id
        self.original_camera_id = camera_id
        self.joints, self.references = joint_inventory, reference_registry
        self.journal_dir = Path(journal_dir) if journal_dir else None
        self.client = client or httpx.Client(timeout=httpx.Timeout(20, read=read_timeout),
                                             trust_env=False, follow_redirects=False)
        self.scene = None
        self.receipts = []
        self.commits = 0
        self.lease = None
        self.lease_uncertain = False
        self.lease_state = "not_requested"
        self.write_attempted = False
        self.last_transaction = None
        self.next_object_id = 0
        if self.journal_dir and (self.journal_dir / "camera_binding.json").exists():
            self.camera_id = json.loads((self.journal_dir / "camera_binding.json").read_text(encoding="utf-8"))["camera_id"]

    def _call(self, method, route, **kwargs):
        # Multipart trajectory uploads have no JSON browserID. Every machine
        # callback must select the same authenticated browser profile explicitly.
        kwargs["headers"] = {**kwargs.get("headers", {}),
                             "X-WebEditor-Browser-ID": self.browser_id}
        if self.lease:
            kwargs["headers"] = {**kwargs.get("headers", {}), "X-Brain-Lease": self.lease}
        if self.session_id:
            kwargs["headers"] = {**kwargs.get("headers", {}), "X-Brain-Session": self.session_id}
        with span("gateway.http_wait", component="gateway", source="web/gateway.py:GatewayScenePlatformAdapter._call", requests=1, wait_kind="http") as timing:
            response = self.client.request(method, self.base_url + route, **kwargs)
            if timing is not None:
                timing.annotate(http_status=response.status_code)
        response.raise_for_status()
        return response

    @timed("gateway.acquire", component="brain.web")
    def acquire_lease(self, task_id, scene):
        # A lost lease ACK may have locked the editor. Never silently continue.
        self.lease_uncertain = True
        self.lease_state = "unknown"
        payload = {"taskID": task_id,
            "browserID": self.browser_id, "sceneDigest": digest(scene),
            "scene_id": scene.scene_id, "scene_version": scene.scene_version,
            "scene_sub_version": scene.scene_sub_version}
        try:
            value = self._call("POST", "/acquireSceneLease", json=payload).json()
        except httpx.HTTPStatusError as exc:
            try:
                rejection = exc.response.json()
            except ValueError:
                rejection = {}
            if (rejection.get("lease_status") == "not_granted"
                    and rejection.get("taskID") == task_id
                    and rejection.get("browserID") == self.browser_id
                    and rejection.get("sessionID") == self.session_id):
                self.lease_state = "not_granted"
                self.lease_uncertain = False
            raise
        if value.get("browserID") != self.browser_id or not isinstance(value.get("leaseToken"), str) or not value["leaseToken"]:
            raise ValueError("gateway_lease_invalid")
        self.lease = value["leaseToken"]
        self.lease_state = "granted"
        self.lease_uncertain = False

    @timed("gateway.release", component="brain.web")
    def release_lease(self, *, uncertain=False):
        if self.lease:
            reply = self._call("POST", "/releaseSceneLease", json={"browserID": self.browser_id,
                "leaseToken": self.lease, "keepLocked": uncertain}).json()
            if reply.get("browserID") != self.browser_id or reply.get("state") != ("quarantined" if uncertain else "released"):
                raise ValueError("gateway_unlock_unconfirmed")
            self.lease = None
            self.lease_state = "released" if not uncertain else "unknown"

    def push_trajs(self, paths, *, request_id=None, expected_identity=None, task_id=None):
        """Give the browser the recorded trajectories to play back.

        A trajectory is not a world change: no expected version, no bumped
        ``scene_version``.  Each clip must be its own part named ``trajs`` -- the
        gateway slices the concatenated body by ``byte_lengths``, so a part named
        in the singular is refused outright.  The caller runs this after releasing
        the lease, because releasing stops a playback that is already running.
        """
        paths = [Path(path) for path in paths]
        if not paths:
            raise ValueError("gateway_traj_batch_empty")
        params = {"count": len(paths)}
        if expected_identity is not None:
            params.update(expected=json.dumps(expected_identity), sessionID=self.session_id,
                          sourceRequestID=request_id)
        if task_id is not None:
            params["taskID"] = task_id
        with ExitStack() as clips:
            value = self._call("POST", "/updateTraj", params=params, files=[
                ("trajs", (path.name, clips.enter_context(path.open("rb")), "application/octet-stream"))
                for path in paths]).json()
        self._journal(f"updateTraj_{request_id}" if request_id else "updateTraj",
                      {"count": len(paths), "byte_lengths": [path.stat().st_size for path in paths],
                       "reply": value})
        return value

    @timed("gateway.capabilities", component="brain.web")
    def capabilities(self):
        try:
            payload = self._call("GET", "/brainCapabilities", params={"browser_id": self.browser_id}).json()
        except (ValueError, httpx.HTTPError):
            raise ValueError("gateway_protocol_upgrade_required") from None
        if (payload.get("protocol") != PROTOCOL_VERSION or payload.get("browserID") != self.browser_id
                or not {"atomic_commit", "sub_versioned_scene_identity", "setup_only_local_edits",
                         "bound_browser", "task_edit_lock", "canonical_scene",
                         "agent_owned_phase", "uncertain_recovery"} <= set(payload.get("capabilities", []))):
            raise ValueError("gateway_protocol_upgrade_required")
        return payload

    def validate(self, scene):
        return validate_web_scene(scene, self.joints, self.references)

    @timed("gateway.read_world", component="brain.web")
    def read_live(self, *, lease_snapshot=True, remember_allocator=True, timeout=None):
        params = {"browser_id": self.browser_id}
        if lease_snapshot:
            params["lease_snapshot"] = "1"
        budget = {"timeout": timeout} if timeout is not None else {}
        response = self._call("GET", "/getWorld", params=params, **budget)
        if response.headers.get("X-World-Source") != "live":
            raise ValueError("gateway_live_world_required")
        if response.headers.get("X-Browser-ID") != self.browser_id:
            raise ValueError("gateway_browser_mismatch")
        # A paused clip is a frozen picture, not a moving world: the document the browser
        # serves beside it is still the committed scene (verified live -- after a run that
        # moved the apple into the basket, a read at playback_state="paused" reported the
        # apple at the basket, not at the frame on screen).  Refusing it would mean that
        # simply watching the previous trajectory blocks the next turn, and every step of
        # a multi-step sentence, before anything is even understood.  Pixels are the part
        # a paused frame cannot vouch for, and they stay gated by _frame_identity, which
        # still demands "stopped"; a clip that is actually running or seeking is refused.
        if response.headers.get("X-Playback-State") not in {"stopped", "paused"}:
            raise ValueError("gateway_playback_must_stop")
        scene = self.validate(response.json())
        header_sub = response.headers.get("X-Scene-Sub-Version")
        if header_sub is not None and (not header_sub.isdigit() or int(header_sub) != scene.scene_sub_version):
            raise ValueError("browser_scene_version_conflict")
        if response.headers.get("X-Scene-Digest") != digest(scene):
            raise ValueError("gateway_scene_digest_mismatch")
        allocator = response.headers.get("X-Next-Object-ID", "")
        if not allocator.isascii() or not allocator.isdigit() or not max((o.object_id_in_scene for o in scene.objects), default=-1) < int(allocator) <= 2**32 - 1:
            raise ValueError("gateway_object_allocator_invalid")
        if remember_allocator:
            self.next_object_id = int(allocator)
        return scene

    def remap_camera(self, mapping):
        if self.original_camera_id is None:
            return
        if str(self.original_camera_id) not in mapping:
            raise ValueError("gateway_camera_remap_missing")
        self.camera_id = mapping[str(self.original_camera_id)]
        if self.journal_dir:
            durable_json(self.journal_dir / "camera_binding.json", {"camera_id": self.camera_id})

    def adopt(self, scene):
        candidate = self.validate(scene)
        if digest(self.read_live()) != digest(candidate):
            raise ValueError("gateway_scene_conflict")
        self.scene = candidate.model_copy(deep=True)
        return SceneSnapshot(scene_id=candidate.scene_id, scene_version=candidate.scene_version,
                             scene_sub_version=candidate.scene_sub_version)

    def restore_scene(self, scene):
        return self.adopt(scene)

    def _journal(self, transaction, value):
        if self.journal_dir is not None:
            durable_json(self.journal_dir / (transaction + ".json"), value)

    def journal_record(self, transaction):
        if self.journal_dir is None:
            return None
        path = self.journal_dir / (transaction + ".json")
        if not path.exists():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, json.JSONDecodeError):
            return None

    def _check_receipt(self, receipt, transaction, candidate):
        if (not isinstance(receipt, dict) or
                receipt.get("transactionID") != transaction or receipt.get("browserID") != self.browser_id
                or receipt.get("sessionID", self.session_id) != self.session_id
                or any(type(receipt.get(k, 0)) is not int for k in ("scene_id", "scene_version", "scene_sub_version"))
                or receipt.get("status") != "committed" or receipt.get("scene_id") != candidate.scene_id
                or receipt.get("scene_version") != candidate.scene_version
                or receipt.get("scene_sub_version", 0) != candidate.scene_sub_version
                or receipt.get("sceneDigest") != digest(candidate)
                or receipt.get("rejected_objects", []) != []):
            raise ValueError("gateway_commit_receipt_invalid")

    def _confirmed_rejection(self, receipt, transaction, previous):
        return (isinstance(receipt, dict) and receipt.get("status") == "rejected"
                and receipt.get("transactionID") == transaction
                and receipt.get("browserID") == self.browser_id
                and receipt.get("sessionID", self.session_id) == self.session_id
                and all(type(receipt.get(k)) is int for k in ("scene_id", "scene_version", "scene_sub_version"))
                and all(receipt.get(key) == value for key, value in {
                    "scene_id": previous.scene_id, "scene_version": previous.scene_version,
                    "scene_sub_version": previous.scene_sub_version, "sceneDigest": digest(previous)}.items())
                and digest(self.read_live(lease_snapshot=False)) == digest(previous))

    def configure_initial_robot_mode(self, scene):
        # The current Gateway does not negotiate a first-mode transaction.
        # Do not disguise a robot replacement as a normal scene edit/rebind.
        raise SceneCommitRejected("initial_robot_mode_transaction_unsupported")

    @timed("gateway.commit", component="brain.web")
    def load_scene(self, scene, *, change_kind="scene_edit"):
        candidate = self.validate(scene)
        self.capabilities()
        # The lease snapshot is frozen when the lease is acquired and an online commit does not
        # refresh it, so a second write in the same task would compare itself against the world the
        # *first* commit of this task replaced, and both this guard and the gateway's own CAS would
        # refuse it. Only the first write may use the frozen copy: it is what the lease was granted
        # on, and reading it without a browser round-trip is what lets a task land one commit while
        # the editor is reconnecting. After that the base has to be what the gateway actually
        # holds, and the guard below still refuses any write whose base is not the last world this
        # Brain committed -- a panel edit landing mid-task is caught sooner and more strictly.
        previous = self.read_live(lease_snapshot=not self.commits)
        if self.scene is not None and digest(previous) != digest(self.scene):
            raise ValueError("gateway_scene_conflict")
        if candidate.scene_id == previous.scene_id:
            if change_kind == "platform_rebind":
                if candidate.scene_version != previous.scene_version:
                    raise ValueError("gateway_platform_rebind_version_invalid")
                if candidate.scene_sub_version != previous.scene_sub_version + 1:
                    raise ValueError("gateway_platform_rebind_revision_invalid")
            else:
                if candidate.scene_version != previous.scene_version + 1:
                    raise ValueError("gateway_target_version_invalid")
                if candidate.scene_sub_version != 0:
                    raise ValueError("gateway_scene_revision_invalid")
        elif candidate.scene_version != 1:
            raise ValueError("gateway_new_scene_version_invalid")
        elif candidate.scene_sub_version != 0:
            raise ValueError("gateway_scene_revision_invalid")
        transaction = uuid.uuid4().hex
        request = {"transactionID": transaction, "browserID": self.browser_id,
            "expected": {"scene_id": previous.scene_id, "scene_version": previous.scene_version,
                         "scene_sub_version": previous.scene_sub_version, "sceneDigest": digest(previous)},
            "change_kind": change_kind,
            "scene": candidate.raw_document() if hasattr(candidate, "raw_document")
            else candidate.model_dump(mode="json")}
        # A model_copy of a lossless scene may change its typed version
        # without changing the raw bytes. Never send a different revision.
        if any(request["scene"].get(field, 0) != getattr(candidate, field)
               for field in ("scene_id", "scene_version", "scene_sub_version")):
            raise ValueError("gateway_target_version_invalid")
        # Authorize the exact payload, after checking the current lease and
        # before creating either a journal intent or an external side effect.
        from ..semantic_context import ACTIVE
        frame = ACTIVE.get()
        if frame is not None:
            frame.precommit(previous.raw_document(), request["scene"], change_kind)
        record = {"request": request, "status": "prepared"}
        self._journal(transaction, record)
        advance("commit", effect="write", transaction=transaction)
        self.write_attempted = True
        self.lease_uncertain = True
        self.last_transaction = transaction
        receipt = None
        try:
            headers = {"X-Brain-Lease": self.lease} if self.lease else {}
            if self.session_id:
                headers["X-Brain-Session"] = self.session_id
            response = self.client.post(self.base_url + "/commitWorld", json=request, headers=headers)
            response.raise_for_status()
            receipt = response.json()
            if not isinstance(receipt, dict) or not receipt.get("status"):
                receipt = None
        except httpx.HTTPStatusError as exc:
            # HTTP status alone is not evidence. Require a fully attributed rejection
            # receipt plus unchanged live state before retaining synchronized state.
            status = exc.response.status_code
            try:
                body = exc.response.json()
            except Exception:
                body = {"status_code": status, "text": exc.response.text[:500]}
            try:
                confirmed = self._confirmed_rejection(body, transaction, previous)
            except Exception:
                confirmed = False
            if confirmed:
                self.lease_uncertain = False
                self._journal(transaction, {**record, "status": "rejected", "receipt": body})
                self.receipts.append(body)
                raise SceneCommitRejected("gateway_commit_rejected") from None
            if status < 500 or isinstance(body, dict) and body.get("transactionID"):
                self._journal(transaction, {**record, "status": "unknown", "receipt": body})
                raise ValueError("gateway_commit_unknown") from None
        except (httpx.TransportError, ValueError):
            # An invalid or truncated 2xx response is also a lost ACK.
            receipt = None
        if receipt is None:
            # Never resend a mutating request. Query the transaction plus world.
            try:
                receipt = self._call("GET", "/queryWorldCommit", params={"transactionID": transaction,
                    "browser_id": self.browser_id}).json()
                if receipt.get("status") != "rejected":
                    self._check_receipt(receipt, transaction, candidate)
            except Exception:
                journal = self.journal_record(transaction)
                self._journal(transaction, {**(journal or record), "status": "unknown"})
                raise ValueError("gateway_commit_unknown") from None
        try:
            if self._confirmed_rejection(receipt, transaction, previous):
                self.lease_uncertain = False
                self._journal(transaction, {**record, "status": "rejected", "receipt": receipt})
                self.receipts.append(receipt)
                raise SceneCommitRejected("gateway_commit_rejected")
            self._check_receipt(receipt, transaction, candidate)
            readback = self.read_live(lease_snapshot=False)
            readback_digest = digest(readback)
            if readback_digest != digest(candidate):
                record.update(readback=readback.raw_document(), readback_digest=readback_digest)
                raise ValueError("gateway_commit_readback_mismatch")
        except SceneCommitRejected:
            raise
        except Exception:
            self._journal(transaction, {**record, "status": "unknown", "receipt": receipt})
            raise
        # Publish the verified receipt to the independent task store before
        # touching optional diagnostics. The pre-write journal remains required.
        advance("saving", effect="committed", receipt=receipt)
        self.lease_uncertain = False
        try:
            self._journal(transaction, {**record, "status": "committed", "receipt": receipt})
        except Exception as exc:
            from ..reliability import current
            if not current():
                raise
            current().events.append(dict(component="journal", action="warning", reason=type(exc).__name__))
        self.receipts.append(receipt)
        self.commits += 1
        self.scene = candidate.model_copy(deep=True)
        return SceneSnapshot(scene_id=candidate.scene_id, scene_version=candidate.scene_version,
                             scene_sub_version=candidate.scene_sub_version)

    def apply_patch(self, patch):
        if self.scene is None:
            raise ValueError("scene_platform_not_loaded")
        candidate = SceneManager(self.scene).apply_patch(patch)
        return self.load_scene(candidate)

    def _frame_identity(self, value, scene):
        if (value.get("browserID") != self.browser_id or value.get("scene_id") != scene.scene_id
                or value.get("scene_version") != scene.scene_version
                or value.get("scene_sub_version", 0) != scene.scene_sub_version
                or value.get("sceneDigest") != digest(scene)
                or value.get("playback_state") != "stopped"):
            raise ValueError("camera_frame_scene_mismatch")

    def capture(self, request, *, include_projections=True):
        if self.camera_id is None:
            raise ValueError("camera_not_configured: 请提供唯一顶视相机或明确的相机配置。")
        if request.camera_id not in {"scene_camera", str(self.camera_id)}:
            raise ValueError("camera_not_configured")
        if "segmentation" in request.outputs:
            raise ValueError("camera_segmentation_unsupported")
        # After a task commits a new scene, capture must use that current world.  The lease
        # snapshot is only the pre-task concurrency guard and would make a valid post-commit
        # frame look stale.
        scene = self.read_live(lease_snapshot=False)
        if self.scene is None or digest(scene) != digest(self.scene):
            raise ValueError("camera_frame_scene_mismatch")
        camera = SceneIndex(scene).properties(self.camera_id, "Camera")
        if camera is None or tuple(camera.resolution) != (request.width, request.height):
            raise ValueError("camera_resolution_mismatch")
        kind = "rgbd" if camera.type == "rgbd" else "rgb"
        if "depth" in request.outputs and kind != "rgbd":
            raise ValueError("camera_depth_unsupported")
        value = self._call("GET", "/captureScene", params={"id": self.camera_id, "type": kind,
            "browser_id": self.browser_id}).json()
        self._frame_identity(value, scene)
        width, height = value.get("width"), value.get("height")
        if (width, height) != (request.width, request.height) or value.get("image_encoding") != "png":
            raise ValueError("camera_encoding_or_size_invalid")
        rgb = base64.b64decode(value["image_base64"], validate=True)
        if len(rgb) < 24 or rgb[:8] != b"\x89PNG\r\n\x1a\n" or struct.unpack(">II", rgb[16:24]) != (width, height):
            raise ValueError("camera_png_invalid")
        offset, kinds = 8, []
        while offset + 12 <= len(rgb):
            length = struct.unpack(">I", rgb[offset:offset+4])[0]
            end = offset + length + 12
            if end > len(rgb) or zlib.crc32(rgb[offset+4:end-4]) != struct.unpack(">I", rgb[end-4:end])[0]:
                raise ValueError("camera_png_invalid")
            kinds.append(rgb[offset+4:offset+8])
            offset = end
        if offset != len(rgb) or not kinds or kinds[0] != b"IHDR" or kinds[-1] != b"IEND" or b"IDAT" not in kinds:
            raise ValueError("camera_png_invalid")
        depth = None
        if "depth" in request.outputs:
            if value.get("depth_encoding") != "float32le":
                raise ValueError("camera_depth_encoding_invalid")
            depth = base64.b64decode(value["depth_base64"], validate=True)
            if len(depth) != width * height * 4:
                raise ValueError("camera_depth_size_invalid")
        boxes = []
        index = SceneIndex(scene)
        for obj in (scene.objects if include_projections else ()):
            if index.metadata_type(obj.object_id_in_scene) != "model" and obj.object_id_in_scene not in request.arm_instance_ids:
                continue
            box = self._call("GET", "/get2DAABB", params={"id": obj.object_id_in_scene,
                "camera_id": self.camera_id, "browser_id": self.browser_id}).json()
            self._frame_identity(box, scene)
            if (box.get("width"), box.get("height")) != (width, height):
                raise ValueError("camera_box_size_invalid")
            if box.get("visible") is False:
                continue
            coords = box["box"]
            x1, y1, x2, y2 = [coords[k] for k in ("x_min", "y_min", "x_max", "y_max")]
            if not all(math.isfinite(n) for n in (x1,y1,x2,y2)):
                raise ValueError("camera_box_invalid")
            normalized = [max(0, min(1000, round(n / size * 1000))) for n, size in
                          ((y1,height),(x1,width),(y2,height),(x2,width))]
            boxes.append(CameraInstanceBox(scene_object_id=obj.object_id_in_scene, bbox=normalized))
        if digest(self.read_live(lease_snapshot=False)) != digest(scene):
            raise ValueError("camera_frame_scene_mismatch")
        frame = CameraFrame(camera_id=str(self.camera_id), scene_id=scene.scene_id, scene_version=scene.scene_version,
            scene_sub_version=scene.scene_sub_version,
            width=width, height=height, rgb=rgb, depth=depth, instance_boxes=boxes)
        if self.journal_dir:
            durable_json(self.journal_dir / ("capture-" + uuid.uuid4().hex + ".json"), value | {"instance_boxes": [b.model_dump() for b in boxes]})
        return frame
