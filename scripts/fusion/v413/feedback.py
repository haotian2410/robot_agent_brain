"""Inject simulated controller observations into three real recorded scene pairs."""

import sys
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

from robot_agent_brain.v4.vision import write
from robot_agent_brain.world.store import WorldStore
from scripts.fusion.v413.compare import dataset, inventory

# IDs selected from manual inspection. Only this mock controller sees the correspondences.
FIXTURES = {
    "old11": (4, 6, 4, 6, "on"),
    "old12": (8, 2, 7, 1, "inside"),
    "old14": (3, 5, 5, 4, "inside"),
}


def run(out):
    folder = out / "control_examples"
    folder.mkdir(exist_ok=True)
    results = []
    for key, _, frames in dataset(out):
        if key not in FIXTURES:
            continue
        item, support, local, dest, relation = FIXTURES[key]
        pair = [inventory(out, key, r, j)[1] for j, r in enumerate(frames)]
        for binding in ("none", "support", "both"):
            with TemporaryDirectory(dir=folder) as td:
                db = WorldStore(Path(td) / "world.db")
                db.ensure(key)

                def send(typ, changes, source="control", db=db, key=key):
                    revision = db.snapshot(key)["world_revision"]
                    return db.apply(
                        key,
                        {
                            "event_id": f"{key}-{revision}",
                            "robot_id": "R",
                            "source": source,
                            "event_type": typ,
                            "base_revision": revision,
                            "changes": changes,
                        },
                    )

                send("observation", pair[0], "brain")
                send("grasp_confirmed", {"arm": "arm1", "entity_id": item})
                send(
                    "placement_confirmed",
                    {
                        "arm": "arm1",
                        "entity_id": item,
                        "target": support,
                        "relation": relation,
                        "pose": {"frame_id": "test_map", "xyz_m": [0.9, 0.2, 1.2]},
                    },
                )
                before = db.snapshot(key)
                assert not before["robots"]["R"]["visible_ids"]
                after = deepcopy(pair[1])
                for row in after["objects"]:
                    if row["local_id"] == local and binding == "both":
                        row["entity_id"] = item
                    if row["local_id"] == dest and binding != "none":
                        row["entity_id"] = support
                result = send(
                    "observation", after, "brain" if binding == "none" else "control"
                )
                current = db.snapshot(key)
                prev = before["entities"][item - 1]
                now = current["entities"][item - 1]
                live = result["bindings"].get(str(local))
                assert all(
                    prev.get(k) == now.get(k)
                    for k in [
                        "entity_id",
                        "previous_location",
                        "location",
                        "kind",
                        "location_source",
                        "state",
                    ]
                )
                if binding == "both":
                    assert live == item
                name = key + "-" + binding
                write(
                    folder / (name + ".json"),
                    {"events": db.events(key), "state": current},
                )
                results.append(
                    {
                        "case": name,
                        "expected": item,
                        "target": support,
                        "binding": live,
                        "physical_preserved": True,
                        "new_id": bool(live and live > len(before["entities"])),
                    }
                )
    write(folder / "results.json", results)
    for case in results:
        print(case)


if __name__ == "__main__":
    run(Path(sys.argv[1]))
