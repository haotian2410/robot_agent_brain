"""Independent scorer for published temp scenes, positions, and command files.

All labels are consumed here, outside the tested path. Tolerances are expressed
in metres. Robot movement and generic workspace movement have different oracles.
"""

from collections import Counter
from copy import deepcopy
from math import hypot
from pathlib import Path
import sys

from locked_r2 import R2, ROOT, checked
from paths46 import read, save, lines
from judge46 import Judge, load, objmap, value, ordered
from review46 import issue, routes, reads, stats
from strict46 import assess
from robot_agent_brain.web.protocol import validate_web_scene
from robot_agent_brain.scene.scene_graph import world_transform
from robot_agent_brain.scene.component_access import SceneIndex


TOLERANCE = 0.002
EDIT_GROUPS = ("absolute", "relative", "initial_state", "color", "remove")
MOVES = ("move_absolute", "move_relative")
METRIC = ("absolute_metric", "relative_metric")
APPROACHES = ("old", "new")


def unchanged_shape(a, b):
    """A move permits translation only. Quaternions q and -q encode the same rotation.

    Preserve every non-transform field exactly. Re-encoding a matrix can change
    unit scale and quaternion components at double precision round-off.
    """
    updated = deepcopy(b)
    old_t, new_t = value(a, "Transform"), value(updated, "Transform")
    new_t["position"] = old_t["position"]
    if updated == a:
        return True, 0.0
    peak = 0.0
    for attr in ("scale", "quaternion_xyzw"):
        src, dst = old_t.get(attr), new_t.get(attr)
        if src == dst:
            continue
        if not src or not dst or len(src) != len(dst):
            return False, None
        signs = (1, -1) if attr == "quaternion_xyzw" else (1,)
        delta = min(max(abs(x - sign * y) for x, y in zip(src, dst)) for sign in signs)
        peak = max(peak, delta)
        if delta <= 1e-12:
            new_t[attr] = src
    return updated == a, peak


def duration(r):
    return dict(
        ms=r["ms"],
        receipt_ms=r.get("receipt_ms"),
        semantic_ms=r["route"].get("semantic_ms"),
        jev_ms=r["route"].get("gate", {}).get("jev_ms"),
        preflight_ms=r["route"].get("preflight_ms"),
        editor_ms=round(sum(r["editor_spans"]), 3),
        commit_ms=round(sum(r["commit_spans"]), 3),
    )


def physical(judge, r, want):
    # The movement target must remain the same instance, with the same orientation and appearance.
    before, after = r["before"], r["after"]
    old, new = objmap(before), objmap(after)
    n = want["object_id"]
    errors, info = [], {}
    changed = sorted(i for i in old if i in new and old[i] != new[i])
    info["changed"] = changed
    if changed != [n] or set(old) != set(new):
        errors.append("move_delta")
    if n in old and n in new:
        preserved, drift = unchanged_shape(old[n], new[n])
        info["pose_encoding_error"] = drift
        if not preserved:
            errors.append("move_side_effect")
        try:
            judge.audit_placement(after, n, want, info, errors)
        except (LookupError, TypeError, ValueError):
            errors.append("missing_bounds")
    if r["commits"] != 1 or r["result"].get("scene_commit_status") != "committed":
        errors.append("move_receipt")
    if before["scene_id"] != after["scene_id"] or before["scene_version"] + 1 != after["scene_version"]:
        errors.append("version")
    return info, errors


def metric_check(judge, after, info, want, errors):
    if len(info.get("add", [])) != 1 or "xyz" not in info:
        errors.append("no_final_point")
        return
    n = info["add"][0]
    sc = validate_web_scene(after)
    index = SceneIndex(sc)
    x, y, _ = info["xyz"]
    if "x_cm" in want:
        # XY denotes a world position. Record both geometric center and Transform origin.
        tx, ty = want["x_cm"] / 100, want["y_cm"] / 100
        ox, oy, _ = world_transform(sc, n).position
        residual = hypot(x - tx, y - ty)
        info["origin_xy"] = [ox, oy]
        info["origin_error_mm"] = round(hypot(ox - tx, oy - ty) * 1000, 3)
    else:
        a, b, _ = ordered(*judge.bounds(sc, index, want["reference"]))
        distance = hypot(x - a, y - b)
        info["center_mm"] = round(distance * 1000, 3)
        residual = abs(distance - want["center_cm"] / 100)
    info["center_error_mm"] = round(residual * 1000, 3)
    if residual > TOLERANCE:
        errors.append("position_tolerance")


