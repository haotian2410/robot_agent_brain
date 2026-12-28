"""Offline boundary checks. Structured fixtures, not model accuracy tests."""

import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from brain_tests.test_world_graph_first import Fixture as Camera
from brain_tests.test_world_graph_first import frame
from robot_agent_brain.v4.vision import write
from robot_agent_brain.world.runtime import graph_bundle
from robot_agent_brain.world.store import WorldStore
from scripts.fusion.v412.role_cases import Fixture, Scenario, role, skill, transfer


def run(out, tmp, n):
    mode = "real" if n % 2 else "sim_vision"
    folder = out / f"series-{n:02}"
    item = ["包装袋", "饮料", "杯子", "胶带", "玩具"][n % 5]
    dest = ["展示架", "储物台", "柜台", "架子", "托盘"][(n // 5) % 5]
    relation = ["inside", "on", "left", "behind", "right"][n % 5]
    rows = [
        {"label": item, "location": {"relation": relation, "target_local_id": 102}},
        {"label": "工作台"},
    ]
    if n >= 30:
        rows.append({"label": dest})
    c = Scenario(tmp / f"{n}.db", folder, mode, rows)
    env = SimpleNamespace(
        store=c.db, robot_id="r1", config=SimpleNamespace(graph_first=True), media=tmp
    )

    def forbidden():
        raise AssertionError("unnecessary capture")

    memory = []

    def send(kind, **changes):
        rev = c.db.snapshot(c.world)["world_revision"]
        event = {
            "base_revision": rev,
            "source": "control",
            "event_id": str(rev),
            "command_id": "1",
            "request_id": memory[-1]["request_id"],
            "event_type": kind,
            "robot_id": "r1",
            "changes": changes,
        }
        c.db.apply(c.world, event)
        assert c.db.apply(c.world, event)["duplicate"]

    def ask(text, op):
        key = f"turn-{len(memory)}"
        before = c.db.snapshot(c.world)
        r = graph_bundle(
            env, c.world, mode, Fixture([op]), folder / key, forbidden, 1, text, memory
        )
        assert (
            r["perception"] == "graph_only"
            and not r["executed"]
            and not r["dispatchable"]
        )
        assert before == c.db.snapshot(c.world)
        memory.append(
            {"request_id": key, "world_id": c.world, "steps": r["semantic_steps"]}
        )
        return r["handoff"]["commands"][0]

    src = role(item, 1)
    op = transfer("arm1", src, role(dest, None if n < 30 else 3, "any_matching"))
    if n < 30:
        op.update(relation="visual_placement", description="任意可用位置", group_id="g")
    p = ask(f"把{item}放到{dest}上", op)["parameters"]["PlaceOn"]
    assert (
        p["entity_id"] == (None if n < 30 else 3)
        and (n >= 30 or p["description"])
        and "placement_2d" not in p
    )
    send("grasp_confirmed", arm="arm1", entity_id=1)
    if n < 30:
        send("navigation_confirmed", region_id="shop")
        send(
            "observation",
            objects=[
                {
                    "local_id": 22,
                    "label": dest,
                    "kind": dest,
                    "bbox_2d": [50, 50, 900, 900],
                }
            ],
            region_id="shop",
            observation_id="b",
            camera_id=2,
        )
    send("placement_confirmed", arm="arm1", entity_id=1, target=3, relation="on")
    c.db = env.store = WorldStore(c.path)
    cmd = ask(
        "把它放回原处", transfer("arm1", src, role("原处", 2, "previous_location"))
    )
    goal = cmd["parameters"]["PlaceOn"]
    assert goal["entity_id"] == 2 and goal["relation"] == relation
    send("grasp_confirmed", arm="arm1", entity_id=1)
    if n < 30:
        send("navigation_confirmed", region_id="start")
    send("placement_confirmed", arm="arm1", entity_id=1, target=2, relation=relation)
    assert ask("再拿起来", skill("PickUp", "arm1", src))["skill_name"] == "PickUp"
    send("grasp_confirmed", arm="arm1", entity_id=1)
    assert (
        ask("放回架上", transfer("arm1", src, role(dest, 3)))["skill_name"] == "PlaceOn"
    )
    send("placement_confirmed", arm="arm1", entity_id=1, target=3, relation="on")
    assert ask("再拿起来", skill("PickUp", "arm1", src))["skill_name"] == "PickUp"
    write(folder / "events.json", c.db.events(c.world))
    return {
        "id": folder.name,
        "mode": mode,
        "navigation": n < 30,
        "turns": len(memory),
        "target": goal["entity_id"],
        "relation": relation,
        "passed": True,
    }


class Batch(Camera):
    many = False

    def _call(self, stage, *args, **kwargs):
        r = super()._call(stage, *args, **kwargs)
        if self.many:
            if stage == "inventory":
                r["objects"].append(
                    {
                        "ref": 3,
                        "label": "package",
                        "kind": "package",
                        "color": "blue",
                        "bbox_2d": [520, 200, 740, 450],
                    }
                )
            if "skills" in r:
                r["skills"].append(
                    dict(r["skills"][0], item=role("package", 3), step=2)
                )
            if stage.startswith("placement-"):
                return {
                    "placements": [
                        {"item_id": i, "point_xy": [220 + 10 * i, 110]} for i in (1, 3)
                    ]
                }
        return r


def photo(out, tmp, n):
    db = WorldStore(tmp / "images.db")
    wid = f"photo-{n:02}"
    mode = "real" if n % 2 else "sim_vision"
    db.ensure(wid, mode)
    model = Batch()
    model.many = bool(n % 2)
    env = SimpleNamespace(
        store=db, robot_id="r", config=SimpleNamespace(graph_first=True), media=tmp
    )

    def ask(key, f):
        model.calls.clear()
        return graph_bundle(
            env, wid, mode, model, out / wid / key, f, 1, "front corner of stand", []
        )

    def current():
        return frame(n + 20)

    ask("first", current)
    assert model.calls.count("inventory") == 1
    model.want_view = True
    r = ask("inspect", current)
    assert (
        r["perception"] == "reuse"
        and model.calls.count("task_skills") == 2
        and "inventory" not in model.calls
    )
    f = current if n < 15 else (None if n < 22 else frame)
    r = ask("point", f)
    commands = r["handoff"]["commands"]
    assert len(commands) == 1 + int(model.many)
    for cmd in commands:
        d = cmd["parameters"]["PlaceOn"]
        assert d["description"] == "front corner" and ("placement_2d" in d) == (n < 15)
    assert model.calls == ["task_skills"] + (["placement-1"] if n < 15 else [])
    return {
        "id": wid,
        "mode": mode,
        "group": model.many,
        "view": "same" if n < 15 else "missing" if not f else "changed",
        "points": len(commands) if n < 15 else 0,
        "passed": True,
    }


if __name__ == "__main__":
    root = Path(sys.argv[1]) / "boundary"
    with TemporaryDirectory() as d:
        for fn, count in [(run, 50), (photo, 30)]:
            results = [fn(root, Path(d), i) for i in range(count)]
            write(root / (fn.__name__ + ".json"), results)
            print(fn.__name__, len(results))
