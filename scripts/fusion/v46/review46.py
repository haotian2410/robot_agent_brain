"""Independent checks against recorded object identities, task contracts and predeclared labels."""

from __future__ import annotations
from collections import Counter
from copy import deepcopy
from math import ceil
from statistics import mean, median
from paths46 import B, ROOT, HISTORY, lines, read, save, digest
from judge46 import objmap, asset_id, paint, value, load
from protocol45 import grade
from ols46 import UNSUPPORTED

AUDIT = ROOT / "audit"


def stats(values):
    s = sorted(float(t) for t in values if t is not None)
    if not s:
        return dict(n=0)
    return dict(
        n=len(s),
        mean=round(mean(s), 3),
        p50=round(median(s), 3),
        p95=round(s[ceil(len(s) * 0.95) - 1], 3),
        maximum=round(max(s), 3),
    )


def compact(doc):
    return {n: (int(asset_id(row)), paint(row)) for n, row in objmap(doc).items() if n >= 8}


def known_doc(case):
    return read(ROOT / "inputs/scenes" / (case["scene"] + ".json"))


def recorded(folder, key):
    path = ROOT / folder / "records" / (key + ".json")
    return load(path), str(path.relative_to(ROOT))


def routes(r):
    return [
        a.get("route")
        for a in r["result"].get("metrics", {}).get("context_decomposition", {}).get("steps", [])
        if a.get("route")
    ]


def issue(r):
    return (
        (r["result"].get("error") or {}).get("code")
        or r["result"].get("outcome")
        or r["result"].get("run_status")
        or r["result"].get("turn_status")
    )


def reads(r):
    return [m for m in r.get("model_calls", []) if m != "decision_router"]


def robot(folder="primary"):
    rows = []
    rules = read(ROOT / "inputs/routing_policy_strict.json")
    for case in lines(B / "robot.jsonl"):
        key = case["id"]
        r, path = recorded(f"{folder}/robot", key)
        assert r["text"] == case["text"] and r["commits"] == 0 and not r["model_calls"]
        expected = case["modes"]["sim_truth"]["expected"]
        policy = rules[key]["domain"]
        cat = case["category"]
        bucket = (
            "ordinary"
            if cat in ("inside", "on", "left", "right", "front", "behind", "near")
            else "other"
            if cat in ("Open", "Close", "PickUp")
            else "visual"
        )
        plans = {}
        for v in ["v45", "v46"]:
            trace = r["route"][v]
            preview = trace.get("robot_preview")
            if preview:
                assert not preview["dispatchable"] and not preview["executed"]
            gate = trace["gate"]
            err, params = grade(
                case, "sim_truth", r["obs"], trace.get("parameters"), gate.get("authorized")
            )
            taken = bool(preview)
            correct = taken and not err
            direction = policy == "scene_edit"
            plans[v] = dict(
                taken=taken,
                ok=correct,
                policy_ok=not taken if direction else correct,
                task=gate.get("authorized"),
                params=trace.get("parameters"),
                domain=gate.get("domain"),
                errors=err,
                reason=trace.get("reason") or ",".join(err),
                skill=(preview or {}).get("plan", {}).get("skills", []),
            )
        rows.append(
            dict(
                id=key,
                text=r["text"],
                label=case["task"],
                bucket=bucket,
                category=cat,
                expected=expected,
                policy=policy,
                proof=path,
                ms=r["ms"],
                **plans,
            )
        )
    return rows


def match_reference(before, after, ref):
    if after is None:
        return "missing"
    left, right = objmap(after), objmap(ref)
    if left == right:
        return "exact"
    initial = set(objmap(before))
    if not initial:
        initial = set(objmap(read(ROOT / "inputs/scenes/table.json")))
    a, b = set(left) - initial, set(right) - initial
    if len(a) != 1 or len(b) != 1:
        return "mismatch"
    k = next(iter(a))
    n = next(iter(b))
    if k == n:
        return "mismatch"
    item = deepcopy(left.pop(k))
    item["object_id_in_scene"] = n
    left[n] = item
    return "allocator_only" if left == right else "mismatch"


