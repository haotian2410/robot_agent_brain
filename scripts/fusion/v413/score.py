"""Audit only the landmark chosen before each new capture. Never import labels in the matcher."""

import sys
from collections import Counter
from pathlib import Path
from statistics import mean, median

from robot_agent_brain.v4.vision import write
from robot_agent_brain.world.association import category, geometry
from scripts.fusion.v412.visual_replay import BASE, assign
from scripts.fusion.v413.compare import dataset, read

VERSIONS = "ABCDEF"
REASONS = {
    "retained_view": "沿用同一视图",
    "control_binding": "控制明确绑定",
    "unique_geometry": "双向唯一，几何一致",
    "new_entity": "没有相容候选",
    "visual_review": "局部图复核",
    "same_frame_pose": "同坐标系三维位置",
    "confirmed_support": "已确认支撑关系",
}


def manual(out):
    new = {
        int(r[0]): tuple(map(int, r[1:]))
        for r in [
            line.split() for line in (out / "new/checked.txt").read_text().splitlines()
        ]
    }
    labels = read(Path(__file__).with_name("landmarks.json"))
    index = {r["index"]: r for r in read(out / "new/frozen.json")}
    for key, goal, pair in dataset(out):
        path = out / "comparisons" / key
        if not (path / "trace.json").exists():
            continue
        info = read(path / "trace.json")
        state = read(path / "snapshot.json")
        a, b = [f["objects"] for f in pair]
        first = {v["ref"]: i for i, v in enumerate(a, 1)}
        ymap = {v["ref"]: v for v in b}
        n = int(key[3:])
        moved = None
        if key.startswith("old"):
            table = labels[key[3:]]
        else:
            if n not in new:
                continue
            who = index[n]
            table = {who["name"]: [*new[n], who["name"]]}
            moved = who["moved"]
        for name, (x, y, label) in table.items():
            before = a[first[x] - 1] if x else {}
            after = ymap[y] if y else {}
            start = first.get(x)
            result = {}
            for code in VERSIONS:
                r = info[code]
                eid = r["map"].get(str(y))
                claimed = next(
                    (int(i) for i, k in r["map"].items() if k == start and int(i) != y),
                    None,
                )
                if not x or not y:
                    status = "缺框"
                elif eid == start:
                    status = "保持"
                elif eid is None:
                    status = "待核验"
                elif eid > len(a):
                    status = "重复新建"
                else:
                    status = "误关联"
                result[code] = {"id": eid, "status": status, "elsewhere": claimed}
            final = result["F"]["id"]
            pending = next((p for p in info["F"]["pending"] if p["local_id"] == y), {})
            if not x:
                why = "首帧无可靠主体框"
            elif not y:
                why = "后帧无可靠主体框"
            elif final:
                why = REASONS.get(
                    state["entities"][final - 1].get("association_reason"), "已关联"
                )
            elif pending.get("reviewed"):
                why = "已复核，未确认"
            elif start not in pending.get("candidates", []):
                why = "原编号不在候选内"
            elif len(pending["candidates"]) > 12:
                why = "候选超出单批容量"
            else:
                why = "证据不足，本轮未复核该行"
            same = bool(x and y and before["kind"] == after["kind"])
            normalized = bool(
                x and y and category(before["kind"]) == category(after["kind"])
            )
            yield {
                "scene": key,
                "name": name,
                "label": label,
                "goal": goal,
                "first_id": start,
                "first_local": x or None,
                "second_local": y or None,
                "before": before.get("kind"),
                "after": after.get("kind"),
                "normal": normalized,
                "same": same,
                "moved": moved,
                "pair_score": round(geometry(before["bbox_2d"], after["bbox_2d"])[0], 3)
                if x and y
                else None,
                "results": result,
                "reason": why,
                "candidates": pending.get("candidates", []),
                "imgs": [f["image"] for f in pair],
                "boxes": [before.get("bbox_2d"), after.get("bbox_2d")],
                "retry": any(f.get("repair") for f in pair),
                "trace": str(path.relative_to(out) / "trace.json"),
            }


