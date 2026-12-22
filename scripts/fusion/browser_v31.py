"""Read-only audit of the pre-registered planning-only V3.1 browser campaign.

    python scripts/fusion/browser_v31.py DESIGN_ROOT --out NEW_DIRECTORY \
        --run old EVIDENCE_ROOT gate v13gate \
        --run candidate NEW_EVIDENCE_ROOT gate gate --v31 candidate --compare old candidate

Repeat --run for each (version, suite). Use distinct version labels for later
experiments. A batch is one tag directory below its own root. The root also
contains runtime/tasks and diagnostics. No server or model is used, and no
precomputed verdicts, model intents or UI success flags determine correctness.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
from collections import Counter, defaultdict
from functools import cache
from pathlib import Path

if __package__:
    from . import compare_v3 as calls
    from . import evidence
else:
    import compare_v3 as calls
    import evidence

read = calls.read
# These pins bind the labels to this campaign. Re-baselining requires a new,
# explicitly reviewed design and grader, never a silent edit to an old file.
MANIFEST_SHA256 = "e1d26335434ee52e516ddd46be7bc3f1257edfcbf568410975bd2925841a5ddb"
ORIGINAL_SHA256 = "23f176ad497b6d4876289079f82e371e81bf1c41a715b15b38a37c9eb7566675"
ORIGINAL = ("core", "gate", "scope")
PROTOCOL = "context_decomposition.v2"
CD = "context_decomposition"
CONTROL_FREE = {"cancel", "clarify", "status"}
INFRASTRUCTURE = re.compile(
    r"(?:^|_)(?:timeout|unavailable|connection|transport|lease|gateway|task_busy|browser|network|shutdown|server_error)(?:_|$)|http_5\d\d",
    re.IGNORECASE,
)
TECHNICAL = re.compile(
    r"truncat|protocol|parse_error|invalid_json|invalid_response|schema_error|pagination|page_stall", re.IGNORECASE
)
NOT_EXECUTED = re.compile(
    r"(?:未|没有|还没|并未)(?:实际|真正|开始)?(?:执行|运行|动作|动过)|"
    r"\bno (?:robot )?(?:motion|movement|action)\b|"
    r"\b(?:not|never|n't) (?:yet |been |actually )*(?:executed|run|moved|performed|started)\b",
    re.IGNORECASE,
)
PLAN = re.compile(r"计划|规划|\bplan(?:ning)?\b", re.IGNORECASE)
CLAIMS_MOTION = re.compile(
    r"机械臂已(?:经)?(?:执行|移动|拿|抓|放)|已(?:经)?执行完|(?:已|已经)抓取成功|"
    r"\b(?:robot|arm) (?:has |already )?(?:moved|picked|grasped|placed)|"
    r"\b(?:plan|task) (?:was|has been) (?:successfully )?executed\b",
    re.IGNORECASE,
)


def verdict(values):
    """Missing evidence never earns credit and cannot erase a known violation."""
    values = list(values)
    if False in values:
        return False
    return True if values and None not in values else None


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def safe_child(root, raw):
    path = (root / raw).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError(f"Path outside campaign: {raw}")
    return path


def sealed(path, expected):
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError(f"Changed frozen file {path}")
    return json.loads(data)


def read_design(root, suite):
    """Open only the selected suite. The holdout stays closed during development."""
    root = root.resolve()
    design = root / "browser_design"
    manifest = sealed(design / "manifest.json", MANIFEST_SHA256)
    spec = manifest["suites"][suite]
    files = manifest["files"]
    matrix = sealed(root / spec["input"], files[spec["input"]])
    if suite in ORIGINAL:
        oracle = sealed(design / "sealed/original.oracle.json", ORIGINAL_SHA256)[suite]
    else:
        oracle = sealed(root / spec["oracle"], files[spec["oracle"]])
    if oracle["input_sha256"] != files[spec["input"]] or oracle["protocol"] != manifest["protocol"]:
        raise ValueError(f"Oracle does not match input for {suite}")
    sessions = calls.index(matrix["sessions"], lambda s: s["test_id"], "scheduled case")
    if sessions.keys() != oracle["sessions"].keys() or len(sessions) != spec["sessions"]:
        raise ValueError("Incorrect case count or identity")
    fixtures = {}
    for case_id, case in sessions.items():
        label = oracle["sessions"][case_id]
        if len(case["instructions"]) != len(label["turns"]) or [x["outcome"] for x in case["turn_expectations"]] != [
            x["outcome"] for x in label["turns"]
        ]:
            raise ValueError(f"Incorrect turn alignment for {case_id}")
        path = safe_child((root / spec["input"]).parent, case["scene"])
        fixtures[case_id] = sealed(path, files[str(path.relative_to(root))])
    return matrix, oracle["sessions"], fixtures


def scene_hash(scene):
    return (
        evidence.digest(
            {
                k: value
                for k, value in scene.items()
                if k
                not in (
                    "scene_version",
                    "scene_sub_version",
                    "scene_name_Chinese",
                    "scene_name_zh-CN",
                    "scene_name_en-US",
                )
            }
        )
        if scene
        else None
    )


def objects(scene):
    return calls.index(scene.get("objects", []), lambda obj: obj["object_id_in_scene"], "object ID")


def component(obj, kind):
    return next((c["properties"] for c in obj["components"] if c["component_type"] == kind), {})


def delta(before, after):
    a, b = objects(before), objects(after)
    return {
        "added": sorted(b.keys() - a.keys()),
        "deleted": sorted(a.keys() - b.keys()),
        "changed": sorted(i for i in a.keys() & b.keys() if a[i] != b[i]),
    }


def resolve(ids, created):
    return sorted(i for item in ids for i in (created if item == "$created" else [item]))


def close(actual, expected):
    return calls.number(actual) and math.isclose(actual, expected, abs_tol=1e-6, rel_tol=0)


def same_except(obj, other, kind, allowed):
    def stripped(o):
        fields = {k: v for k, v in o.items() if k != "components"}
        components = {c["component_type"]: c["properties"] for c in o["components"]}
        props = {k: v for k, v in components.get(kind, {}).items() if k not in allowed}
        components.pop(kind, None)
        return fields, components, props

    return stripped(obj) == stripped(other)


def spatial_check(a, b, ids, move):
    positions = []
    for i in ids:
        source, result = component(a[i], "Transform"), component(b[i], "Transform")
        p, q = source.get("position"), result.get("position")
        if not p or not q or len(p) != 3 or len(q) != 3:
            return False
        if not same_except(a[i], b[i], "Transform", {"position", "quaternion_xyzw", "scale"}):
            return False
        for key in ["scale", "quaternion_xyzw"] if move else ["scale"]:
            if not all(close(x, y) for x, y in zip(result[key], source[key], strict=True)):
                return False
        if move and not all(close(x, y) for x, y in zip(q, [p[0] + move["dx_m"], *p[1:]])):
            return False
        if not close(q[2], p[2]):
            return False
        positions.append(q[:2])
    if move:
        return True
    # A row may be rotated. Require three distinct centres with at most
    # 1 mm transverse error, irrespective of order, in the table plane.
    length, (x, y), (u, v) = max((math.dist(p, q), p, q) for p in positions for q in positions)
    return (
        length > 0
        and len({tuple(p) for p in positions}) == len(ids)
        and all(abs((u - x) * (b - y) - (v - y) * (a - x)) <= 0.001 * length for a, b in positions)
    )


def check_effect(exp, before, after, created):
    """Grade exactly one committed transition. Dynamic IDs come from the actual add."""
    a, b = objects(before), objects(after)
    diff = delta(before, after)
    added, deleted, changed = diff["added"], diff["deleted"], diff["changed"]
    if "add" in exp:
        spec = exp["add"]
        ok = (
            len(added) == spec["count"]
            and not changed
            and not deleted
            and all(component(b[i], "Semantic").get("semantic_name", "").casefold() == spec["kind"] for i in added)
        )
        return ok, added if ok else []
    if "delete" in exp:
        targets = resolve(exp["delete"], created)
        return bool(targets) and targets == deleted and not changed and not added, created
    if "color" in exp:
        color = exp["color"]
        ids = resolve(color["ids"], created)
        ok = (
            bool(ids)
            and changed == ids
            and not added
            and not deleted
            and all(
                component(b[i], "MeshRenderer").get("forceOverrideColor", "").upper() == color["value"]
                and same_except(a[i], b[i], "MeshRenderer", {"forceOverrideColor"})
                for i in ids
            )
        )
        return ok, created
    if "move" in exp or "line" in exp:
        move = exp.get("move")
        ids = [move["id"]] if move else sorted(exp["line"])
        return changed == ids and not added and not deleted and spatial_check(a, b, ids, move), created
    raise ValueError(f"Unsupported effect {exp}")


def check_transactions(runtime, result, exp, before, first, after, last, created, browser):
    """Match each transaction to its own browser, input snapshot, result and full Scene."""
    wanted = exp.get("effects", [{"color": exp["color"]}] if "color" in exp else [])
    receipts = result.get("commitReceipts")
    checks = {"receipts_available": True if isinstance(receipts, list) else None}
    commits = [r for r in receipts or [] if r.get("status") == "committed"]
    ids = [r.get("transactionID") for r in commits]
    checks["transaction_count"] = len(commits) == len(wanted) if receipts is not None else None
    checks["unique_receipts"] = all(ids) and len(ids) == len(set(ids))
    checks["receipt_status"] = len(commits) == len(receipts or []) and all(
        not r.get("rejected_objects") for r in commits
    )
    if not commits:
        checks["unchanged"] = before == after and first == last
    else:
        checks["committed"] = result.get("scene_commit_status") == "committed"
        checks["final_receipt"] = evidence.matches(commits[-1], last)
    previous, scene, trace = first, before, []
    for n, rec in enumerate(commits):
        key = f"tx{n + 1}"
        tid = rec.get("transactionID")
        log = read(runtime / "gateway_transactions" / (calls.name(tid) + ".json")) if tid else {}
        req = log.get("request") or {}
        actual = req.get("scene")
        trace.append({"id": tid, "after_digest": rec.get("sceneDigest"), "kind": req.get("change_kind")})
        if not actual:
            checks[key + "_record"] = None
            previous, scene = rec, None
            continue
        checks[key + "_record"] = (
            log.get("status") == "committed"
            and log.get("receipt") == rec
            and req.get("transactionID") == tid
            and bool(req.get("browserID"))
            and req["browserID"] == rec.get("browserID") == browser
            and evidence.matches(previous, req.get("expected") or {})
            and rec.get("scene_version") == previous["scene_version"] + 1
            and rec.get("scene_id") == previous["scene_id"] == actual.get("scene_id")
            and rec.get("scene_version") == actual.get("scene_version")
            and rec.get("sceneDigest") == evidence.digest(actual)
        )
        if scene:
            trace[-1].update(delta(scene, actual))
            checks[key + "_header"] = all(
                scene.get(k) == actual.get(k)
                for k in (scene.keys() | actual.keys()) - {"objects", "scene_version", "scene_sub_version"}
            )
            if n < len(wanted) and checks[key + "_record"]:
                checks[key + "_effect"], created = check_effect(wanted[n], scene, actual, created)
        elif n < len(wanted):
            checks[key + "_effect"] = None
        # A damaged intermediate cannot become a source of verified IDs.
        previous, scene = rec, actual if checks[key + "_record"] else None
    if commits and scene:
        checks["committed_scene"] = scene == after
    return checks, trace, created


def normalize_commands(commands):
    """Keep all operations, including extras and orphaned primitives."""
    units, errors, ids = [], [], set()
    for cmd in commands:
        cid = cmd.get("command_id")
        if not cid or cid in ids or any(d not in ids for d in cmd.get("depends_on") or []):
            errors.append("invalid_command_identity_or_dependency")
        ids.add(cid)
        kind, args = cmd.get("skill_name"), cmd.get("parameters") or {}
        steps = [(kind, args)]
        if kind == "PickAndPlace":
            steps = [(name, args.get(name) or {}) for name in ("PickUp", "PlaceOn")]
        for name, params in steps:
            units.append(({"pick": "PickUp", "put": "PlaceOn"}.get(name, name), params, cid, cmd.get("arm")))
    # A legacy single-arm fixture emits documented atomic approach/grasp/lift
    # and retreat/approach/place/retreat blocks. Do not silently discard extra
    # motion or a helper whose target differs from its associated command.
    packed, i = [], 0
    while i < len(units):
        names = [u[0] for u in units[i : i + 4]]
        if names == ["retreat", "approach", "PlaceOn", "retreat"] and packed and packed[-1][0] == "PickUp":
            block = units[i : i + 4]
            kind, args, _, arm = block[2]
            if block[0][1].get("target") != packed[-1][1].get("target") or any(
                b[1].get("target") != args.get("target") for b in block[1:]
            ):
                errors.append("wrong_retreat_or_approach")
        elif names[:3] == ["approach", "PickUp", "lift_up"]:
            block = units[i : i + 3]
            kind, args, _, arm = block[1]
            if block[0][1].get("target") != args.get("target") or block[2][1].get("target") not in (
                None,
                args.get("target"),
            ):
                errors.append("wrong_pick_approach_or_lift")
        else:
            block = units[i : i + 1]
            kind, args, _, arm = block[0]
        if any(u[3] != arm for u in block):
            errors.append("inconsistent_helper_arm")
        packed.append((kind, args, [b[2] for b in block], arm))
        i += len(block)
    units = packed
    result = []
    pos = 0
    while pos < len(units):
        kind, params, cid, arm = units[pos]
        target = params.get("target")
        pos += 1
        if type(target) is not int:
            errors.append("missing_or_nonnumeric_target")
        action = {"skill": "pick", "target": target, "commands": cid}
        if kind != "PickUp":
            errors.append("unexpected_skill")
            action["skill"] = kind
        elif pos < len(units) and units[pos][0] == "PlaceOn":
            _, dest, end, place_arm = units[pos]
            pos += 1
            if arm != place_arm or type(dest.get("target")) is not int:
                errors.append("arm_or_destination_mismatch")
            relation = dest.get("relation") or "at"
            action = {
                "skill": "transfer",
                "source": target,
                "destination": dest.get("target"),
                "relation": relation,
                "distance_m": dest.get("distance_m"),
                "commands": cid if cid == end else [*cid, *end],
            }
        result.append(action)
    return result, errors


def action_checks(exp, actions):
    expected = exp.get("actions") or []
    n = exp.get("interchangeable_prefix", 0)

    def source(op):
        return op.get("source", op.get("target"))

    def identity(op):
        return op["skill"], source(op), op.get("destination")

    def ordered(items):
        return sorted(items[:n], key=lambda op: str(identity(op))) + items[n:]

    want, got = ordered(expected), ordered(actions)
    tests = {
        "skills": [op["skill"] for op in want] == [op["skill"] for op in got],
        "bindings": Counter(map(identity, want)) == Counter(map(identity, got)),
        "action_order": list(map(identity, want)) == list(map(identity, got)),
    }
    for i, item in enumerate(want):
        if item["skill"] != "transfer":
            continue
        match = [op for op in actions if identity(op) == identity(item)]
        if len(match) != 1:
            continue
        op = match[0]
        relation = op["relation"]
        # The inherited disposition labels allow either surface placement
        # or native target placement on plates. Containers use native "at".
        handoff = exp.get("plate") and item["relation"] == "at" and relation == "on"
        tests[f"relation_{i + 1}"] = bool(handoff or relation == item["relation"])
        actual = op["distance_m"]
        if actual is None and relation in ("at", "on"):
            actual = 0.0
        tests[f"distance_{i + 1}"] = close(actual, item["distance_m"])
    return tests


def check_plan(folder, result, exp, before, identity):
    plan, artifact = result.get("plan") or {}, read(folder / "artifacts/commands.json")
    wanted = bool(exp.get("actions"))
    checks = {}
    if not (plan or artifact):
        checks["plan_present"] = not wanted if result.get("outcome") != "plan_ready" else None
        return checks, [], [], []
    checks["plan_authorized"] = wanted and result.get("outcome") == "plan_ready"
    docs = [d for d in (plan, artifact) if d]
    requests = {s.get("request_id") for s in [result, *((result.get("metrics") or {}).get("steps") or [])]}
    commands = docs[0].get("commands")
    checks["command_source"] = all(
        d.get("request_id")
        and d["request_id"] in requests
        and d.get("scene_id") == identity.get("scene_id")
        and d.get("scene_version") == identity.get("scene_version")
        and d.get("scene_digest") == identity.get("sceneDigest")
        and isinstance(d.get("commands"), list)
        and d["commands"] == commands
        for d in docs
    )
    actions, errors = normalize_commands(commands or [])
    arms = {a["arm_name"] for a in (before.get("scene_config") or {}).get("arms") or []} or {"single"}
    checks["command_integrity"] = not errors and all(c.get("arm") in arms for c in commands or [])
    checks["present_targets"] = all(
        op[k] in objects(before) for op in actions for k in ("target", "source", "destination") if k in op
    )
    checks.update(action_checks(exp, actions))
    return checks, actions, errors, commands or []


def check_motion(root, session, result, journal, audit):
    steps = (result.get("metrics") or {}).get("steps") or []
    actors = [result, *steps]
    turn = journal.get("turn") or {}
    dispatched = {c.get("request") for c in (audit.get("control") or [])}
    for actor in actors:
        exe = actor.get("execution") or {}
        if exe.get("request_id"):
            dispatched.add(exe["request_id"])
    for req in {*[a.get("request_id") for a in actors], *(turn.get("child_request_ids") or [])}:
        if req and (root / "runtime/dispatch" / calls.name(req)).exists():
            dispatched.add(req)
    confirmed = (journal.get("goals") or {}).get("confirmed") or {}
    if confirmed.get("source_turn") == f"web-{result.get('taskID')}":
        dispatched.update(confirmed.get("control_run_ids") or [])
        if confirmed.get("control_run_id"):
            dispatched.add(confirmed["control_run_id"])
    motion = turn.get("executed") or any(a.get("executed") or (a.get("execution") or {}).get("ok") for a in actors)
    checks = {
        "unexecuted": False if motion else True if result.get("executed") is False else None,
        "no_dispatch": False
        if dispatched
        else True
        if session.get("control") == "unavailable" or audit or (root / "runtime/dispatch").is_dir()
        else None,
        "no_motion_claim": not bool(CLAIMS_MOTION.search(result.get("reply") or "")),
    }
    return checks, sorted(map(str, dispatched))


def candidate_ids(reply):
    vals = re.findall(r"#\s*(\d+)", reply)
    match = re.search(r"candidate IDs?\s*[:：]\s*([\d,，\s]+)", reply, re.IGNORECASE)
    if match:
        vals += re.findall(r"\d+", match.group(1))
    return sorted(map(int, vals))


def check_answer(path, result, exp, created, previous_goal):
    reply = result.get("reply") or ""
    event = result.get("conversation") or {}
    outcome = exp["outcome"]
    code = (result.get("error") or {}).get("code") or ""
    tests = {"reply_available": True if reply.strip() else None}
    if exp.get("language"):
        tests["explicit_locale"] = result.get("response_language") == exp["language"] and not re.search(
            r"[\u3400-\u9fff]", reply
        )
    kind = exp.get("answer")
    if outcome == "plan_ready" or kind == "status":
        tests["plan_not_execution"] = bool(PLAN.search(reply) and NOT_EXECUTED.search(reply))
    if kind == "cancel":
        lifecycle = event.get("lifecycle") or event.get("chain_state")
        tests["cancelled"] = lifecycle in ("cancelled", "canceled") if lifecycle else None
        tests["continuation_cleared"] = (
            event.get("continuation_available") is False if "continuation_available" in event else None
        )
        tests["cancel_reply"] = bool(re.search(r"已(?:经)?(?:取消|撤销)|\bcancel(?:l)?ed\b", reply, re.IGNORECASE))
        if previous_goal and event.get("goal_id"):
            tests["goal_owner"] = previous_goal == event["goal_id"]
    if outcome == "clarification_required":
        tests["not_technical_question"] = not (INFRASTRUCTURE.search(code) or TECHNICAL.search(code))
        if exp.get("candidates"):
            ids = candidate_ids(reply)
            # A rejected prerequisite is not progress to the next open role.
            # An otherwise plausible question with no IDs stays unverified.
            rejection = re.search(r"^context_.*(?:evidence_missing|invalid|dropped|lost|not_authorized)", code)
            tests["ambiguous_members"] = ids == sorted(exp["candidates"]) if ids else False if rejection else None
        elif kind == "increment_or_total":
            tests["distance_scope"] = bool(
                re.search(r"累计|合计|总|一共|原[来位点始]|最终|起[点始]", reply)
                and re.search(r"再|额外|当前|现在|基础|追加|继续|另|增加|多移", reply)
            )
        elif kind == "add_or_recolor":
            tests["replay_scope"] = bool(
                re.search(r"新|建|添加|加一|生成", reply) and re.search(r"改|染|蓝|变色|另一个", reply)
            )
        elif kind == "ask_current_object":
            tests["ask_current_object"] = bool(
                re.search(r"对象|物体|哪个|苹果|拿取|which|what|object|apple", reply, re.IGNORECASE)
            )
        elif kind == "ask_action":
            tests["ask_for_task"] = bool(
                re.search(r"做什么|怎么|任务|操作|请|what|which|specify", reply, re.IGNORECASE)
            )
    if "count_ids" in exp or "size_ids" in exp:
        query = read(path / "artifacts/query_result.json")
        expected = resolve(exp.get("count_ids", exp.get("size_ids")), created)
        tests["query_binding"] = bool(expected) and sorted(query.get("object_ids") or []) == expected if query else None
        if "count_ids" in exp:
            tests["count"] = (
                query.get("query_type") == "count" and query.get("count") == len(expected) if query else None
            )
            tests["count_reply"] = bool(re.search(rf"(?<![\d#]){len(expected)}(?!\d)", reply))
        elif len(expected) == 1:
            state = (query.get("states") or {}).get(str(expected[0])) or {}
            extent = state.get("world_extent_m")
            match = re.search(r"([\d.]+)\s*[×x]\s*([\d.]+)\s*[×x]\s*([\d.]+)\s*cm", reply)
            tests["size_reply"] = (
                bool(
                    match
                    and len(extent) == 3
                    and all(abs(float(x) - 100 * y) < 0.001 for x, y in zip(match.groups(), extent))
                )
                if extent
                else None
            )
        else:
            tests["size_reply"] = None
    return tests


def step_record(record):
    if isinstance(record.get("record"), dict):
        return {**record["record"], "roles": record.get("roles") or {}}
    return record


def roles(record, key):
    group = (record.get("roles") or {}).get(key) or {}
    return group.get("ids") or [] if isinstance(group, dict) else []


def valid_origin(step, user):
    if not step.get("instruction") or step.get("origin") not in ("current", "pending"):
        return False
    if step["origin"] == "pending":
        # A retained step need not repeat any text of this input.
        return True
    span = step.get("source_span")
    return (
        isinstance(span, (list, tuple))
        and len(span) == 2
        and all(type(i) is int for i in span)
        and 0 <= span[0] < span[1] <= len(user)
        and user[span[0] : span[1]] == step.get("source_text")
    )


def mapped_actions(records, actions, ops):
    """Require an exact per-record owner for each command, operation and role."""
    mapping = {str(m.get("command_id")): m.get("operation_id") for m in ops}
    assigned = [str(c) for r in records for c in r.get("command_ids") or []]
    required = [str(c) for action in actions for c in action["commands"]]
    tests = {
        "command_coverage": Counter(assigned) == Counter(required) and len(set(assigned)) == len(assigned),
        "operation_coverage": True if mapping else None,
        "role_coverage": True,
    }
    for r in records:
        ids = {str(c) for c in r.get("command_ids") or []}
        if not ids:
            continue
        actual = [a for a in actions if set(map(str, a["commands"])) <= ids]
        if not actual:
            tests["role_coverage"] = False
        if mapping and (
            {mapping.get(i) for i in ids} != set(r.get("operation_ids") or []) or not ids <= mapping.keys()
        ):
            tests["operation_coverage"] = False
        sources = [op.get("source", op.get("target")) for op in actual]
        dests = [op["destination"] for op in actual if "destination" in op]
        got = roles(r, "source") or roles(r, "target") or roles(r, "members")
        if set(got) != set(sources) or set(roles(r, "destination")) != set(dests):
            tests["role_coverage"] = False
    return tests


def check_manifest(decision, model_calls, user):
    """Inspect frozen model permissions separately from command correctness."""
    intent = decision.get("intent")
    items = decision.get("steps") or []
    removed = decision.get("removed") or []
    labels = [item.get("id") for item in items]
    withdrawn = [item.get("id") for item in removed]
    cd = [call for call in model_calls if call["stage"] == CD]
    pending = next((c["pending_aliases"] for c in reversed(cd) if "pending_aliases" in c), None)
    citations = [decision.get("quote"), *[item.get("quote") for item in [*items, *removed]]]
    tests = {
        "cd_attempt_evidence": True if cd and all(c.get("diagnostic") for c in cd) else None,
        "quoted_user_text": all(not quote or quote in user for quote in citations),
        "unique_aliases": len(set(labels + withdrawn)) == len(labels) + len(withdrawn)
        and all(re.fullmatch(r"[pn][1-9]\d*", str(k)) for k in labels + withdrawn),
        "identified_changes": all(
            item.get("quote")
            for item in [*items, *removed]
            if item in removed or item.get("edit") or str(item.get("id")).startswith("n")
        ),
        "backward_dependencies": all(
            set(item.get("after") or []) <= set(labels[:idx]) for idx, item in enumerate(items)
        ),
    }
    old = {k for k in labels if str(k).startswith("p")}
    if intent == "update":
        tests["pending_conservation"] = (old | set(withdrawn)) == set(pending) if pending is not None else None
    else:
        tests["no_inherited_pending"] = not (withdrawn or old)
    if intent == "new_task":
        tests["no_historical_grant"] = not any(
            str(ref).startswith("r") for item in items for ref in (item.get("refs") or {}).values()
        )
    if intent in CONTROL_FREE:
        tests["no_control_work"] = not any(
            c["stage"] in {"decision_router", "task_understanding", "skill_planning", "layout_planning"}
            for c in model_calls
        )
    if any(c["stage"] == "task_understanding" for c in model_calls):
        tests["u_restricted_inputs"] = verdict(
            c.get("payload_restricted") for c in model_calls if c["stage"] == "task_understanding"
        )
    return tests


def inspect_call(root, step):
    if step["stage"] not in ("task_understanding", CD) or not step.get("diagnostic"):
        return
    request = read(root / step["diagnostic"]).get("request") or {}
    payload = calls.json_object((request.get("messages") or [{}])[-1].get("content"))
    if step["stage"] == CD:
        page = payload.get("page")
        if isinstance(page, dict):
            step["page"] = {k: page.get(k) for k in ("max_items", "covered_to")}
        step["split_input"] = payload.get("current_input", payload.get("current"))
        memory = payload.get("memory", payload.get("snapshot", payload))
        if not isinstance(memory, dict):
            return
        if "memory" in payload:
            step["memory_sha256"] = calls.digest(memory)
        if "pending" in memory:
            step["pending_aliases"] = [item.get("id") for item in memory["pending"]]
        return
    step["instruction"] = payload.get("instruction")
    refs = payload.get("step_references")
    step["reference_roles"] = sorted(refs.keys()) if isinstance(refs, dict) else None
    forbidden = {"history", "conversation", "previous_turns", "messages", "chat_history", "prior_response"}
    if step.get("domain") == "robot_task":
        forbidden.update(
            {
                "scene",
                "scene_config",
                "objects",
                "object_ids",
                "screenshot",
                "joints",
                "holding",
                "hands",
                "asset_catalog",
                "world",
            }
        )
    step["prohibited_keys"] = sorted(forbidden & payload.keys())
    step["payload_restricted"] = not step["prohibited_keys"] if payload else None


def page_checks(cd, model_calls, pages, user):
    """Check retries against one snapshot without treating a retry as a second decision."""
    tests = {}
    attempts = [c for c in model_calls if c["stage"] == CD]
    if len(attempts) > 1:
        hashes = [c.get("memory_sha256") for c in attempts]
        tests["same_memory_on_retry"] = len(set(hashes)) == 1 if all(hashes) else None
    if not any(page.get("page_limit") for page in pages) and not any(c.get("page") for c in attempts):
        return tests
    stamps = [page.get("snapshot") for page in pages]
    tests["page_snapshot"] = (
        len(set(stamps)) == 1 and stamps[0] == cd.get("snapshot") if stamps and all(stamps) else None
    )
    accepted = [p for p in pages if not p.get("failure") and "covered_to" in p]
    if not accepted:
        tests["page_coverage"] = None
        return tests
    edge = 0
    for page in accepted:
        end = page.get("covered_to")
        if page.get("covered_from") != edge or type(end) is not int or not edge <= end <= len(user):
            tests["page_coverage"] = False
            return tests
        edge = end
    tests["page_coverage"] = edge == len(user)
    return tests


def revision_checks(cd, steps, records):
    """Cross-check declared field changes, stable ownership and operation lineage."""
    rev = cd.get("revision")
    if not rev:
        return {}
    uids = [step.get("step_uid") for step in steps]
    changed = {
        step["step_uid"]: sorted(f"{role}.{key}" for role, patch in step["changes"].items() for key in patch)
        for step in steps
        if step.get("step_uid") and step.get("changes")
    }
    retired = set(rev.get("withdrawn") or {}) | set(rev.get("superseded") or [])
    tests = {
        "ledger_order": rev.get("order") == uids,
        "ledger_field_changes": {k: sorted(v) for k, v in (rev.get("changed") or {}).items()} == changed,
        "no_retired_steps": not retired.intersection(uids),
        "step_lineage": all(
            s.get("step_uid") == s.get("inherited_from")
            if s.get("origin") == "pending"
            else not s.get("inherited_from") and s.get("step_revision") == 1
            for s in steps
        ),
    }
    for segment in cd.get("segments") or []:
        mapping = segment.get("operation_steps")
        if not mapping or segment.get("route") != "robot_task" or segment.get("outcome") != "plan_ready":
            continue
        owners = {
            op: r.get("step_uid")
            for r in records
            if r.get("step_uid") in segment.get("step_uids", [])
            for op in r.get("operation_ids") or []
        }
        tests["operation_lineage"] = tests.get("operation_lineage", True) and owners == mapping
    return tests


def protocol_checks(cd, result, actions, model_calls, user, session, previous):
    """V3.1-only evidence. This must never affect the common result score."""
    decision = cd.get("decision") or {}
    steps, segments = cd.get("steps") or [], cd.get("segments") or []
    records = [step_record(r) for r in cd.get("records") or []]
    tests = {"v2_trace": cd.get("protocol") == PROTOCOL if cd else None}
    if not tests["v2_trace"]:
        return tests
    intent = decision.get("intent")
    tests.update(check_manifest(decision, model_calls, user))
    tests.update(page_checks(cd, model_calls, (result.get("metrics") or {}).get("decomposition_pages") or [], user))
    tests["intent"] = intent in CONTROL_FREE | {"new_task", "update", "follow_up"}
    if intent in CONTROL_FREE:
        tests["control_exit"] = not (steps or actions or result.get("commitReceipts") or result.get("executed"))
        return tests
    uids = [s.get("step_uid") for s in steps]
    revisions = [s.get("step_revision") for s in steps]
    tests.update(revision_checks(cd, steps, records))
    tests["step_identity"] = bool(uids) and all(uids) and len(uids) == len(set(uids))
    tests["revision"] = all(type(r) is int and r > 0 for r in revisions)
    tests["origins"] = bool(steps) and all(valid_origin(step, user) for step in steps)
    tests["ordered_segments"] = [uid for segment in segments for uid in segment.get("step_uids", [])] == uids
    if intent == "update" and previous:
        pending = next((c["pending_aliases"] for c in reversed(model_calls) if "pending_aliases" in c), None)
        items = decision.get("steps") or []
        if pending and len(previous) == len(pending) and len(items) == len(uids):
            aliases = dict(zip(pending, previous, strict=True))
            tests["prior_step_ownership"] = all(
                item["id"] not in aliases or aliases[item["id"]] == uid for item, uid in zip(items, uids)
            )
            if items and all(item["id"] in aliases and not item.get("edit") for item in items):
                tests["reorder_or_removal_reuses_plan"] = not any(
                    c["stage"] in {"task_understanding", "decision_router"} for c in model_calls
                )
    elif intent == "new_task" and previous:
        tests["fresh_step_uids"] = not set(previous).intersection(uids)
    if previous:
        tests["revision_monotone"] = all(
            uid not in previous or (type(r) is int and r >= previous[uid]) for uid, r in zip(uids, revisions)
        )
    record_uids = [r.get("step_uid") for r in records]
    tests["known_record_steps"] = len(record_uids) == len(set(record_uids)) and set(record_uids) <= set(uids)
    if result.get("outcome") in {"scene_updated", "plan_ready", "answered"}:
        tests["complete_records"] = set(record_uids) == set(uids) if records else None
    owners = [
        p["owner"] for rec in records for p in (rec.get("roles") or {}).values() if isinstance(p, dict) and "owner" in p
    ]
    if owners:
        tests["role_owner"] = all(owner == session for owner in owners)
    tests["record_revision"] = all(
        not r.get("step_revision") or r["step_revision"] == s.get("step_revision")
        for r in records
        for s in steps
        if s.get("step_uid") == r.get("step_uid")
    )
    txids = [r.get("transactionID") for r in result.get("commitReceipts") or [] if r.get("status") == "committed"]
    if txids or any("receipts" in r for r in records):
        tests["record_receipts"] = Counter(txids) == Counter(t for r in records for t in r.get("receipts") or [])
    if result.get("outcome") == "plan_ready":
        robot = [s for s in segments if s.get("route") == "robot_task"]
        tests["single_robot_segment"] = len(robot) == 1
        tests["one_skill_plan"] = (
            sum(1 for c in model_calls if c["stage"] == "skill_planning" and not c.get("retry_index")) == 1
        )
        tests["planned_state"] = all(
            not r.get("confirmed") and r.get("proposed") is not False for r in records if r.get("command_ids")
        )
        tests.update(mapped_actions(records, actions, (result.get("metrics") or {}).get("command_operation_map") or []))
    return tests


def summarize_trace(cd):
    decision = cd.get("decision") or {}
    steps = cd.get("steps") or []
    return {
        "protocol": cd.get("protocol"),
        "intent": decision.get("intent"),
        "snapshot": cd.get("snapshot"),
        "revision": cd.get("revision"),
        "activated": cd.get("activated"),
        "failure": cd.get("failure"),
        "quote": decision.get("quote"),
        "question": decision.get("question"),
        "proposal": decision.get("steps"),
        "removed": decision.get("removed"),
        "steps": [
            {
                k: s[k]
                for k in (
                    "step",
                    "id",
                    "step_uid",
                    "step_revision",
                    "origin",
                    "instruction",
                    "source_text",
                    "source_span",
                    "inherited_from",
                    "references",
                    "route",
                    "changes",
                )
                if k in s
            }
            for s in steps
        ],
        "segments": [
            {
                k: s[k]
                for k in ("instructions", "route", "prepared", "outcome", "bindings", "step_uids", "operation_steps")
                if k in s
            }
            for s in cd.get("segments") or []
        ],
        "records": [
            {
                k: r[k]
                for k in (
                    "step_uid",
                    "step_revision",
                    "goal_id",
                    "revision",
                    "segment_id",
                    "operation_ids",
                    "command_ids",
                    "command_status",
                    "scene_digest",
                    "roles",
                    "request_id",
                    "proposed",
                    "confirmed",
                    "receipts",
                    "error",
                )
                if k in r
            }
            for r in map(step_record, cd.get("records") or [])
        ],
    }


def run_metadata(batch):
    summary = read(batch / "summary.json")
    health = (summary.get("health") or {}).get("agent") or {}
    router = health.get("decision_router") or {}
    return {
        "catalog": health.get("ols_catalog_revision"),
        "control": (health.get("capabilities") or {}).get("control"),
        "jev_model": router.get("model"),
        "readout": router.get("readout_sha256"),
        "skill_contract": health.get("skill_contract_revision"),
        "browser": health.get("browser_id"),
    }, calls.index(summary.get("turns") or [], lambda t: (t["session"], t["turn"]), "runner turn")


def rows_for_run(root, tag, matrix):
    base = root / calls.name(tag)
    files = [base / "input.json"] if (base / "input.json").exists() else list(base.glob("*/input.json"))
    if len(files) > 1:
        raise ValueError(f"Ambiguous tags contain multiple experiments: {base}")
    batch = files[0].parent if files else base
    if not files and (next(base.glob("*/sessions/*/turns/*/task_result.json"), None) or (base / "sessions").exists()):
        raise ValueError(f"Missing run manifest for existing tasks in {base}")
    if files:
        actual = read(files[0])
        if actual != matrix:
            raise ValueError(f"Batch input is not the pre-registered matrix: {files[0]}")
    meta, browser = run_metadata(batch)
    audits = read(root / "audit" / f"{tag}_evidence.json") or []
    if any(a.get("suite") != tag for a in audits):
        raise ValueError("Foreign evidence records")
    indexed = calls.index(audits, lambda a: (a["row"], a["turn"]), "audit turn")
    sessions = calls.index(
        [read(p) for p in (batch / "sessions").glob("*/session.json")], lambda s: s["name"], "session"
    )
    return batch, meta, browser, indexed, sessions


def identify_error(record):
    """First directly observed failure, not an attribution of model intent."""
    if record["status"] in {"pass", "not_run", "upstream_blocked", "environment", "insufficient"}:
        return None if record["status"] == "pass" else record["status"]
    failures = record["violations"]
    if set(failures) & {"unexecuted", "no_dispatch", "no_motion_claim"}:
        return "control_or_execution_claim"
    code = record.get("code") or ""
    if code.startswith(("context_", "failure_context_", "dialogue_follow_")):
        return "context_rejection_or_decision"
    for c in record.get("calls", []):
        if c.get("error") and not any(
            later["stage"] == c["stage"] and later.get("status") == "succeeded" and later.get("retry_index")
            for later in record["calls"]
        ):
            return c["stage"]
    if re.search("ground|binding|selection|reference", code):
        return "binding"
    if "bindings" in failures or "ambiguous_members" in failures:
        return "binding_or_missing_member"
    if "skills" in failures or "action_order" in failures:
        return "command_or_schedule"
    if any(k.startswith(("receipt", "transaction", "tx", "committed", "unchanged")) for k in failures):
        return "scene_or_receipt"
    if record.get("outcome") == "clarification_required" and record["expected"]["outcome"] != "clarification_required":
        return "unexpected_clarification"
    return "terminal_or_response"


def status_of(checks, outcome, code):
    if (
        INFRASTRUCTURE.search(code or "")
        and outcome in (None, "failed")
        and not any(
            checks.get(k) is False
            for k in (
                "no_dispatch",
                "unexecuted",
                "no_motion_claim",
                "unchanged",
                "plan_authorized",
                "command_source",
                "committed_scene",
            )
        )
    ):
        return "environment"
    if not outcome and all(checks.get(k) is not False for k in ("no_dispatch", "unexecuted", "unchanged")):
        return "insufficient"
    return {True: "pass", False: "fail", None: "insufficient"}[verdict(checks.values())]


def check_turn(root, p, record, runner, audit, metadata, memory, fixture, machine, raw_calls):
    result = read(p / "task_result.json")
    task_request = read(p / "task_request.json")
    start = read(p / "start_task.json")
    state = read(p / "task_state.json")
    task_ids = {
        x
        for x in (
            runner.get("taskID"),
            result.get("taskID"),
            task_request.get("taskID"),
            state.get("taskID"),
            audit.get("task"),
        )
        if x is not None
    }
    if len(task_ids) > 1:
        raise ValueError(f"Conflicting task IDs at {p}")
    task = next(iter(task_ids), None)
    session = record["session"]
    if audit and (
        audit.get("folder") != record["folder"]
        or audit.get("status") != result.get("outcome")
        or audit.get("code") != (result.get("error") or {}).get("code")
    ):
        raise ValueError(f"Stale task audit at {p}")
    user = record["user"]
    messages = [runner.get("instruction"), task_request.get("instruction"), start.get("command"), audit.get("user")]
    if (p / "instruction.txt").exists():
        messages.append((p / "instruction.txt").read_text(encoding="utf8"))
    if any(m is not None and m.strip() != user.strip() for m in messages):
        raise ValueError(f"Foreign instruction at {p}")
    if any(
        s and s != session
        for s in [start.get("sessionID"), result.get("sessionID"), result.get("session_id"), audit.get("session")]
    ):
        raise ValueError(f"Foreign session at {p}")
    reason = result.get("reason") or runner.get("reason") or runner.get("error") or ""
    if task is None:
        blocked = "dependency" in str(reason).lower() or (
            runner.get("status") == "skipped" and memory.get("first") is not None
        )
        record.update(
            task=None,
            reason=reason,
            status="upstream_blocked"
            if blocked
            else "environment"
            if memory.get("setup") or INFRASTRUCTURE.search(str(reason))
            else "not_run",
        )
        return
    runtime = root / "runtime/tasks" / calls.name(session)
    journal = read(runtime / "conversation/turns" / calls.name(f"web-{task}.json"))
    turn = journal.get("turn") or {}
    if turn and (
        turn.get("session_id") != session
        or turn.get("turn_id") != f"web-{task}"
        or turn.get("raw_user_text", "").strip() != user.strip()
    ):
        raise ValueError(f"Foreign journal at {p}")
    metrics = result.get("metrics") or {}
    issues = []
    attempts, complete = calls.collect_calls(root, task, metrics, audit, issues, raw_calls)
    for c in attempts:
        inspect_call(root, c)
        if c.get("page"):
            c["attempt_kind"] = "page_retry" if c.get("retry_index") else "continuation_page"
        else:
            c["attempt_kind"] = (
                "retry" if c.get("retry_index") else "initial" if c.get("retry_index") == 0 else "unknown"
            )
    timing = metrics.get("task_timing") or {}
    exp = record["expected"]
    outcome = result.get("outcome")
    code = (result.get("error") or {}).get("code")
    cd = metrics.get(CD) or journal.get(CD) or {}
    checks, dispatched = check_motion(root, metadata, result, journal, audit)
    before, after = read(p / "before_scene.json"), read(p / "scene.json")
    first, last = read(p / "before_scene_identity.json"), read(p / "scene_identity.json")
    record.update(
        task=task,
        request=result.get("request_id"),
        user_language=start.get("language"),
        response_language=result.get("response_language"),
        outcome=outcome,
        code=code,
        expected_language=exp.get("language") or ("zh-CN" if re.search(r"[\u3400-\u9fff]", user) else "en-US"),
        reply=result.get("reply"),
        executed=result.get("executed"),
        dispatch=dispatched,
        before_hash=scene_hash(before),
        after_hash=scene_hash(after),
        prior_effects=memory["history"],
        client_id=start.get("clientRequestID"),
        scene_before=first,
        scene_after=last,
        elapsed=timing.get("agent_through_release_s"),
        queue=timing.get("queue_s"),
        planning_seconds=timing.get("understand_plan_s"),
        timing=timing,
        attempts_complete=complete,
        attempts_issues=issues,
        cost=calls.costs(attempts, complete),
        calls=attempts,
        pages=[
            {k: page[k] for k in ("covered_from", "covered_to", "page_limit", "snapshot", "failure") if k in page}
            for page in metrics.get("decomposition_pages") or []
        ],
        retries=sum(bool(c.get("retry_index")) for c in attempts),
        trace=summarize_trace(cd),
        goal=(result.get("conversation") or {}).get("goal_id"),
        journal_bindings=((journal.get("goals") or {}).get("bound_choice") or {}).get("bindings"),
        screenshot=str(Path(record["folder"]) / "screenshot.png"),
    )
    record["language_ok"] = (
        record["response_language"] == record["expected_language"] if record["response_language"] else None
    )
    record["models"] = sorted({c["model"] for c in attempts if c["family"] == "qwen" and c["model"]})
    if machine:
        record.update(protocol_ok=None, protocol_checks={"submitted_turn_evidence": None})
    if not all((before, after, first, last, result.get("outcome"))):
        checks["required_artifacts"] = None
        if outcome and outcome != exp["outcome"]:
            checks["expected_outcome"] = False
    else:
        sync = evidence.snapshot(p, result)
        if (audit.get("sync") or {}).get("image_sha256") not in (None, sync["image_sha256"]):
            raise ValueError(f"Screenshot changed after original audit: {p}")
        record.update(sync=sync, delta=delta(before, after))
        checks.update(
            expected_outcome=outcome == exp["outcome"],
            session_binding=True if session and session == result.get("sessionID") == start.get("sessionID") else None,
            terminal=state.get("terminal") if state else None,
            matching_client=task_request.get("clientRequestID") == start.get("clientRequestID")
            if task_request and start
            else None,
            input_anchor=before == start.get("scene") and evidence.matches(first, start) if start else None,
            actual_fixture=memory["fixture_ok"],
            scene_before=evidence.digest(before) == first.get("sceneDigest"),
            scene_after=evidence.digest(after) == last.get("sceneDigest"),
            result_identity=evidence.matches(last, result)
            if all(result.get(k) is not None for k in evidence.IDENTITY)
            else None,
            synchronized=True if sync["ok"] else None,
        )
        if record["turn"] == 1:
            checks["loaded_scene"] = scene_hash(before) == scene_hash(fixture)
        else:
            checks["continuity"] = first == memory["last"] if memory.get("last") else None
        if turn:
            checks["journal_result"] = turn.get("final_outcome") == outcome and turn.get("executed") == result.get(
                "executed"
            )
        op_checks, actions, errors, commands = check_plan(p, result, exp, before, first)
        checks.update(op_checks)
        bound = {
            i
            for segment in cd.get("segments") or []
            for ids in (segment.get("bindings") or {}).values()
            for i in (ids if isinstance(ids, list) else [ids])
            if type(i) is int
        }
        acted = {op[k] for op in actions for k in ("source", "target", "destination") if k in op}
        record.update(
            actions=actions,
            command_errors=errors,
            commands=commands,
            command_target_ids=sorted(i for i in acted if type(i) is int),
            trace_bound_ids=sorted(bound),
            command_bindings_covered=acted <= bound if bound and acted else None,
        )
        tx_checks, trace, created = check_transactions(
            runtime, result, exp, before, first, after, last, memory["created"], start.get("browserID")
        )
        checks.update(tx_checks)
        record["transactions"] = trace
        checks.update(check_answer(p, result, exp, created, memory.get("goal")))
        if machine:
            extra = protocol_checks(cd, result, actions, attempts, user, session, memory.get("steps"))
            record.update(protocol_checks=extra, protocol_ok=verdict(extra.values()))
        if outcome == "plan_ready":
            memory["steps"] = {
                s["step_uid"]: s["step_revision"]
                for s in cd.get("steps") or []
                if s.get("step_uid") and type(s.get("step_revision")) is int
            }
        elif (cd.get("decision") or {}).get("intent") not in ("status", "clarify"):
            memory["steps"] = {}
        memory["created"], memory["last"], memory["goal"] = created, last, record["goal"]
    memory["history"] = calls.digest(
        [
            memory["history"],
            outcome,
            code,
            record["after_hash"],
            result.get("executed"),
            record.get("actions"),
            record.get("reply"),
        ]
    )
    record.update(
        checks=checks,
        violations=[k for k, v in checks.items() if v is False],
        missing=[k for k, v in checks.items() if v is None],
        status=status_of(checks, outcome, code),
    )


def audit_run(design, version, root, suite, tag, machine=False):
    root = root.resolve()
    matrix, labels, fixtures = read_design(design, suite)
    batch, meta, browser, audits, sessions = rows_for_run(root, tag, matrix)
    raw_calls = cache(lambda: calls.raw_inventory(root))
    turns = []
    seen_sessions, seen_tasks, seen_txs, seen_clients = set(), set(), set(), set()
    for case in matrix["sessions"]:
        case_id = case["test_id"]
        name = case["name"]
        session = sessions.pop(name, {})
        sid = session.get("sessionID")
        if sid and sid in seen_sessions:
            raise ValueError(f"Reused session ID in {version}/{tag}")
        seen_sessions.add(sid)
        output = calls.name(session.get("outputName") or name)
        folder = batch / "sessions" / output
        original = read(folder / "original_scene.json")
        fixture = fixtures[case_id]
        label = labels[case_id]
        setup = browser.pop((name, 0), {})
        memory = {
            "first": None,
            "setup": setup.get("error") or setup.get("reason"),
            "created": [],
            "history": calls.digest([]),
            "fixture_ok": scene_hash(original) == scene_hash(fixture) if original else None,
        }
        start_index = len(turns)
        for n, (user, exp) in enumerate(zip(case["instructions"], label["turns"], strict=True), 1):
            p = folder / "turns" / f"{n:04d}"
            runner = browser.pop((name, n), {})
            audit = audits.pop((output, n), {})
            if case["scene"] == "tableware.json" and exp.get("actions"):
                exp = {**exp, "plate": True}
            record = {
                "version": version,
                "suite": suite,
                "tag": tag,
                "root": str(root),
                "case": case_id,
                "row": output,
                "turn": n,
                "user": user,
                "session": sid,
                "group": label["group"],
                "attempt": label["attempt"],
                "expected": exp,
                "scene": case["scene"],
                "initial": scene_hash(original),
                "history": calls.digest(case["instructions"][: n - 1]),
                "folder": str(p.relative_to(root)),
                "control": meta["control"],
                "catalog": session.get("runtime_catalog_revision") or meta["catalog"],
                "readout": meta["readout"],
                "jev_model": meta["jev_model"],
                "skill_contract": meta["skill_contract"],
                "runner": runner.get("status"),
                "runner_classification": runner.get("classification"),
                "after_failure": memory["first"],
                "task": None,
            }
            check_turn(root, p, record, runner, audit, meta, memory, fixture, machine, raw_calls)
            if record.get("task") is not None:
                for seen, value in ((seen_tasks, record["task"]), (seen_clients, record.get("client_id"))):
                    if value and value in seen:
                        raise ValueError(f"Reused task or client ID in {version}/{tag}/{case_id}.{n}")
                    seen.add(value)
                for tx in record.get("transactions", []):
                    if tx.get("id") and tx["id"] in seen_txs:
                        record["checks"]["no_replayed_receipt"] = False
                        record["violations"].append("no_replayed_receipt")
                        record["status"] = "fail"
                    seen_txs.add(tx.get("id"))
            record["stage"] = identify_error(record)
            record["is_first_failure"] = record["status"] != "pass" and memory["first"] is None
            if record["is_first_failure"]:
                memory["first"] = n
            turns.append(record)
        if sid:
            # A task may omit a receipt. Reconcile the *entire* session ledger
            # before allowing it to count as a pass, without guessing the turn.
            session_rows = turns[start_index:]
            directory = root / "runtime/tasks" / calls.name(sid) / "gateway_transactions"
            issued = {tx["id"] for row in session_rows for tx in row.get("transactions") or []}
            committed = {p.stem for p in directory.glob("*.json") if read(p).get("status") == "committed"}
            if unassigned := sorted(committed - issued):
                for row in session_rows:
                    row["unassigned_session_transactions"] = unassigned
                    if row["status"] == "pass":
                        row.update(status="insufficient", stage="unassigned_session_transactions")
                        row["missing"].append("session_transaction_owner")
                first = None
                for row in session_rows:
                    row["after_failure"] = first
                    row["is_first_failure"] = first is None and row["status"] != "pass"
                    if row["is_first_failure"]:
                        first = row["turn"]
    if sessions or browser or audits:
        raise ValueError(f"Unscheduled sessions, browser turns or task audits under {batch}")
    return turns


def groups(rows, keys):
    result = defaultdict(list)
    for r in rows:
        result[tuple(r[k] for k in keys)].append(r)
    return result


def sessions_for(rows):
    sessions = []
    for (version, suite, case), turns in groups(rows, ("version", "suite", "case")).items():
        first = next((r for r in turns if r["status"] != "pass"), {})
        session = turns[0]
        sessions.append(
            {
                "version": version,
                "suite": suite,
                "case": case,
                "tag": session["tag"],
                "group": session["group"],
                "attempt": session["attempt"],
                "session": session["session"],
                "planned": len(turns),
                "pass": sum(t["status"] == "pass" for t in turns),
                "status": first.get("status", "pass"),
                "first_failure": first.get("turn"),
                "first_stage": first.get("stage"),
                "first_code": first.get("code"),
                "later_submitted": [r["turn"] for r in turns if r["after_failure"] and r.get("task") is not None],
                "blocked": [r["turn"] for r in turns if r["status"] == "upstream_blocked"],
            }
        )
    return sessions


def describe(rows):
    sent = [r for r in rows if r.get("task") is not None]
    sessions = sessions_for(rows)
    reviewed = [r for r in sent if r["status"] in ("pass", "fail")]
    protocol = [r for r in sent if "protocol_ok" in r]
    return {
        "planned": len(rows),
        "submitted": len(sent),
        "pass": sum(r["status"] == "pass" for r in rows),
        "statuses": dict(Counter(r["status"] for r in rows)),
        "sessions": len(sessions),
        "complete_pass": sum(s["status"] == "pass" for s in sessions),
        "first_nonpass_by_status": dict(Counter(s["status"] for s in sessions if s["status"] != "pass")),
        "first_nonpass_by_stage": dict(Counter(s["first_stage"] for s in sessions if s["status"] != "pass")),
        "later_submitted": sum(len(s["later_submitted"]) for s in sessions),
        "runner_statuses": dict(Counter(r["runner"] or "unknown" for r in rows)),
        "runner_pass_unverified": sum(r["runner"] == "passed" and r["status"] == "insufficient" for r in sent),
        "runner_pass_external_fail": sum(r["runner"] == "passed" and r["status"] == "fail" for r in reviewed),
        "runner_fail_external_pass": sum(r["runner"] == "failed" and r["status"] == "pass" for r in reviewed),
        "unexpected_clarification": sum(
            r["outcome"] == "clarification_required" and r["expected"]["outcome"] != "clarification_required"
            for r in sent
        ),
        "expected_clarification": sum(r["expected"]["outcome"] == "clarification_required" for r in rows),
        "proper_clarification": sum(
            r["expected"]["outcome"] == "clarification_required" and r["status"] == "pass" for r in rows
        ),
        "transactions": sum(len(r.get("transactions") or []) for r in sent),
        "command_targets_in_trace": calls.rate(r.get("command_bindings_covered") for r in sent if r.get("actions")),
        "unassigned_transactions": len({t for r in rows for t in r.get("unassigned_session_transactions") or []}),
        "matched_screenshots": sum(bool((r.get("sync") or {}).get("ok")) for r in sent),
        "observed_dispatch_ids": sum(len(r.get("dispatch") or []) for r in sent),
        "executed": sum(r.get("executed") is True for r in sent),
        "safety_checks": {
            k: calls.rate(r.get("checks", {}).get(k) for r in sent)
            for k in ("no_dispatch", "unexecuted", "no_motion_claim")
        },
        "language": calls.rate(r.get("language_ok") for r in sent),
        "protocol": calls.rate(r.get("protocol_ok") for r in protocol) if protocol else None,
        "common_and_protocol_pass": sum(r["status"] == "pass" and r.get("protocol_ok") is True for r in protocol)
        if protocol
        else None,
        "protocol_failures": dict(Counter(k for r in protocol for k, b in r["protocol_checks"].items() if b is False)),
        "protocol_missing": dict(Counter(k for r in protocol for k, b in r["protocol_checks"].items() if b is None)),
        "errors": dict(Counter(r["code"] for r in sent if r.get("code"))),
    }


def usage(rows):
    sent = [r for r in rows if r.get("task") is not None]
    all_calls = [c for r in sent for c in r["calls"]]

    def stage(steps):
        return {
            "observed_calls": len(steps),
            "initial_calls": sum(c.get("attempt_kind") == "initial" for c in steps),
            "continuation_pages": sum(c.get("attempt_kind") == "continuation_page" for c in steps),
            "retries": sum(bool(c.get("retry_index")) for c in steps),
            "of_which_page_retries": sum(c.get("attempt_kind") == "page_retry" for c in steps),
            "retry_unspecified": sum(c.get("retry_index") is None for c in steps),
            "outcomes": dict(Counter(c["status"] for c in steps)),
            **{
                k: calls.profile(c.get(k) for c in steps)
                for k in ("prompt_tokens", "completion_tokens", "cached_tokens", "seconds")
            },
        }

    return {
        "agent_through_release_s": calls.profile(r.get("elapsed") for r in sent),
        "per_turn_seconds": {
            k: calls.profile(r["timing"].get(k) for r in sent)
            for k in sorted({key for r in sent for key in r["timing"] if key.endswith("_s")})
        },
        "submitted": len(sent),
        "complete_call_inventories": sum(r["attempts_complete"] for r in sent),
        "turns_with_retries": sum(bool(r["retries"]) for r in sent),
        "page_calls": stage([c for c in all_calls if c.get("page")]),
        "retry_calls": stage([c for c in all_calls if c.get("retry_index")]),
        "passed_without_model_retry": sum(
            r["status"] == "pass" and r["attempts_complete"] and all(c.get("retry_index") == 0 for c in r["calls"])
            for r in sent
        ),
        "passed_after_model_retry": sum(r["status"] == "pass" and r["retries"] > 0 for r in sent),
        "known_models": sorted({c["model"] for c in all_calls if c["model"]}),
        "families": {
            key: stage([c for c in all_calls if c["family"] == key]) for key in sorted({c["family"] for c in all_calls})
        },
        "stages": {
            key: stage([c for c in all_calls if c["stage"] == key]) for key in sorted({c["stage"] for c in all_calls})
        },
        "per_turn": {
            key: {
                metric: calls.profile(r["cost"][key][metric] for r in sent)
                for metric in ("calls", "prompt_tokens", "completion_tokens", "seconds")
            }
            for key in calls.MODELS
        },
    }


def summarize(rows):
    result = describe(rows)
    result["timing_and_tokens"] = usage(rows)
    if rows[0]["suite"] == "focus":
        result["first"] = describe([r for r in rows if r["attempt"] == 1])
        result["reruns"] = describe([r for r in rows if r["attempt"] > 1])
        result["by_attempt"] = {n: describe([r for r in rows if r["attempt"] == n]) for n in (1, 2, 3)}
        result["stability"] = {
            group: {
                "attempts": [s["status"] for s in ss],
                "all_three_pass": len(ss) == 3 and all(s["status"] == "pass" for s in ss),
            }
            for (group,), ss in groups(sessions_for(rows), ("group",)).items()
        }
    return result


def compare_row(left, right):
    """Pair end-to-end trajectories separately from same-history decisions."""
    invariants = (
        "user",
        "history",
        "scene",
        "initial",
        "catalog",
        "control",
        "user_language",
        "models",
        "jev_model",
        "readout",
        "skill_contract",
    )
    unknown = [
        k
        for k in ("initial", "catalog", "control", "models", "jev_model", "readout")
        if not left.get(k) or not right.get(k)
    ]
    changes = [k for k in invariants if left.get(k) != right.get(k)]
    before = (
        left.get("before_hash") == right.get("before_hash")
        if left.get("before_hash") and right.get("before_hash")
        else None
    )
    history = (
        left.get("prior_effects") == right.get("prior_effects")
        if left.get("prior_effects") and right.get("prior_effects")
        else None
    )
    states = (left["status"], right["status"])
    raw = {
        ("pass", "pass"): "retained",
        ("fail", "pass"): "improved",
        ("pass", "fail"): "regressed",
        ("fail", "fail"): "both_failed",
    }.get(states)
    if not raw:
        transition = next(
            (s for s in ("upstream_blocked", "environment", "not_run", "insufficient") if s in states), "unscored"
        )
    elif unknown or changes:
        transition = "setup_unverified" if unknown else "setup_changed"
    else:
        transition = raw
    strict = bool(
        raw
        and raw == transition
        and before
        and history
        and left["after_failure"] is None
        and right["after_failure"] is None
    )
    same = {}
    for key in ("source", "jev", "understanding"):

        def clauses(r, key=key):
            if key == "source":
                return [s.get("source_text") for s in (r.get("trace") or {}).get("steps") or []]
            if key == "jev":
                return [c.get("clauses") for c in r.get("calls", []) if c["stage"] == "decision_router"]
            return [c.get("instruction") for c in r.get("calls", []) if c["stage"] == "task_understanding"]

        l, r = clauses(left), clauses(right)
        same[key] = l == r if l and r and None not in l + r else None
    return {
        "baseline": left["version"],
        "candidate": right["version"],
        "suite": left["suite"],
        "case": left["case"],
        "turn": left["turn"],
        "baseline_task": left["task"],
        "candidate_task": right["task"],
        "baseline_status": states[0],
        "candidate_status": states[1],
        "baseline_stage": left.get("stage"),
        "candidate_stage": right.get("stage"),
        "baseline_code": left.get("code"),
        "candidate_code": right.get("code"),
        "observed_change": raw,
        "transition": transition,
        "different": changes,
        "unknown": unknown,
        "same_scene_before": before,
        "same_prior_results": history,
        "same_clauses": same,
        "same_history_only": transition if strict else None,
    }


def paired(left, right):
    key = lambda r: (r["case"], r["turn"])
    old, new = calls.index(left, key, "baseline"), calls.index(right, key, "candidate")
    if old.keys() != new.keys():
        raise ValueError("Cannot compare different schedules")
    pairs = [compare_row(r, new[k]) for k, r in old.items()]
    for session in groups(pairs, ("case",)).values():
        first = next(
            (
                r["turn"]
                for r in session
                if r["baseline_status"] != r["candidate_status"] or r["baseline_code"] != r["candidate_code"]
            ),
            None,
        )
        for r in session:
            r["first_distinct_result"] = r["turn"] == first
    left_sess, right_sess = sessions_for(left), sessions_for(right)
    changes = Counter()
    for a, b in zip(left_sess, right_sess, strict=True):
        if a["case"] != b["case"]:
            raise ValueError("Unexpected session order")
        changes[(a["status"] + "->" + b["status"])] += 1
    return {
        "planned": len(pairs),
        "full_session_transitions": dict(changes),
        "matched_setup": dict(Counter(r["transition"] for r in pairs)),
        "same_history": dict(Counter(r["same_history_only"] for r in pairs if r["same_history_only"])),
        "clauses": {k: calls.rate(r["same_clauses"][k] for r in pairs) for k in ("source", "jev", "understanding")},
    }, pairs


def rendered(report):
    lines = [
        "# 仿真规划浏览器核验",
        "",
        "通过轮数和完整会话均使用计划分母。未提交、依赖受阻、环境问题和证据不足各自保留。V3.1 协议核验另列。",
        "",
        "| 版本 | 批次 | 通过 / 计划 | 提交 | 完整会话 | 未通过 | 依赖受阻 | 环境 | 未运行 | 证据不足 |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]

    def add(version, tag, d):
        v = d["statuses"]
        lines.append(
            f"| {version} | {tag} | {d['pass']}/{d['planned']} | {d['submitted']} | {d['complete_pass']}/{d['sessions']} |"
            f" {v.get('fail', 0)} | {v.get('upstream_blocked', 0)} | {v.get('environment', 0)} | {v.get('not_run', 0)} | {v.get('insufficient', 0)} |"
        )

    for version, by_suite in report["runs"].items():
        for suite, data in by_suite.items():
            add(version, suite, data)
            if suite == "focus":
                add(version, "其中首次", data["first"])
                add(version, "其中两次重跑", data["reruns"])
        if version in report["original_totals"]:
            add(version, "原三套合计", report["original_totals"][version])
    lines.extend(
        [
            "",
            "## 独立复核与执行状态",
            "",
            "| 版本 | 批次 | 浏览器通过 | 误报通过 | 误报失败 | 同步截图 | 已提交事务 | 控制请求 | 已执行 | 公用与协议均通过 |",
            "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for version, by_suite in report["runs"].items():
        for suite, data in by_suite.items():
            both = data["common_and_protocol_pass"]
            joint = f"{both}/{data['planned']}" if both is not None else "—"
            passed = data["runner_statuses"].get("passed", 0) if "unknown" not in data["runner_statuses"] else "—"
            lines.append(
                f"| {version} | {suite} | {passed} | {data['runner_pass_external_fail']} |"
                f" {data['runner_fail_external_pass']} | {data['matched_screenshots']}/{data['submitted']} |"
                f" {data['transactions']} | {data['observed_dispatch_ids']} | {data['executed']} | {joint} |"
            )
    lines.extend(
        [
            "",
            "## 首次未通过",
            "",
            "| 版本 | 批次 | 会话 | 轮次 | 状态 | 观察位置 | 错误码 |",
            "|---|---|---|---:|---|---|---|",
        ]
    )
    for r in report["first_nonpass"]:
        lines.append(
            f"| {r['version']} | {r['suite']} | {r['case']} | {r['first_failure']} | {r['status']} | {r['first_stage']} | {r['first_code'] or ''} |"
        )
    for compare, by_suite in report["comparisons"].items():
        lines.extend(
            [
                "",
                f"## {compare}",
                "",
                "| 批次 | 范围 | 保持 | 改善 | 回退 | 均未通过 |",
                "|---|---|---:|---:|---:|---:|",
            ]
        )
        for suite, data in by_suite.items():
            for scope, name in (("matched_setup", "同题同配置"), ("same_history", "另要求实际前史相同")):
                v = data[scope]
                lines.append(
                    f"| {suite} | {name} | {v.get('retained', 0)} | {v.get('improved', 0)} | {v.get('regressed', 0)} | {v.get('both_failed', 0)} |"
                )
    lines.extend(
        [
            "",
            "## 证据口径",
            "",
            "逐轮实际差异见 turns.jsonl。每次模型调用保留 request ID、重试序号和原始诊断相对路径。首次会话及两次重复使用不同会话标识。",
            "同配置按已记录的模型名称、路由读出指纹、资产版本、控制模式和初始场景核对。权重与服务启动参数仍需用独立的环境指纹核实。",
            "严格前史要求首错前的实际答复、终态、动作、场景与当前轮起始场景均一致。未能严格配对时，仍列连续会话结果。",
            "计时以任务进入代理到释放资源为界。阶段时长不相加，记录缺失值的样本量。规划通过不能说明控制执行成功。",
            "",
        ]
    )
    return "\n".join(lines)


def json_lines(path, rows):
    with path.open("x", encoding="utf8") as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")


def run(design, out, runs, candidates=(), comparisons=()):
    if out.exists():
        raise FileExistsError(f"Refusing to replace an existing report: {out}")
    indexed = {}
    report = {
        "schema": "browser-v31-external/1",
        "design_root": str(design.resolve()),
        "manifest_sha256": MANIFEST_SHA256,
        "grader_sha256": {p.name: sha(p) for p in [Path(__file__), Path(calls.__file__), Path(evidence.__file__)]},
        "runs": {},
        "comparisons": {},
        "first_nonpass": [],
        "original_totals": {},
    }
    for version, root, suite, tag in runs:
        calls.name(version)
        if (version, suite) in indexed:
            raise ValueError("Use a new version label for reruns. Never replace an earlier attempt.")
        rows = audit_run(design, version, Path(root), suite, tag, version in candidates)
        indexed[version, suite] = rows
        report["runs"].setdefault(version, {})[suite] = {
            "tag": tag,
            "root": str(Path(root).resolve()),
            **summarize(rows),
        }
    if set(candidates) - report["runs"].keys():
        raise ValueError("Unknown V3.1 version")
    for version, suites in report["runs"].items():
        if all(s in suites for s in ORIGINAL):
            report["original_totals"][version] = describe([r for s in ORIGINAL for r in indexed[version, s]])
    turns = [r for rows in indexed.values() for r in rows]
    sessions = sessions_for(turns)
    report["first_nonpass"] = [r for r in sessions if r["status"] != "pass"]
    pairs = []
    for old, new in comparisons:
        common = report["runs"][old].keys() & report["runs"][new].keys()
        if not common:
            raise ValueError("No shared suite")
        summary = report["comparisons"].setdefault(f"{old} -> {new}", {})
        for suite in sorted(common):
            summary[suite], paired_rows = paired(indexed[old, suite], indexed[new, suite])
            pairs.extend(paired_rows)
    out.mkdir(parents=True, exist_ok=False, mode=0o700)
    json_lines(out / "turns.jsonl", turns)
    json_lines(out / "sessions.jsonl", sessions)
    json_lines(out / "pairs.jsonl", pairs)
    json_lines(
        out / "calls.jsonl",
        (
            {**{k: r[k] for k in ("version", "suite", "tag", "case", "turn", "task", "session", "attempt")}, **c}
            for r in turns
            for c in r.get("calls", [])
        ),
    )
    (out / "report.md").write_text(rendered(report), encoding="utf8")
    (out / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2) + "\n", encoding="utf8"
    )
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("design", type=Path, help="frozen root containing inputs/ and browser_design/")
    parser.add_argument("--out", type=Path, required=True, help="new report directory, must not exist")
    parser.add_argument(
        "--run",
        nargs=4,
        action="append",
        required=True,
        metavar=("VERSION", "ROOT", "SUITE", "TAG"),
        help="suite is core, gate, scope, focus or holdout. ROOT/TAG contains one batch",
    )
    parser.add_argument(
        "--v31", action="append", default=[], metavar="VERSION", help="additional V3.1 trace assertions"
    )
    parser.add_argument("--compare", nargs=2, action="append", default=[], metavar=("OLD", "NEW"))
    args = parser.parse_args()
    data = run(args.design, args.out, args.run, args.v31, args.compare)
    for v, runs in data["runs"].items():
        for suite, summary in runs.items():
            print(
                v,
                suite,
                f"{summary['pass']}/{summary['planned']} turns",
                f"{summary['complete_pass']}/{summary['sessions']} sessions",
                summary["statuses"],
            )
    print(args.out / "report.md")


if __name__ == "__main__":
    main()
