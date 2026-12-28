"""Join real response files to the turn that caused each model call, for diagnosis only.

Nothing in here authorizes a request or changes planning decisions. Numeric
position labels, expected operations and old snapshots never enter the engines.
"""

from collections import Counter
import sys

from locked_r2 import checked, R2, ROOT
from paths46 import read, save
from judge46 import Judge, ordered, load, gap
from score_pairs import EDIT_GROUPS, METRIC, APPROACHES, MOVES
from review46 import stats, reads
from robot_agent_brain.web.protocol import validate_web_scene
from robot_agent_brain.scene.component_access import SceneIndex


def evidence(tag, event):
    entries = []
    resp = event["result"]
    for call in resp.get("metrics", {}).get("model_call_details", []):
        name = call["stage"]
        item = dict(
            stage=name,
            seconds=call.get("elapsed_seconds"),
            tokens=call.get("total_tokens"),
            status=call.get("status"),
        )
        path = R2 / tag / "runtime/traces" / name / (call["request_id"] + ".json")
        if path.is_file():
            item["evidence"] = str(path.relative_to(ROOT))
            blob = read(path)
            assert blob["task_id"] == event["task_id"]
            assert blob["call"]["request_id"] == call["request_id"]
            assert blob["call"]["stage"] == name
            for h in ("schema_sha256", "prompt_sha256"):
                if call.get(h):
                    assert call[h] == blob["call"][h]
            # C+D and JEV share the outer conversation turn. Every separate U
            # operation has its own inner request. Successful child directories
            # remain in the session tree; aborted transactions remove them.
            part = blob["turn"]
            assert part
            if name in ("context_decomposition", "decision_router"):
                assert part == "web-" + str(blob["task_id"])
            elif name == "task_understanding" and not event["aborted"]:
                assert (R2 / tag / "runtime/service" / event["session"] / part).is_dir()
            item["turn_id"] = part
            if name == "context_decomposition":
                item["response"] = blob.get("response")
                item["verbatim"] = event["text"] in str(item["response"])
            if name == "task_understanding":
                item["ops"] = (blob.get("expanded") or {}).get("scene_edit", {}).get("operations", [])
                item["response"] = blob.get("response")
        entries.append(item)
    assert len([x for x in entries if x["stage"] != "decision_router"]) == len(reads(event))
    return entries


def test_goal(judge, row, event, info):
    """Measure the requested footprint against the table and pre-existing items.

    A positive margin only establishes that this AABB fits on the tabletop.
    No robot reachability, path or fine contact claims are made.
    """
    if len(info.get("add", ())) != 1:
        return {}
    n = info["add"][0]
    sc = validate_web_scene(event["after"])
    idx = SceneIndex(sc)
    editor = judge.lab.svc.app.pipeline.scene_editor
    table = editor._default_surface_id(sc, judge.lab.svc.app.defaults)
    w = row["want"]
    tbl = judge.bounds(sc, idx, table)
    item = judge.bounds(sc, idx, n)
    if "x_cm" in w:
        requested = [w["x_cm"] * 0.01, w["y_cm"] * 0.01]
    else:
        ref = judge.bounds(sc, idx, w["reference"])
        x, y = ordered(*ref)[:2]
        dx, dy = {"left_of": (-1, 0), "right_of": (1, 0), "front_of": (0, 1), "behind": (0, -1)}[
            w["relation"]
        ]
        distance = w["center_cm"] * 0.01
        requested = [x + distance * dx, y + distance * dy]
    center = ordered(*item)
    desired = tuple([bounds[i] + requested[i] - center[i] for i in (0, 1)] for bounds in item)
    margin = min(min(desired[0][k] - tbl[0][k], tbl[1][k] - desired[1][k]) for k in (0, 1))
    others = [
        obj.object_id_in_scene
        for obj in sc.objects
        if idx.metadata_type(obj.object_id_in_scene) == "model"
        and obj.object_id_in_scene not in (table, n)
    ]
    nearest = min((gap(desired, judge.bounds(sc, idx, k)) for k in others), default=None)
    return dict(
        requested_xy_m=requested,
        actual_xy_m=center[:2],
        margin_mm=round(margin * 1000, 3),
        clearance_mm=round(nearest * 1000, 3) if nearest is not None else None,
        bbox_clear=margin >= 0 and (nearest is None or nearest >= 0),
    )


def add_diagnostics(rows, judge):
    out = []
    for case in rows:
        item = {k: case[k] for k in ("id", "text", "group", "want")}
        for t in APPROACHES:
            measured = case[t]
            e = load(ROOT / measured["proof"])["turns"][0]
            calls = evidence(t, e)
            if measured["fast"]:
                assert not calls and e["route"]["gate"]["embedding_calls"] == 1
            obs = dict(
                calls=calls,
                gen=measured["gen"],
                ms=measured["ms"],
                lane=measured["lane"],
                public=measured["published"],
                correct=measured["correct"],
                outcome=measured["status"],
                has_commands=measured["preview"],
                errors=measured["errors"],
                facts=measured["detail"],
                evidence=measured["proof"],
                assumptions=e["result"].get("assumptions"),
            )
            if case["group"] in METRIC:
                obs["footprint"] = test_goal(judge, case, e, obs["facts"])
            item[t] = obs
        out.append(item)
    return out


def profile(rows, t):
    m = [x[t] for x in rows]
    times = {}
    for stage in sorted({call["stage"] for row in m for call in row["calls"]}):
        values = [c for r in m for c in r["calls"] if c["stage"] == stage]
        times[stage] = dict(
            calls=len(values),
            unlinked=sum("evidence" not in c for c in values),
            errors=Counter(c["status"] for c in values if c["status"] != "succeeded"),
            tokens=stats(c["tokens"] for c in values),
            t_ms=stats(c["seconds"] * 1000 for c in values if c["seconds"] is not None),
        )
    return dict(
        n=len(m),
        calls=times,
        committed=[r["id"] for r in rows if r[t]["public"]],
        incorrect=[r["id"] for r in rows if not r[t]["correct"]],
        robot=[r["id"] for r in rows if r[t]["has_commands"]],
        outside=[
            r["id"] for r in rows if "footprint" in r[t] and r[t]["footprint"].get("bbox_clear") is False
        ],
        by_status=Counter(r["outcome"] for r in m),
    )


def main(partial=False):
    checked()
    folder = R2 / "audit"
    suffix = "-partial" if partial else ""
    source = read(folder / ("fresh" + suffix + ".json"))
    j = Judge()
    try:
        data = add_diagnostics(source, j)
    finally:
        j.close()
    groups = {
        "simple": EDIT_GROUPS,
        "move": MOVES,
        "move_robot": ["move_robot"],
        "guards": ["guards"],
        **{x: [x] for x in METRIC},
    }
    report = {}
    for label, ids in groups.items():
        xs = [r for r in data if r["group"] in ids]
        if not xs:
            continue
        report[label] = {t: profile(xs, t) for t in APPROACHES}
        print(
            label,
            [
                (k, x["n"], len(x["committed"]), len(x["incorrect"]), x["outside"])
                for k, x in report[label].items()
            ],
        )
    save(folder / ("trace" + suffix + ".json"), dict(breakdown=report, rows=data))


if __name__ == "__main__":
    main("--partial" in sys.argv)