def legacy(out):
    data = read(BASE / "anchor_annotations.json")
    scores = {c: [] for c in VERSIONS}
    for key, goal, pair in dataset(out):
        if not key.startswith("old"):
            continue
        trace = read(out / f"comparisons/{key}/trace.json")
        marks = data[
            read(
                next((out / "visual_memory/replays").glob(key[3:] + "-*/result.json"))
            )["key"]
        ]
        first = assign(
            [dict(o, id=i) for i, o in enumerate(pair[0]["objects"], 1)], marks, 0
        )
        for code, r in trace.items():
            second = assign(
                [
                    dict(o, id=r["map"][str(o["ref"])])
                    for o in pair[1]["objects"]
                    if str(o["ref"]) in r["map"]
                ],
                marks,
                1,
            )
            for name in marks:
                scores[code].append([key, name, first.get(name), second.get(name)])
    write(out / "comparisons/iou.json", scores)
    return {k: sum(bool(a and a == b) for _, _, a, b in v) for k, v in scores.items()}


def counts(rows):
    d = {
        "n": len(rows),
        "both": sum(bool(r["first_local"] and r["second_local"]) for r in rows),
        "detected": sum(
            bool(r[x]) for r in rows for x in ("first_local", "second_local")
        ),
        "same": sum(r["same"] for r in rows),
        "normal": sum(r["normal"] for r in rows),
    }
    for v in VERSIONS:
        c = Counter(r["results"][v]["status"] for r in rows)
        d[v] = {s: c[s] for s in ("保持", "待核验", "重复新建", "误关联", "缺框")}
    return d


def groups(out, rows):
    old = [r for r in rows if r["scene"].startswith("old")]
    new = [r for r in rows if r["scene"].startswith("new")]
    first = [
        {**r, "results": {v: {"status": "缺框"} for v in VERSIONS}} if r["retry"] else r
        for r in new
    ]
    first = [
        {**r, "first_local": None, "second_local": None, "same": False, "normal": False}
        if r["retry"]
        else r
        for r in first
    ]
    return {
        "old": counts(old),
        "new": counts(new),
        "movers": counts([r for r in new if r["moved"]]),
        "others": counts([r for r in new if not r["moved"]]),
        "first_pair": counts(first),
        "legacy": legacy(out),
    }


def summarize(out):
    rows = list(manual(out))
    scores = groups(out, rows)
    costs = {v: [] for v in VERSIONS}
    reviews = []
    for key, goal, pair in dataset(out):
        p = out / "comparisons" / key / "trace.json"
        if not p.exists():
            continue
        trace = read(p)
        for v, r in trace.items():
            costs[v].append(median(r["ms"]))
            if r.get("called"):
                proposed = r["review"]
                accepted = {
                    k: e if r["map"].get(k) == e else None for k, e in proposed.items()
                }
                veto = {
                    str(x["local_id"]): x["reason"]
                    for x in r["pending"]
                    if proposed.get(str(x["local_id"]))
                }
                reviews.append(
                    {
                        "scene": key,
                        "goal": goal,
                        "ms": r["review_ms"],
                        "review": accepted,
                        "proposed": proposed,
                        "veto": veto,
                        "failure": (p.parent / "identity_failure.json").exists(),
                        "trace": str(p.relative_to(out)),
                    }
                )
    scores["cost"] = {
        v: {"median": round(median(t), 4), "mean": round(mean(t), 4)}
        for v, t in costs.items()
    }
    scores["reviews"] = reviews
    scores["frames"] = len(costs["A"])
    probe = read(out / "probes/results.json")
    scores["simulation"] = {}
    for fam in ("feedback", "drift", "peers"):
        pp = [x for x in probe if x["family"] == fam]
        scores["simulation"][fam] = {}
        for v in VERSIONS:
            group = [x["results"][v] for x in pp]
            scores["simulation"][fam][v] = {
                "passed": sum(r["passed"] for r in group),
                "location": sum(r["location_ok"] for r in group),
                "errors": sum(bool(r["error"]) for r in group),
                "median": round(median([median(r["ms"]) for r in group]), 4),
            }
    write(out / "comparisons/anchors.json", rows)
    write(out / "comparisons/metrics.json", scores)
    print(scores["legacy"])
    for k in ("old", "new", "movers", "others"):
        print(k, scores[k]["n"], scores[k]["A"], scores[k]["F"])
    print(
        "inspect reverse links:",
        [
            (r["scene"], r["name"], r["results"]["F"]["elsewhere"])
            for r in rows
            if r["results"]["F"]["elsewhere"]
        ],
    )
    return scores, rows


if __name__ == "__main__":
    summarize(Path(sys.argv[1]))
