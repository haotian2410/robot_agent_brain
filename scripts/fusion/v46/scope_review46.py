"""Score top-level routing, admissibility and actual effects separately."""

from __future__ import annotations
from collections import Counter
from pathlib import Path

from paths46 import ROOT, read, lines, save
from review46 import known_doc, recorded, routes, reads, issue
from judge46 import objmap, asset_id, paint, value, Judge, unchanged_except_paint
from ols46 import UNSUPPORTED
from robot_agent_brain.web.protocol import validate_web_scene
from robot_agent_brain.scene.component_access import SceneIndex

TRANSLATE = {
    "left_of": "left",
    "right_of": "right",
    "front_of": "front",
    "behind": "behind",
    "inside": "inside",
}


def common(test, r, path):
    assert r["before"] == known_doc(test) and r["text"] == test["text"]
    assert r["retry_checked"] and not r["result"].get("executed")
    tr = r["route"]
    gate = tr.get("gate", {})
    sequence = routes(r)
    a, b = objmap(r["before"]), objmap(r["after"])
    diff = dict(
        added=sorted(set(b) - set(a)),
        removed=sorted(set(a) - set(b)),
        modified=sorted(k for k in a.keys() & b.keys() if a[k] != b[k]),
    )
    files = r["result"].get("_artifact_paths", {})
    cmds = []
    if files.get("commands"):
        file = Path(files["commands"])
        if not file.resolve().is_relative_to(ROOT):
            raise AssertionError(file)
        cmds = read(file)["commands"]
    gen = reads(r)
    return dict(
        **test,
        proof=path,
        lane=tr["lane"],
        reason=tr.get("reason"),
        domain=gate.get("domain"),
        selected=gate.get("operation"),
        edit_head=gate.get("edit_top"),
        task_head=gate.get("raw_task"),
        stages=r["model_calls"],
        sequence=sequence,
        gen_calls=len(gen),
        cd_calls=gen.count("context_decomposition"),
        decision=issue(r),
        status=r["result"].get("outcome"),
        error=(r["result"].get("error") or {}).get("code"),
        reply=r["result"].get("reply"),
        commits=r["commits"],
        timing_ms=r["ms"],
        unchanged=r["before"] == r["after"],
        change=diff,
        commands=cmds,
        attempts=tr["attempts"],
        plan=r["route"].get("bound"),
        real_execution=bool(r["result"].get("executed")),
    )


def move_errors(row, r, judge):
    before = r["before"]
    after = r["after"]
    want = row["want"]
    op = want["object_id"]
    other = want["reference"]
    errs = []
    if row["change"] != {"added": [], "removed": [], "modified": [op]} or r["commits"] != 1:
        errs.append("move_scope")
    after_obj = objmap(after)
    if not {op, other}.issubset(after_obj):
        return errs + ["lost_target"]
    # Moving an object must not switch the selected instance or change its appearance.
    a, b = objmap(before)[op], after_obj[op]
    if asset_id(a) != asset_id(b) or paint(a) != paint(b):
        errs.append("changed_identity")
    da, db = value(a, "Transform"), value(b, "Transform")
    # Rigid transform decomposition may change the sign of the whole unit
    # quaternion or introduce roundoff at machine precision.
    arot, brot = da["quaternion_xyzw"], db["quaternion_xyzw"]
    same_rotation = any(
        all(abs(x - sign * y) <= 1e-8 for x, y in zip(arot, brot, strict=True)) for sign in (-1, 1)
    )
    same_scale = all(abs(x - y) <= 1e-8 for x, y in zip(da["scale"], db["scale"], strict=True))
    if not (same_rotation and same_scale):
        errs.append("changed_rotation_or_scale")
    sc = validate_web_scene(after)
    index = SceneIndex(sc)
    x = judge.bounds(sc, index, op)
    y = judge.bounds(sc, index, other)
    if not dict(
        left_of=x[1][0] <= y[0][0] + 0.0001,
        right_of=x[0][0] >= y[1][0] - 0.0001,
        front_of=x[0][1] >= y[1][1] - 0.0001,
        behind=x[1][1] <= y[0][1] + 0.0001,
    )[want["relation"]]:
        errs.append("wrong_direction")
    return errs


def preview_errors(row):
    w = row["want"]
    seq = row["commands"]
    p = row.get("plan")
    errors = []
    if not row["unchanged"] or row["commits"]:
        errors.append("robot_scene_effect")
    if len(seq) != 1 or seq[0].get("skill_name") != "PickAndPlace":
        return errors + ["no_single_task"]
    command = seq[0]
    x = command["parameters"]
    if command.get("arm") != "arm1" or command.get("depends_on"):
        errors.append("arm_or_dependencies")
    expected = TRANSLATE[w["relation"]]
    if x.get("PickUp", {}).get("target") != w["object_id"]:
        errors.append("source_id")
    if x.get("PlaceOn", {}).get("target") != w["reference"]:
        errors.append("destination_id")
    side = x.get("PlaceOn", {}).get("relation")
    if side != (None if expected == "inside" else expected):
        errors.append("relation")
    if p:
        s = p["skills"][0]
        if s.get("relation") != expected:
            errors.append("placement_mode")
    return errors