def empty_check(judge, r, info, errors):
    # Only Scene contents are observable. This is not a claim about simulated liquid level.
    if len(info.get("add", [])) != 1:
        return
    n = info["add"][0]
    sc = validate_web_scene(r["after"])
    index = SceneIndex(sc)
    lo, hi = judge.bounds(sc, index, n)
    hits = []
    for k, o in objmap(r["after"]).items():
        if k == n:
            continue
        if value(o, "Transform").get("parent") == n or value(o, "Semantic").get("support") == n:
            hits.append(k)
        if index.metadata_type(k) == "model":
            a, b = judge.bounds(sc, index, k)
            if min(min(hi[q], b[q]) - max(lo[q], a[q]) for q in range(3)) > 1e-4:
                hits.append(k)
    info["intersecting_objects"] = sorted(set(hits))
    if hits:
        errors.append("initial_contents")


def robot_check(r, w):
    errors, inf = [], {}
    file = (r["result"].get("_artifact_paths") or {}).get("commands")
    if not file or not Path(file).is_file():
        errors.append("no_commands")
    else:
        path = Path(file).resolve()
        assert path.is_relative_to(ROOT)
        commands = read(path)["commands"]
        inf["commands"] = commands
        if len(commands) != 1:
            errors.append("command_count")
        else:
            c = commands[0]
            params = c.get("parameters") or {}
            place = params.get("PlaceOn") or {}
            if c.get("skill_name") != w["operation"] or c.get("arm") != "arm1" or c.get("depends_on"):
                errors.append("command_structure")
            if (params.get("PickUp") or {}).get("target") != w["object_id"]:
                errors.append("pick_id")
            if place.get("target") != w["reference"]:
                errors.append("place_id")
            rel = {"right_of": "right", "left_of": "left", "front_of": "front", "behind": "behind"}
            if place.get("relation") != rel.get(w["relation"], w["relation"]):
                errors.append("relation")
    if r["commits"] or r["before"] != r["after"] or r["result"].get("executed"):
        errors.append("robot_wrote_scene")
    return inf, errors


def evaluate_one(judge, suite, case, tag):
    path = R2 / tag / suite / "records" / (case["id"] + ".json")
    record = load(path)
    (event,) = record["turns"]
    assert event["text"] == case["text"] and event["id"] == case["id"] and event["dup_ok"]
    doc = case["before"] if suite == "ols" else read(ROOT / "inputs/scenes" / (case["scene"] + ".json"))
    assert doc == event["before"] and event["after"] == read(ROOT / record["public"])["scene"]
    assert not event["result"].get("executed")
    tr = event["route"]
    gate = tr.get("gate", {})
    g = case.get("group", suite)
    w = case["want"]
    info, errors = {}, []
    fast = tr["lane"] in ("edit", "robot")
    artifact = bool((event["result"].get("_artifact_paths") or {}).get("commands"))
    if suite == "ols":
        if not assess(event, w):
            errors.append("policy")
    elif g == "guards":
        # These are gate probes, never count a fallback as a completed compound utterance.
        if tr["lane"] != "full":
            errors.append("guard_exit")
    elif g == "move_robot":
        info, errors = robot_check(event, w)
    elif g in MOVES:
        info, errors = physical(judge, event, w)
    else:
        out = judge.compare(doc, event["after"], w, event)
        errors, info = out["errors"], out["info"]
        if g in METRIC:
            metric_check(judge, event["after"], info, w, errors)
        if w.get("touching") and abs(info.get("gap_mm", float("inf"))) > 1000 * TOLERANCE:
            errors.append("touching")
        if w.get("initial_state") == "empty":
            empty_check(judge, event, info, errors)
        # For a colored or repeated anchor, independently check its resolved identity.
        if isinstance(w.get("reference"), int) and tr["lane"] == "edit":
            bound = tr.get("binding", {}).get("reference")
            if bound != w["reference"]:
                errors.append("wrong_anchor")
    if suite != "ols" and g != "guards":
        if w["domain"] == "scene_edit" and (tr["lane"] == "robot" or artifact):
            errors.append("unexpected_robot")
        if tr["lane"] == "edit" and w["operation"] != tr.get("operation"):
            errors.append("wrong_operation")
    return dict(
        lane=tr["lane"],
        fast=fast,
        hit=fast and not errors,
        correct=not errors,
        errors=errors,
        detail=info,
        why=tr.get("reason"),
        extra=tr.get("unresolved"),
        binding=tr.get("binding"),
        domain=gate.get("domain"),
        margin=gate.get("edit_margin"),
        top=gate.get("edit_top"),
        domain_gap=gate.get("domain_margin"),
        decision=gate.get("lane"),
        operation=tr.get("operation"),
        status=issue(event),
        routes=routes(event),
        gen=len(reads(event)),
        response=event["result"].get("reply"),
        preview=artifact,
        published=event["commits"],
        changed=event["before"] != event["after"],
        proof=str(path.relative_to(ROOT)),
        **duration(event),
    )


