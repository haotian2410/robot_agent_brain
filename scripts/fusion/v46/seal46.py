"""Freeze all decision logic and labels before opening validation results."""

from pathlib import Path
import shutil
import re
import csv
import ast
from collections import Counter
from paths46 import B, C, ROOT, HISTORY, digest, read, freeze, lines, dump_jsonl
from cases46 import edits, dev
from fixtures46 import Fixtures

CODE = Path(__file__).parent


def materialize():
    fx = Fixtures()
    dump_jsonl(ROOT / "development/development.jsonl", dev(fx))
    dump_jsonl(ROOT / "inputs/edits.jsonl", edits(fx))
    fx.close()


def history():
    rows = []
    for i, row in enumerate(csv.DictReader((B / "history.csv").open(encoding="utf-8-sig")), 1):
        d = HISTORY / row["证据目录"]
        recipes = d / "canonical_payload.json"
        p = read(recipes) if recipes.is_file() else None
        route = ast.literal_eval(row["实际路由"])
        edit = (p or {}).get("scene_edit")
        aim = None
        if edit and len(edit["operations"]) == 1 and route == ["scene_edit"]:
            op = edit["operations"][0]
            target = next(s for s in edit["entities"] if s["entity_id"] == op["target"])
            if (
                op["operation"] in ("add", "remove", "update_properties")
                and target["count"] == 1
                and target["quantity_mode"] == "single"
                and not target["all_available"]
            ):
                aim = op["operation"]
        files = {
            n: digest((d / n).read_bytes())
            for n in ("before_scene.json", "scene.json", "canonical_payload.json")
            if (d / n).is_file()
        }
        rows.append(
            dict(
                id=f"H{i:03}",
                session=row["会话"],
                source=row["证据目录"],
                text=row["任务"],
                suite=row["批次"],
                case=[row["批次"], row["矩阵"], row["Excel 行"]],
                turn=int(row["轮次"]),
                outcome=row["状态"],
                label=row["预期"],
                route=route,
                reference=aim,
                files=files,
            )
        )
    assert len(rows) == 354 and len(set(tuple(r["case"]) for r in rows)) == 175
    assert Counter(r["reference"] for r in rows) == {
        None: 245,
        "add": 69,
        "remove": 5,
        "update_properties": 35,
    }
    dump_jsonl(ROOT / "inputs/history.jsonl", rows)


def seal():
    history()
    original = read(B / "heads/training.json")
    norm = lambda s: re.sub(r"[，。！？?!.\s,]", "", s.casefold().replace(" ", ""))
    train = {
        norm(t)
        for t in [
            *original["task"],
            *read(C / "training.json")["domain"],
            *read(C / "edited_training.json"),
            *read(C / "domain_extra.json"),
        ]
    }
    dv = {norm(r["text"]) for r in lines(ROOT / "development/development.jsonl")}
    dv.update(norm(r["text"]) for r in read(ROOT / "development/guard2/out.json"))
    audit = {}
    for group, n in [("edits", 220), ("boundaries", 80), ("negative", 60), ("memory", 40)]:
        data = lines(ROOT / "inputs" / (group + ".jsonl"))
        assert len(data) == n and sum(r["lang"] == "zh" for r in data) == n * 4 // 5
        phrases = {norm(t) for row in data for t in row.get("steps", [row["text"]])}
        audit[group] = dict(
            count=n,
            distinct=len(phrases),
            train_overlap=sorted(train & phrases),
            dev_overlap=sorted(dv & phrases),
        )
        if train & phrases or dv & phrases:
            raise ValueError(audit[group])
    policy = []
    for row in lines(B / "robot.jsonl"):
        if row["id"] in {"E042", "E083"}:
            policy.append(
                dict(id=row["id"], text=row["text"], old=row["task"], new="scene_edit", expected="full")
            )
        elif row["id"] == "E072":
            policy.append(
                dict(
                    id=row["id"],
                    text=row["text"],
                    old=row["task"],
                    new="robot_task",
                    expected="PickAndPlace",
                )
            )
    freeze(ROOT / "inputs/robot-policy.json", policy)
    refs = {}
    for r in lines(B / "robot.jsonl"):
        ev = r["modes"]["sim_truth"]
        for f in ["scene_path", "image"]:
            if ev.get(f) and ev[f] not in refs:
                refs[ev[f]] = digest(Path(ev[f]).read_bytes())
    freeze(ROOT / "inputs/robot-sources.json", refs)
    lock = ROOT / "freeze"
    lock.mkdir(exist_ok=True)
    paths = (
        list((ROOT / "inputs").rglob("*.json*"))
        + list((B / "heads").glob("*"))
        + list(C.glob("*.npz"))
        + [
            B / "robot.jsonl",
            B / "history.csv",
            B / "config/webeditor_aliases.json",
            B / "catalog/joints.json",
            B / "catalog/geometry.json",
        ]
    )
    for name in [
        "runtime46.py",
        "route46.py",
        "service46.py",
        "edit46.py",
        "slots46.py",
        "ols46.py",
        "paths46.py",
        "baselines46.py",
    ]:
        dest = lock / name
        if not dest.exists():
            shutil.copyfile(CODE / name, dest)
        assert (CODE / name).read_bytes() == dest.read_bytes()
        paths.append(dest)
    files = {str(f.relative_to(ROOT)): digest(f.read_bytes()) for f in paths}
    freeze(
        lock / "manifest.json",
        dict(sha256=files, overlap=audit, policy=policy, prior=digest((B / "sha256").read_bytes())),
    )
    print("sealed", digest(files), audit)


def check():
    for name, sig in read(ROOT / "freeze/manifest.json")["sha256"].items():
        path = Path(name)
        f = CODE / path.name if path.parent.name == "freeze" and path.suffix == ".py" else ROOT / path
        if digest(f.read_bytes()) != sig:
            raise ValueError("changed after lock " + str(f))
    for path, sha in read(ROOT / "inputs/robot-sources.json").items():
        if digest(Path(path).read_bytes()) != sha:
            raise ValueError("changed static scene " + path)


if __name__ == "__main__":
    if not (ROOT / "inputs/edits.jsonl").exists():
        materialize()
    seal()
    check()
