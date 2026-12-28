"""Read-only local model, offline handoffs and disposable SQLite only."""

import sys
import time
from pathlib import Path
from types import SimpleNamespace

from robot_agent_brain.v4.vision import RealVisionProvider, write
from robot_agent_brain.world.runtime import graph_bundle
from robot_agent_brain.world.store import WorldStore
from scripts.fusion.v412.capture import QwenHTTPProvider, idle
from scripts.fusion.v413.compare import inventory, read

out, prev = map(Path, sys.argv[1:3])
url = "http://127.0.0.1:18667"


class Live(QwenHTTPProvider):
    def _call(self, stage, *args, **kwargs):
        idle(url)
        t = time.monotonic()
        try:
            return super()._call(stage, *args, **kwargs)
        finally:
            self.trace.append([stage, round(time.monotonic() - t, 3)])


model = Live(url + "/v1", "v46-27b", live_catalog=False)
for strategy in ["graph", "legacy"]:
    root = out / "live" / strategy
    root.mkdir(exist_ok=True, parents=True)
    db = WorldStore(root / "state.sqlite")
    wid = "sample"
    db.ensure(wid)

    def ev(kind, db=db, wid=wid, **kw):
        rev = db.snapshot(wid)["world_revision"]
        return db.apply(
            wid,
            {
                "robot_id": "r",
                "source": "control",
                "event_type": kind,
                "changes": kw,
                "event_id": str(rev),
                "base_revision": rev,
            },
        )

    img, raw = inventory(root, wid, read(prev / "refresh/14/0/result.json"), 0)
    ev("observation", **raw)
    ev("grasp_confirmed", arm="arm1", entity_id=5)
    ev("placement_confirmed", entity_id=5, arm="arm1", target=2, relation="inside")

    def frame():
        return RealVisionProvider(
            Path(read(prev / "refresh/14/1/result.json")["image"]).read_bytes(), 1
        )

    env = SimpleNamespace(
        store=db,
        robot_id="r",
        media=root / "media",
        config=SimpleNamespace(graph_first=strategy == "graph"),
    )
    for i, text in enumerate(["把零食袋放回原处", "把易拉罐放在碗的左边"]):
        model.trace = []
        t = time.monotonic()
        try:
            r = graph_bundle(
                env,
                wid,
                "real",
                model,
                root / str(i),
                frame if strategy == "graph" else frame(),
                1,
                text,
                [],
            )
            data = {"result": r}
        except Exception as exc:  # noqa: BLE001
            data = {"error": repr(exc)}
        data.update(text=text, calls=model.trace, s=time.monotonic() - t)
        write(root / f"{i}.json", data)
        print(
            strategy,
            text,
            model.trace,
            data.get("error"),
            data.get("result", {}).get("status"),
            flush=True,
        )
