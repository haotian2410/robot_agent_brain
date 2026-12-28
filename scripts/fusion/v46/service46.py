"""Local, single-threaded service harness. No browser, OLS HTTP or control endpoint."""

from __future__ import annotations
import sys
import json
import uuid
import time
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
import httpx
from paths46 import BASE, ROOT, B, C, EMBED, MODEL, CHAT, read, save, ms
from robot_agent_brain.config import BrainConfig
from ols46 import ColorPolicy
from robot_agent_brain.web import service
from robot_agent_brain.web.assets import check_ols, index_by_id, hidden_ids
from robot_agent_brain.web.protocol import StartTask, SessionRequest, digest, validate_web_scene
from robot_agent_brain.context_v3.manifest import direct

sys.path.insert(0, str(BASE / "brain_tests"))
from test_web_gateway import Browser, adapter

sys.path.pop(0)

EMPTY = {
    "scene_schema_version": 1,
    "scene_version": 1,
    "scene_id": 0,
    "scene_name": "empty",
    "objects": [],
}


def settings(work, *, domain=None, debug=False):
    if not work.resolve().is_relative_to(ROOT):
        raise ValueError("outside_sandbox")
    return BrainConfig.load(
        "config/webeditor_ols_latest.json",
        overrides=dict(
            fusion_router_url=EMBED,
            fusion_router_model=MODEL,
            fusion_router_weights=str(domain or C / "domain-paired.npz"),
            context_mode="v3.1",
            robot_planner="v4",
            truth_variant="B",
            fusion_evidence_dir=str(work / "traces"),
            execution_enabled=False,
            vision=False,
            asset_geometry_cache=str(B / "catalog/geometry.json"),
            output_dir=str(work / "service"),
            debug=debug,
            model="v46-27b",
            base_url=CHAT,
            timeout=150,
        ),
    )


class LocalCatalog:
    """Serve OLS *metadata only* from the exact on-disk library to the real check_ols."""

    def __init__(self, root):
        self.root = Path(root)
        self.responses = {}
        self.stats = {}
        for kind in ("model", "robot", "scene"):
            folder = self.root / (kind + "s")
            index = folder / (kind + "_index.json")
            doc = read(index)
            hidden = hidden_ids(doc)
            ids = index_by_id(doc)
            self.responses[kind, None] = {
                "items": [{"id": i, "name": n} for i, n in ids.items() if i not in hidden]
            }
            self.stats[index] = index.stat().st_mtime_ns
            for i, n in ids.items():
                path = folder / str(i) / (n + ".json")
                self.responses[kind, i] = read(path)
                self.stats[path] = path.stat().st_mtime_ns

        def reply(req):
            p = req.url.params
            if req.method != "GET":
                raise RuntimeError("read_only_catalog")
            key = (p["type"], None) if req.url.path == "/list" else (req.url.path[1:], int(p["id"]))
            return httpx.Response(200, json=self.responses[key])

        with httpx.Client(transport=httpx.MockTransport(reply)) as t:
            self.result = check_ols(t, "http://127.0.0.1:8169", self.root)

    def check(self, client, url, root):
        if self.root != Path(root) or any(p.stat().st_mtime_ns != m for p, m in self.stats.items()):
            raise ValueError("offline_catalog_changed")
        return self.result


class World(Browser):
    """A local transactional test world; the test double's getWorld requires a nonempty scene."""

    def __init__(self, scene, colors=None):
        self.colors = colors
        self.scene = validate_web_scene(scene)
        self.calls = []
        self.receipt = None
        self.fault = None
        self.trajectories = []
        self.next_id = max((o.object_id_in_scene for o in self.scene.objects), default=-1) + 1
        self.expected = None
        self.commit_spans = []

    def world(self):
        return self.scene.raw_document()

    def handle(self, req):
        route = req.url.path
        if route in ("/updateTraj", "/captureScene", "/get2DAABB"):
            raise AssertionError("No movement or simulated vision: " + route)
        if route == "/getWorld" and not self.scene.objects:
            self.calls.append((req.method, route))
            doc = self.world()
            return httpx.Response(
                200,
                json=doc,
                headers={
                    "X-World-Source": "live",
                    "X-Browser-ID": "b",
                    "X-Playback-State": "stopped",
                    "X-Scene-Digest": digest(doc),
                    "X-Next-Object-ID": str(self.next_id),
                },
            )
        if route == "/commitWorld":
            start = time.perf_counter()
            body = json.loads(req.content)
            expected = body["expected"]
            if (
                expected["scene_id"] != self.scene.scene_id
                or expected["scene_version"] != self.scene.scene_version
                or expected["scene_sub_version"] != self.scene.scene_sub_version
                or expected["sceneDigest"] != digest(self.world())
            ):
                raise ValueError("scene_version_conflict")
            candidate = validate_web_scene(body["scene"])
            if self.colors is not None:
                self.colors.publication(self.world(), body['scene'])
            if self.expected:
                self.expected(self.world(), body["scene"])
            self.calls.append((req.method, route))
            self.scene = candidate
            self.next_id = max(
                self.next_id, max((o.object_id_in_scene + 1 for o in candidate.objects), default=0)
            )
            self.receipt = {
                "transactionID": body["transactionID"],
                "browserID": "b",
                "status": "committed",
                "scene_id": candidate.scene_id,
                "scene_version": candidate.scene_version,
                "sceneDigest": digest(self.world()),
                "rejected_objects": [],
            }
            self.commit_spans.append(ms(start))
            return httpx.Response(200, json=self.receipt)
        return super().handle(req)


