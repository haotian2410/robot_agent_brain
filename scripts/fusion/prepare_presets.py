"""Snapshot the exact OLS preset inputs and turn-level expectations for a test run."""
import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

LABELS = {"E": "scene_edit", "R": "robot_task", "L": "scene_layout", "Q": "scene_query"}
SOURCE = Path(__file__).resolve().parents[2] / "examples/fusion_v2/presets.txt"


def build_scenarios(text, *, plan_only=False):
    rows = []
    for line in text.splitlines():
        if not line:
            continue
        if line.startswith("["):
            label = line[1:-1]
            sid = int(label.split()[0])
        elif line[0].isdigit():
            rows.append([label, line, [], f"presets/{sid:02d}.json", []])
        else:
            tags, instruction = line.split(" ", 1)
            command, note = instruction.split("|", 1)
            actions = [LABELS[k] for k in tags.lstrip("!?")]
            if tags[0] == "!":
                outcome = "capability_unsupported"
            elif tags[0] == "?":
                outcome = "clarification_required"
            elif "R" in tags:
                outcome = "plan_ready" if plan_only else "simulation_completed"
            else:
                outcome = "answered" if tags == "Q" else "scene_updated"
            rows[-1][2].append(command)
            expectation = "|".join([outcome, "+".join(actions), note])
            if plan_only and outcome == "plan_ready" and actions[0] != "robot_task":
                expectation = json.dumps(dict(outcome=outcome, routes=actions, note=note,
                    assertions={"committed_prefix": actions[:actions.index("robot_task")]}), ensure_ascii=False)
            rows[-1][-1].append(expectation)
    if (len(rows) != 55 or Counter(int(r[0].split()[0]) for r in rows) != {i:5 for i in range(1,12)}
            or [len(r[2]) for r in rows] != [1,1,3,3,4] * 11):
        raise ValueError("unexpected scenario set")
    return [[a,b,"\n".join(c),d,"\n".join(e)] for a,b,c,d,e in rows]


def scene_facts(root, n, out):
    full, = [p for p in (root / "scenes" / str(n)).glob("*.json") if not p.stem.endswith("_files")]
    data = full.read_bytes()
    scene = json.loads(data)
    objects = []
    cameras, arms, grippers = [], [], []
    for o in scene["objects"]:
        oid = o["object_id_in_scene"]
        components = {c["component_type"]: c["properties"] for c in o["components"]}
        meta, driver = components.get("MetadataRef"), components.get("RobotDriver", {})
        if "Camera" in components:
            cameras.append(oid)
        if driver.get("role") != "passive" and driver.get("arm_count", 0) > 0:
            arms.append([oid,driver["arm_count"]])
        if "RobotAttachment" in components:
            grippers.append(oid)
        objects.append(dict(id=oid, name=o["object_name_in_scene"], asset=meta,
                            driver=driver, attachment=components.get("RobotAttachment"),
                            camera=components.get("Camera")))
    ids = [o["id"] for o in objects]
    if not cameras or not arms or len(ids) != len(set(ids)):
        raise ValueError(f"preset {n} lacks a camera, arm or unique ID")
    dst = out / f"{n:02d}.json"
    if dst.is_file() and dst.read_bytes() != data:
        raise ValueError(f"refusing to overwrite a different input at {dst}")
    dst.write_bytes(data)
    return dict(id=n, name=full.name, sha256=sha256(data).hexdigest(), scene_id=scene["scene_id"],
                source_version=scene.get("scene_version"), cameras=cameras, arms=arms, attachments=grippers,
                arm_count=sum(count for _,count in arms), objects=objects)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ols_data", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    target = args.output / "presets"
    target.mkdir(exist_ok=True, parents=True)
    facts = [scene_facts(args.ols_data, n, target) for n in range(1,12)]
    for item in facts:
        print(item["id"],item["arm_count"],item["arms"],item["attachments"],item["cameras"],len(item["objects"]))
    for file, value in (
        ("presets.json", facts), ("matrix.json", build_scenarios(SOURCE.read_text())),
        ("planning-matrix.json", build_scenarios(SOURCE.read_text(), plan_only=True))):
        (args.output / file).write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