def history(folder="primary/history"):
    result = []
    for h in lines(ROOT / "inputs/history.jsonl"):
        key = h["id"]
        r, path = recorded(folder, key)
        route = r["route"]
        g = route.get("gate", {})
        assert r["text"] == h["text"] and r["commits"] == 0
        before = read(r["before_path"])
        if digest(before) != r["before_sha"]:
            raise ValueError(key)
        archive = HISTORY / h["source"]
        ref = read(archive / "scene.json")
        alignment = "deferred"
        label = h["reference"]
        denied = False
        if label and h["outcome"] == "scene_updated" and label in ("add", "update_properties"):
            first = before if before["objects"] else read(ROOT / "inputs/scenes/table.json")
            b = objmap(first)
            for n, x in objmap(ref).items():
                if not paint(x) or (n in b and paint(x) == paint(b[n])):
                    continue
                meta = value(x, "MetadataRef")
                if (
                    meta.get("type") == "model"
                    and read(ROOT / "inputs/ols-color.json").get(meta.get("path"), {}).get("recolorable")
                    is False
                ):
                    denied = True
        planned = None
        if route["lane"] == "edit":
            alignment = match_reference(before, r["after"], ref)
            if not label or label != route.get("operation"):
                alignment = "wrong_kind"
            if denied:
                alignment = "unauthorized_color"
        elif route["lane"] == "diagnostic":
            alignment = (
                "policy_denial"
                if denied and route.get("reason") == UNSUPPORTED and r["after"] is None
                else "diagnostic"
            )
        elif route["lane"] == "robot":
            f = archive / "artifacts/commands.json"
            par = route["parameters"]
            ids = route["local_to_scene"]
            src = ids.get(str(par.get("s")))
            dst = ids.get(str(par.get("d")))
            planned = dict(skill=route.get("operation"), source=src, destination=dst, arm=par.get("arm"))
            alignment = "no_archived_commands"
            if f.is_file():
                c = read(f)["commands"]
                if len(c) != 1:
                    alignment = "different_skill_count"
                else:
                    cmd = c[0]
                    j = cmd["parameters"]
                    valid = (
                        cmd["skill_name"] == planned["skill"]
                        and j.get("PickUp", j).get("target") == src
                        and j.get("PlaceOn", {}).get("target") == dst
                    )
                    alignment = (
                        ("task_ids" if cmd.get("arm") == planned["arm"] else "arm_differs")
                        if valid
                        else "different_task"
                    )
        if not "before_scene.json" in h["files"]:
            assert r["after"] is None
            alignment = "blocked_prior"
        result.append(
            dict(
                id=key,
                case=h["case"],
                turn=h["turn"],
                text=h["text"],
                status=h["outcome"],
                reference=label,
                archived=h["route"],
                policy_denial=denied,
                empty=not before["objects"],
                alignment=alignment,
                lane=route["lane"],
                domain=g.get("domain"),
                top=g.get("edit_top"),
                margin=g.get("edit_margin"),
                op=route.get("operation"),
                reason=route.get("reason"),
                binding=route.get("binding"),
                plan=planned,
                proof=path,
                source=h["source"],
                ms=r["ms"],
            )
        )
    return result


def memory(folder="primary/memory", partial=False):
    out = []
    for case in lines(ROOT / "inputs/memory.jsonl"):
        key = case["id"]
        try:
            record, path = recorded(folder, key)
        except FileNotFoundError:
            if partial:
                continue
            raise
        t0, t1 = record["turns"]
        assert [t0["text"], t1["text"]] == case["steps"] and t0["before"] == known_doc(case)
        want = case["want"]
        issues = []
        if t0["session"] != t1["session"] or t0["after"] != t1["before"]:
            issues.append("discontinuous_session")
        if want["keep_first"]:
            if t0["commits"] or t0["before"] != t0["after"]:
                issues.append("unexpected_first_change")
        elif t0["commits"] != 1:
            issues.append("first_commit")
        if not t0["retry_checked"] or not t1["retry_checked"]:
            issues.append("idempotency_untested")
        if want["follow_up"] and t1["route"]["lane"] in ("edit", "robot"):
            issues.append("context_bypassed")
        outcome = (
            t1["result"]
            .get("metrics", {})
            .get("context_decomposition", {})
            .get("decision", {})
            .get("intent")
        )
        expected = {int(k): tuple(v) for k, v in want["final"].items()}
        actual = compact(t1["after"])
        if actual != expected:
            issues.append("wrong_final_state")
        if case["group"] == "cancel":
            if t1["commits"] or t0["after"] != t1["after"]:
                issues.append("cancel_changed_scene")
            if not (
                outcome and "cancel" in outcome or t1["result"].get("outcome") in ("cancelled", "canceled")
            ):
                issues.append("cancel_not_confirmed")
        elif t1["commits"] != 1:
            issues.append("last_commit")
        if case["group"] in ("clarify", "fresh", "cancel") and not (
            t0["result"].get("clarification_question")
            or "clarif" in str(t0["result"].get("outcome"))
            or "clarif" in str(t0["result"].get("run_status"))
            or (t0["result"].get("error") or {}).get("clarification_question")
            or "ambiguous" in str(issue(t0))
        ):
            issues.append("not_awaiting_clarification")
        if want["right_of"] and actual == expected:
            a = objmap(t1["after"])
            if value(a[8], "Transform")["position"][0] >= value(a[9], "Transform")["position"][0]:
                issues.append("relative_placement")
        if any(t["result"].get("executed") or t["commits"] > 1 for t in (t0, t1)):
            issues.append("repeat_or_motion")
        out.append(
            dict(
                **case,
                correct=not issues,
                errors=issues,
                observed=actual,
                proof=path,
                intent=outcome,
                statuses=[issue(t) for t in (t0, t1)],
                lanes=[t["route"]["lane"] for t in (t0, t1)],
                why=[t["route"].get("reason") for t in (t0, t1)],
                commits=[t["commits"] for t in (t0, t1)],
                models=[reads(t) for t in (t0, t1)],
                times=[t["ms"] for t in (t0, t1)],
            )
        )
    return out


if __name__ == "__main__":
    for folder in ["primary", "later-v45"]:
        pairs = robot(folder)
        for k in ["v45", "v46"]:
            print(
                folder, k, Counter((x["bucket"], x[k]["ok"]) for x in pairs if x["policy"] == "robot_task")
            )
        save(AUDIT / (folder + "-robot.json"), pairs)
    rows = history()
    print(Counter(r["alignment"] for r in rows))
    save(AUDIT / "history.json", rows)
    r = memory(partial=True)
    print("memory", len(r), Counter(k for x in r for k in x["errors"]))