class Lab:
    def __init__(self, work, *, domain=None, debug=False):
        self.work = work
        cfg = settings(work, domain=domain, debug=debug)
        self.catalog = LocalCatalog(cfg.asset_library_root)
        self.colors = ColorPolicy(cfg.asset_library_root)
        self.world = None
        self.svc = service.AgentService(
            cfg,
            joint_inventory=B / "catalog/joints.json",
            ols_url="http://127.0.0.1:8169",
            gateway_url="http://127.0.0.1:8168",
            platform_factory=lambda binding: adapter(self.world, work / "tx" / binding["id"]),
        )
        assert not self.svc.config.execution_enabled

    def start(self, scene=EMPTY, sid=None):
        self.world = World(scene, self.colors)
        self.sid = self.svc.activate(SessionRequest(browserID="b", sessionID=sid))["sessionID"]
        return self.sid

    def close(self):
        self.svc.tasks.close()
        for n in ("catalog_client", "client"):
            x = getattr(self.svc, n, None)
            if x is not None and hasattr(x, "close"):
                x.close()

    def turn(self, text, *, hook=None, new=False, retry=False, request_id=None):
        start = time.perf_counter()
        before = self.world.world()
        req = StartTask(
            command=text,
            scene=before,
            sceneDigest=digest(before),
            sessionID=self.sid,
            browserID="b",
            clientRequestID=request_id or uuid.uuid4().hex,
            language="zh-CN" if any("\u4e00" <= x <= "\u9fff" for x in text) else "en-US",
            new_task=new,
        )
        row, fresh = self.svc.tasks.submit(req)
        idx = len(self.world.calls)
        prior_commits = len(self.world.commit_spans)
        self.colors.rejected.clear()
        editor_spans = []
        from robot_agent_brain.scene.editor import SceneEditor

        original = SceneEditor.edit_result

        def metered(editor, *args, **kwargs):
            t = time.perf_counter()
            try:
                edit = original(editor, *args, **kwargs)
                scene = args[1] if len(args) > 1 else kwargs['scene']
                self.colors.patch(scene, edit.patch)
                return edit
            finally:
                editor_spans.append(ms(t))

        with ExitStack() as stack:
            stack.enter_context(patch.object(service, "check_ols", self.catalog.check))
            stack.enter_context(patch.object(SceneEditor, "edit_result", metered))
            if hook is not None:
                # Enable the same isolated probe boundary without loading a second router.
                stack.enter_context(
                    patch.object(
                        self.svc,
                        "config",
                        self.svc.config.model_copy(
                            update={"direct_router_weights": B / "heads/truth.npz"}
                        ),
                    )
                )
                stack.enter_context(patch.object(direct, "attempt", hook))
            if fresh:
                self.svc.execute(row["id"])
        elapsed = ms(start)
        res = self.svc.tasks.get(row["id"])["result"]
        if retry:
            again, another = self.svc.tasks.submit(req)
            if another or row["id"] != again["id"]:
                raise AssertionError("non-idempotent")
        calls = self.world.calls[idx:]
        self.world.expected = None
        after = self.world.world()
        assert not res.get("executed") and not self.world.trajectories
        return dict(
            text=text,
            session=self.sid,
            request=req.clientRequestID,
            task_id=row["id"],
            fresh=fresh,
            before=before,
            after=after,
            result=res,
            ms=elapsed,
            editor_spans=editor_spans,
            commit_spans=self.world.commit_spans[prior_commits:],
            retry_checked=retry,
            ols_rejections=list(self.colors.rejected),
            commits=sum(r[1] == "/commitWorld" for r in calls),
            model_calls=[c["stage"] for c in res.get("metrics", {}).get("model_call_details", [])],
        )


if __name__ == "__main__":
    lab = Lab(ROOT / "development/smoke-a", domain=B / "heads/domain.npz", debug=True)
    print("catalog", lab.catalog.result["counts"])
    print("session", lab.start())
    for j, text in enumerate(["在桌面左侧增加一个苹果", "把它改成蓝色"]):
        r = lab.turn(text, retry=True)
        print(
            r["text"],
            r["ms"],
            r["model_calls"],
            r["commits"],
            r["result"].get("reply"),
            r["result"].get("error"),
            flush=True,
        )
        save(lab.work / f"{j}.json", r)
    lab.close()