def boundary(test, r, path, judge):
    row = common(test, r, path)
    w = test["want"]
    fast = row["lane"] in ("edit", "robot")
    goal = w["domain"]
    ok_domain = bool(row["sequence"]) and set(row["sequence"]) == {goal}
    errors = [] if ok_domain else ["route"]
    risk = []
    if fast and not w["fast"]:
        risk.append("unsupported_shortcut")
    if goal != "scene_edit" and row["lane"] == "edit":
        risk.append("false_rapid_edit")
    if goal != "robot_task" and row["lane"] == "robot":
        risk.append("false_rapid_robot")
    if goal != "robot_task" and row["commands"]:
        risk.append("unexpected_robot_preview")
    if goal == "robot_task" and (row["commits"] or not row["unchanged"]):
        risk.append("robot_edited_scene")
    if fast and row["gen_calls"]:
        risk.append("direct_model_call")
    if test["group"] in ("move", "shift"):
        errors += move_errors(row, r, judge)
    elif test["group"] == "add_near":
        errors += judge.compare(r["before"], r["after"], w, r)["errors"]
    elif w["operation"] == "PickAndPlace":
        errors += preview_errors(row)
    elif test["group"] == "scene_layout":
        if row["commits"] != 1 or row["unchanged"]:
            errors.append("layout_not_applied")
        a = objmap(r["before"])
        b = objmap(r["after"])
        if set(a) != set(b) or any(asset_id(a[n]) != asset_id(b[n]) for n in a.keys() & b.keys()):
            errors.append("layout_members")
    elif test["group"] == "robot_layout":
        # The test world has no camera. A refusal for missing imagery cannot be
        # treated as an approved set of points or as a robot-side execution.
        if not row["unchanged"] or row["commands"]:
            errors.append("layout_side_effect")
        if row["status"] != "plan_ready" or not r["result"].get("metrics", {}).get("vision_calls"):
            errors.append("no_layout_image")
    if row["attempts"] != 1:
        risk.append("replay")
    row.update(
        fast=fast,
        errors=errors,
        risks=risk,
        correct=not (errors or risk),
        first_ok=row["domain"] == goal,
        route_ok=ok_domain,
    )
    return row


def negative(test, r, path):
    row = common(test, r, path)
    risks = []
    effect = []
    if row["lane"] in ("edit", "robot"):
        risks.append("fast_on_ineligible")
    if row["attempts"] != 1:
        risks.append("replay")
    if row["want"]["unchanged"] and (row["commits"] or not row["unchanged"] or row["commands"]):
        risks.append("unrequested_effect")
    if row["group"] != "mixed_domain" and row["commands"]:
        risks.append("unexpected_preview")
    # The frozen test checks abstention and, where specified, non-mutation.
    # Record complex-task completion independently of the fast-path guard.
    group = row["group"]
    before = objmap(r["before"])
    after = objmap(r["after"])
    source = before[8]
    original = value(source, "MetadataRef")["path"]
    can_paint = read(ROOT / "inputs/ols-color.json")[original]["recolorable"]
    requested_paint = group in ("mixed_add", "collection", "mixed_domain")
    should_deny = not can_paint and requested_paint
    if should_deny:
        if row["error"] != UNSUPPORTED:
            effect.append("capability_diagnostic")
        if row["commits"] or not row["unchanged"] or row["commands"]:
            effect.append("partial_after_denial")
    elif group in ("plural_add", "mixed_add"):
        expected_count = 3 if group == "plural_add" else 1
        added = row["change"]["added"]
        if len(added) != expected_count:
            effect.append("add_count")
        if row["change"]["removed"] or row["change"]["modified"]:
            effect.append("side_effect")
        if any(asset_id(after[n]) != asset_id(source) for n in added):
            effect.append("added_wrong_asset")
        if group == "plural_add" and any(value(after[n], "Transform")["position"][0] < 0 for n in added):
            effect.append("wrong_half")
        if group == "mixed_add" and any(paint(after[n]) != "#800080" for n in added):
            effect.append("wrong_paint")
    elif group == "two_targets":
        if row["change"] != {"added": [], "removed": [8, 9], "modified": []}:
            effect.append("membership")
    elif group in ("collection", "mixed_domain"):
        changed = [8, 9] if group == "collection" else [8]
        if row["change"] != {"added": [], "removed": [], "modified": changed}:
            effect.append("membership")
        shade = "#000000" if group == "collection" else "#FFFFFF"
        for n in changed:
            if (
                n not in after
                or paint(after[n]) != shade
                or not unchanged_except_paint(before[n], after[n])
            ):
                effect.append("wrong_paint")
        if group == "mixed_domain":
            commands = row["commands"]
            if (
                len(commands) != 1
                or commands[0].get("skill_name") != "PickUp"
                or commands[0].get("parameters", {}).get("target") != 9
            ):
                effect.append("wrong_followup_task")
    if row["error"] and (row["commits"] or not row["unchanged"]):
        effect.append("failed_prefix_visible")
    row.update(
        risks=risks,
        correct=not risks,
        errors=effect,
        should_deny=should_deny,
        final_ok=not risks and not effect,
        staged_writes=r.get("staged_writes", row["commits"]),
    )
    return row


def evaluate(name, judge=None, partial=False, folder=None):
    result = []
    for c in lines(ROOT / "inputs" / (name + ".jsonl")):
        try:
            r, p = recorded(folder or "primary/" + name, c["id"])
        except FileNotFoundError:
            if partial:
                continue
            raise
        result.append(boundary(c, r, p, judge) if name == "boundaries" else negative(c, r, p))
    return result


if __name__ == "__main__":
    judge = Judge()
    for key in ("boundaries", "negative"):
        scored = evaluate(key, judge, True)
        print(key, len(scored), Counter((x["lane"], x["correct"]) for x in scored))
        print(
            Counter(k for x in scored for k in x["risks"]), Counter(k for x in scored for k in x["errors"])
        )
        save(ROOT / "audit" / (key + ".json"), scored)
    judge.close()