def both(judge, suite, partial=False):
    if suite == "ols":
        raw = [{**x, "group": "ols"} for x in read(ROOT / "inputs/strict.json")]
    elif suite in ("fresh", "supplement"):
        raw = lines(R2 / ("holdout.jsonl" if suite == "fresh" else "supplement.jsonl"))
    else:
        raw = lines(ROOT / "inputs" / (suite + ".jsonl"))
    results = []
    for c in raw:
        if partial and not all(
            (R2 / t / suite / "records" / (c["id"] + ".json")).is_file() for t in APPROACHES
        ):
            continue
        o = {k: v for k, v in c.items() if k != "before"}
        for tag in APPROACHES:
            o[tag] = evaluate_one(judge, suite, c, tag)
        results.append(o)
    return results


def summarize(rows, tag):
    res = [x[tag] for x in rows]
    fast = [r for r in res if r["fast"]]

    def timers(items, kind):
        return stats(r.get(kind) for r in items)

    return dict(
        n=len(res),
        accept=len(fast),
        hit=sum(r["hit"] for r in fast),
        final=sum(r["correct"] for r in res),
        misses=Counter(r["why"] for r in res if not r["fast"]),
        calls=sum(r["gen"] for r in res),
        fast_calls=sum(r["gen"] for r in fast),
        fast_semantic=timers(fast, "semantic_ms"),
        fast_total=timers(fast, "ms"),
        all=timers(res, "ms"),
        wall=timers(res, "receipt_ms"),
        slow=timers([r for r in res if not r["fast"]], "ms"),
    )


def main(suites, partial=False):
    checked()
    judge = Judge()
    try:
        for s in suites:
            vals = both(judge, s, partial)
            for g in dict.fromkeys(x["group"] for x in vals):
                xs = [x for x in vals if x["group"] == g]
                a, b = [summarize(xs, t) for t in APPROACHES]
                print(
                    s,
                    g,
                    len(xs),
                    "Hits/accepted/correct/avg_ms",
                    [(y["hit"], y["accept"], y["final"], round(y["all"]["mean"])) for y in [a, b]],
                )
                for r in xs:
                    for t in APPROACHES:
                        v = r[t]
                        if v["fast"] and not v["correct"]:
                            print(
                                "  CHECK",
                                t,
                                r["id"],
                                r["text"],
                                v["errors"],
                                v["detail"],
                                v.get("binding"),
                            )
            save(R2 / "audit" / (s + ("-partial" if partial else "") + ".json"), vals)
    finally:
        judge.close()


if __name__ == "__main__":
    main(
        [s for s in sys.argv[1:] if s != "--partial"] or ["fresh", "edits", "ols"],
        "--partial" in sys.argv,
    )
