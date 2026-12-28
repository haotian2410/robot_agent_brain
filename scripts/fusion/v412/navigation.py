"""Thirty isolated prior-view fixtures, actual 27B planning, simulated robot receipts."""

import json
import sys
import time
import traceback
from pathlib import Path
from types import SimpleNamespace

from capture import idle

from robot_agent_brain.models.qwen_http import QwenHTTPProvider
from robot_agent_brain.v4.vision import write
from robot_agent_brain.world.runtime import graph_bundle
from robot_agent_brain.world.store import WorldStore

OBJECTS = [
    ("饮料", "drink"),
    ("胶带", "tape"),
    ("橙子", "orange"),
    ("勺子", "spoon"),
    ("相机", "camera"),
    ("铅笔", "pencil"),
    ("水壶", "kettle"),
    ("雨伞", "umbrella"),
    ("红茶", "tea"),
    ("钥匙", "key"),
]
DEST = [
    ("货架", "shelf", "on"),
    ("托盘", "tray", "on"),
    ("盒子", "box", "inside"),
    ("柜台", "counter", "on"),
    ("篮子", "basket", "inside"),
]


def one(index, base, model, url):
    root = base / f"N{index + 1:02}"
    root.mkdir()
    store = WorldStore(root / "state.sqlite3")
    world = "zone-" + str(index)
    rid = "robot-A"
    worlds = SimpleNamespace(store=store, robot_id=rid)
    item, kind = OBJECTS[index % 10]
    dest, dclass, relation = DEST[(index + index // 10) % 5]
    action = "放进" if relation == "inside" else "放到"
    where = "里" if relation == "inside" else "上"
    instruction = [
        f"把桌上的{item}{action}{dest}{where}。",
        f"Put the {kind} {'in' if relation == 'inside' else 'on'} the {dclass}.",
        f"把刚才那件{item}送回原来的地方。",
    ][index // 10]
    store.ensure(world)

    def event(name, **changes):
        n = store.snapshot(world)["world_revision"]
        return store.apply(
            world,
            {
                "event_id": f"e{n}",
                "event_type": name,
                "sequence": n,
                "robot_id": rid,
                "base_revision": n,
                "source": "control",
                "request_id": "fixture",
                "command_id": "1",
                "changes": changes,
            },
        )

    shelf = {
        "local_id": 4,
        "label": dest,
        "kind": dclass,
        "bbox_2d": [90, 100, 900, 900],
        "support": "multiple_surfaces" if dclass == "shelf" else "surface",
    }
    table = {
        "local_id": 4,
        "label": "桌子",
        "kind": "table",
        "bbox_2d": [40, 60, 900, 990],
        "support": "surface",
    }
    thing = {
        "local_id": 2,
        "label": item,
        "kind": kind,
        "bbox_2d": [100, 300, 300, 600],
        "location": {"relation": "on", "target_local_id": 4},
    }
    event("navigation_confirmed", region_id="storage")
    target = event("observation", observation_id="first", camera_id=1, objects=[shelf])[
        "bindings"
    ]["4"]
    event("navigation_confirmed", region_id="office")
    b = event(
        "observation", observation_id="second", camera_id=1, objects=[thing, table]
    )["bindings"]
    source, origin = b["2"], b["4"]
    event("hands_confirmed", hands={"arm1": None})
    if index >= 20:
        event("grasp_confirmed", arm="arm1", entity_id=source)
        event("navigation_confirmed", region_id="storage")
        event(
            "placement_confirmed",
            arm="arm1",
            entity_id=source,
            target=target,
            relation=relation,
        )
        target, origin = origin, target
        relation = "on"
    elif index >= 10:
        event("grasp_confirmed", arm="arm1", entity_id=source)
        event("navigation_confirmed", region_id="passage")
    skill = "PlaceOn" if 10 <= index < 20 else "PickAndPlace"
    before = store.snapshot(world)
    write(root / "before.json", before)
    expected = {
        "source": source,
        "destination": target,
        "skill": skill,
        "relation": relation,
    }
    write(root / "expected.json", dict(instruction=instruction, **expected))
    idle(url)
    t = time.monotonic()
    try:
        result = graph_bundle(
            worlds, world, "real", model, root / "request", None, 1, instruction, []
        )
        ms = (time.monotonic() - t) * 1000
        cmds = result.get("handoff", {}).get("commands", [])
        command = cmds[0] if cmds else {}
        params = command.get("parameters", {})
        destp = params.get("PlaceOn", params)
        actual = {
            "skill": command.get("skill_name"),
            "source": params.get("PickUp", params.get("source", {})).get("entity_id"),
            "destination": destp.get("entity_id"),
            "relation": destp.get("relation") or destp.get("placement_mode"),
        }
        ok = (
            len(cmds) == 1
            and not result["executed"]
            and not result["dispatchable"]
            and all(
                actual[k] == expected[k] for k in ("skill", "source", "destination")
            )
            and (
                actual["relation"] == relation
                or (index < 20 and dclass == "shelf" and actual["relation"] == "visual")
            )
            and before == store.snapshot(world)
            and destp.get("needs_localization")
            and not destp.get("placement_2d")
            and "distance_m" not in destp
        )
        if ok:
            if skill == "PickAndPlace":
                event("grasp_confirmed", arm="arm1", entity_id=source)
            event(
                "navigation_confirmed", region_id="office" if index >= 20 else "storage"
            )
            event(
                "placement_confirmed",
                arm="arm1",
                entity_id=source,
                target=target,
                relation=relation,
            )
            after = WorldStore(root / "state.sqlite3").snapshot(world)
            write(root / "after.json", after)
            entity = next(e for e in after["entities"] if e["entity_id"] == source)
            ok = (
                entity["location"]["target"] == target
                and entity["previous_location"]["target"] == origin
                and after["robots"][rid]["hands"] == {"arm1": None}
            )
        detail = {
            "status": result["status"],
            "expected": expected,
            "actual": actual,
            "reason": result.get("reason"),
        }
    except Exception:  # noqa: BLE001 - record the isolated trial failure with its evidence
        ms = (time.monotonic() - t) * 1000
        ok = False
        text = traceback.format_exc()
        (root / "exception.txt").write_text(text)
        detail = text.splitlines()[-1]
    return {
        "suite": "navigation",
        "id": root.name,
        "input": instruction,
        "passed": bool(ok),
        "ms": round(ms, 2),
        "detail": detail,
        "source": "27B 实测，结构化观测及回执模拟",
    }


if __name__ == "__main__":
    root = Path(sys.argv[1]) / "navigation_cases"
    url = sys.argv[2]
    model = QwenHTTPProvider(url + "/v1", "v46-27b", live_catalog=False)
    for n in range(30):
        row = one(n, root, model, url)
        print(row)
        file = root / "cases.json"
        prior = json.loads(file.read_text()) if file.exists() else []
        write(file.with_suffix(".tmp"), prior + [row])
        file.with_suffix(".tmp").replace(file)
