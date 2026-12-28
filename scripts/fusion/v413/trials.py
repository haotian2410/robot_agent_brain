"""Scene-independent contract probes and feature ablations using a frozen V4.12 store."""

from __future__ import annotations

import importlib.util
import sys
import tempfile
import time
from copy import deepcopy
from pathlib import Path

from robot_agent_brain.v4.vision import write
from robot_agent_brain.world import store
from robot_agent_brain.world.association import compatibility
from robot_agent_brain.world.types import Observation


def engines(out):
    spec = importlib.util.spec_from_file_location(
        "baseline", out / "baseline/world/__init__.py"
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules["baseline"] = mod
    spec.loader.exec_module(mod)
    from types import FunctionType

    from baseline import store as original

    def legacy(version):
        class Trial(original._Graph):
            def __init__(self, s, r, t, source="brain", review=None):
                super().__init__(s, r, t)
                self.source = "brain"
                self.review = {}
                self.reasons = {}
                self.alternatives = {}

        def matches(x, y):
            if version == "B":
                return x["kind"].casefold() == y["kind"].casefold()
            return compatibility(x, y) in ("exact", "alias")

        if version == "D":
            Trial.associate = store._Graph.associate
        elif version in ("B", "C"):
            # Isolate the previous function and replace a single predicate.
            # No module mutation or monkey-patching in the timed section.
            f = original._Graph.associate
            Trial.associate = FunctionType(
                f.__code__,
                {**f.__globals__, "_similar": matches},
                f.__name__,
                f.__defaults__,
                f.__closure__,
            )
        return Trial

    return {**{v: legacy(v) for v in "ABCD"}, "E": store._Graph, "F": store._Graph}


def row(local, kind, x=110, **extras):
    return dict(
        kind=kind, label=kind, local_id=local, bbox_2d=[x, 100, x + 96, 220], **extras
    )


def cases():
    for i in range(50):
        first = ["vessel", "instrument", "snack", "bottle", "utensil"][i // 10]
        arm = ["arm1", "arm2"][i % 2]
        relation = ["inside", "on"][i // 5 % 2]
        pose = {"frame_id": "map", "xyz_m": [i / 100, 0.25, 0.95]}
        uid = i + 11
        events = [
            (
                "observation",
                {
                    "objects": [
                        row(
                            uid,
                            first,
                            color="red",
                            location={"target_local_id": 1, "relation": "on"},
                        ),
                        row(1, "desk", 630),
                    ]
                },
            ),
            ("grasp_confirmed", {"arm": arm, "entity_id": 1}),
            ("navigation_confirmed", {"region_id": f"room{i % 7}"}),
            ("observation", {"objects": [row(1, "rack", 400)]}),
            (
                "placement_confirmed",
                {
                    "arm": arm,
                    "entity_id": 1,
                    "target": 3,
                    "relation": relation,
                    "pose": pose,
                },
            ),
        ]
        variant = i % 5
        last = row(
            3,
            first if variant != 2 else "object",
            540,
            entity_id=1,
            color="blue" if variant == 1 else "red",
        )
        if variant in (0, 3):
            last["location"] = {"target": 2 if variant == 0 else 3, "relation": "on"}
        if variant == 4:
            last.pop("entity_id")
            last["location"] = {"target_local_id": 9, "relation": relation}
        events.append(
            ("observation", {"objects": [row(9, "rack", 400, entity_id=3), last]})
        )
        desc = [
            "视觉回报旧桌面",
            "颜色漂移",
            "控制端明确绑定粗类",
            "位置缺少三维坐标",
            "仅靠已确认承载关联",
        ][variant]
        yield (
            "feedback",
            f"F{i:02}",
            f"{first} · {arm} · {relation} · {desc}",
            events,
            {"3": 1, "9": 3},
        )
    for i in range(30):
        left, right = [
            ("cup", "水杯"),
            ("bottle", "瓶子"),
            ("drawer", "抽屉"),
            ("basket", "篮子"),
            ("apple", "苹果"),
        ][i % 5]
        variant = i // 5
        first = row(1, left, appearance=[0, 0, 0], color="red")
        last = row(
            3,
            [left, left, right, left, "case_" + left, "object"][variant],
            114 + i,
            appearance=[250, 250, 250] if variant == 1 else [0, 0, 0],
            color="blue" if variant in (0, 3) else "red",
        )
        if variant in (3, 5):
            last["entity_id"] = 1
        yield (
            "drift",
            f"D{i:02}",
            f"{left} → {last['kind']} · "
            + [
                "颜色词",
                "采样亮度",
                "同义词",
                "已确认变色",
                "粗细类需核验",
                "已确认粗类",
            ][variant],
            [
                ("observation", {"objects": [first]}),
                ("observation", {"objects": [last]}),
            ],
            {} if variant == 4 else {"3": 1},
        )
    for i in range(30):
        kind = ["flask", "bag", "case", "carton", "kettle"][i % 5]
        n = i // 5
        a = [row(1, kind), row(2, kind, 110 if n == 1 else 500)]
        b = [row(3, kind, 120 + i)]
        expected = {"3": 1}
        if n == 1:
            expected = {}
        if n == 2:
            b.append(row(4, kind, 120 + i))
            expected = {}
        if n == 3:
            b[0]["kind"] = b[0]["label"] = "unrelated"
            expected = {}
        if n == 4:
            b = [row(4, kind, 501), row(3, kind, 118)]
            expected = {"4": 2, "3": 1}
        if n == 5:
            b = [row(5, kind, 750)]
            expected = {}
        yield (
            "peers",
            f"P{i:02}",
            kind
            + " · "
            + [
                "同类近邻",
                "历史框相同",
                "两框争一个 ID",
                "类别矛盾",
                "编号倒序",
                "无位置证据",
            ][n],
            [("observation", {"objects": a}), ("observation", {"objects": b})],
            expected,
        )


def run(out):
    engines_cached = engines(out)
    import baseline.store

    rows = []
    folder = out / "probes"
    folder.mkdir(exist_ok=True)
    for family, ident, desc, events, expected in cases():
        record = {
            "id": ident,
            "family": family,
            "description": desc,
            "expected": expected,
            "events": events,
            "results": {},
        }
        for version, engine in engines_cached.items():
            snapshot = {"robots": {}, "entities": [], "regions": {}}
            stamps = []
            for attempt in range(3):
                snapshot = {"robots": {}, "entities": [], "regions": {}}
                payload = []
                for i, (name, raw) in enumerate(events):
                    if name == "observation":
                        raw = Observation.model_validate(
                            dict(raw, camera_id=1, observation_id=f"ai{i}")
                        ).model_dump(exclude_none=True)
                    payload.append((name, raw))
                now = time.perf_counter()
                error = None
                try:
                    for i, (name, raw) in enumerate(payload):
                        source = (
                            "control"
                            if name != "observation"
                            or any("entity_id" in v for v in raw["objects"])
                            else "brain"
                        )
                        g = engine(snapshot, "R", i + 1, source)
                        getattr(g, name)(deepcopy(raw))
                except (store.WorldError, baseline.store.WorldError) as exc:
                    error = exc.code
                stamps.append(round((time.perf_counter() - now) * 1000, 4))
            entity = snapshot["entities"][0]
            position_ok = family != "feedback" or (
                entity["location"]
                == dict(
                    region_id=events[2][1]["region_id"],
                    **{
                        k: v
                        for k, v in events[4][1].items()
                        if k not in ("arm", "entity_id")
                    },
                )
                and entity.get("previous_location", {}).get("target") == 2
            )
            record["results"][version] = {
                "passed": not error and expected == g.bindings and position_ok,
                "bindings": g.bindings,
                "error": error,
                "location_ok": position_ok,
                "ms": stamps,
            }
        # Durable independent run with a reopen before the new frame and duplicate delivery.
        with tempfile.TemporaryDirectory() as d:
            db = store.WorldStore(Path(d) / "world.db")
            db.ensure("lab", "real" if int(ident[1:]) % 2 else "sim_vision")
            for i, (name, changes) in enumerate(payload):
                source = (
                    "control"
                    if name != "observation"
                    or any("entity_id" in v for v in changes["objects"])
                    else "brain"
                )
                packet = {
                    "event_type": name,
                    "source": source,
                    "event_id": str(i),
                    "robot_id": "R",
                    "base_revision": i,
                    "changes": changes,
                }
                if i == len(events) - 1:
                    db = store.WorldStore(db.path)
                receipt = db.apply("lab", packet)
                assert db.apply("lab", packet)["duplicate"]
            assert receipt["bindings"] == record["results"]["F"]["bindings"]
            persisted = db.snapshot("lab")["entities"][0]
            persisted["last_observation"]["at_ns"] = entity["last_observation"]["at_ns"]
            assert persisted == entity, (persisted, entity)
            write(folder / (ident + ".json"), db.events("lab"))
        rows.append(record)
    write(folder / "results.json", rows)
    for f in ("feedback", "drift", "peers"):
        print(
            f,
            {
                v: sum(x["results"][v]["passed"] for x in rows if x["family"] == f)
                for v in engines_cached
            },
        )
    print([x["id"] for x in rows if not x["results"]["F"]["passed"]])


if __name__ == "__main__":
    output = Path(sys.argv[1])
    run(output)
