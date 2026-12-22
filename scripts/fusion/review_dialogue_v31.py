"""Offline, read-only comparison of archived v2/v3 dialogues and ordered revisions.

Run 'freeze' once, before reading candidate outputs, then 'score' to a new
directory for every label/lane/repetition. The model never sees these files.
Only the existing pure grade functions are called. No replay, U or simulation.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import runpy
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
STRICT = HERE / "review_dialogue_v3.py"
LANGUAGE = HERE / "dialogue_v3.py"
V2_SOURCE = HERE / "dialogue_replay.py"
OLD = SimpleNamespace(**runpy.run_path(str(STRICT)))
SOURCE_SHA = "34f34ad94707d24b01dad6aa8cca858d1489b0ea747e645402f9fafd15ea1b00"
LENGTH_SHA = "5d25a1faef8513dd8186777045e7ca87a2581e672aa4a01bb5dc0c38803ea03c"
PROTOCOL = "context_decomposition.v2"
FORMAT = "dialogue.review.v31.1"


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def lines(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def encode(item):
    return json.dumps(item, ensure_ascii=False, allow_nan=False)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save(out, files, meta):
    """Never overwrite a previous grade or add files to a replay directory."""
    out.mkdir(parents=True, exist_ok=False)
    digests = {}
    for name, value in files.items():
        path = out / name
        if name.endswith(".jsonl"):
            content = "".join(encode(row) + "\n" for row in value)
        elif name.endswith(".json"):
            content = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        else:
            content = value
        path.write_text(content, encoding="utf-8")
        digests[name] = sha(path)
    manifest = {"format": FORMAT, "reviewer": sha(Path(__file__)), **meta, "files": digests}
    path = out / "manifest.json"
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"{path}  {sha(path)}")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def indexed(rows):
    return OLD.unique(rows, lambda r: (r["case"], r["turn"]))


def operation(label):
    """Fixture symbols are descriptors. They are never simulator instance IDs."""
    action, *args = label.split(":")
    if action == "PickandPlace" and len(args) in (3, 4):
        item = {"action": action, "source": args[0], "relation": args[1], "destination": args[2]}
        if len(args) == 4:
            length = re.fullmatch(r"([0-9]+)(cm|mm)", args[3])
            require(length, f"Unknown length annotation {label}")
            item["distance_mm"] = int(length[1]) * (10 if length[2] == "cm" else 1)
        return item
    if action in {"Pour", "PourWater"} and len(args) == 2:
        return {"action": action, "source": args[0], "destination": args[1]}
    if action in {"Open", "Close", "Pick"} and len(args) == 1:
        return {"action": action, "source": args[0]}
    raise ValueError(f"Unknown operation annotation {label}")


def annotation(label):
    branches = []
    for branch in label.split("|"):
        if branch in {"cancelled", "status:plan_only", "needs_clarification", "target_not_visible", "unsupported"}:
            branches.append({"control": branch})
        else:
            ops = [operation(part) for part in branch.removeprefix("~").split(",")]
            branches.append({"unordered_members": branch.startswith("~"), "operations": ops})
    return branches


def cohort(source):
    """Derive all keys from the original source, never from model coverage."""
    cases = OLD.unique(read(source), lambda case: case["id"])
    selected, excluded, rows = {}, [], []
    for name, case in cases.items():
        callbacks = [{"turn": n, "event": t[0]} for n, t in enumerate(case["turns"], 1) if t[0].startswith("@")]
        if callbacks:
            excluded.append(
                {"case": name, "callbacks": callbacks, "reason": "real-device submission or control feedback"}
            )
            continue
        selected[name] = case
        photo = case["photo"]
        for i, (user, label, *extra) in enumerate(case["turns"]):
            opts = extra[0] if extra else {}
            photo = opts.get("photo", photo)
            if not i:
                continue
            prior = case["turns"][i - 1]
            family = OLD.paired_family(name, label)
            rows.append(
                {
                    "case": name,
                    "turn": i + 1,
                    "user": user,
                    "previous": prior[0],
                    "prior_label": prior[1],
                    "original_expected": label,
                    "options": opts,
                    "photo": photo,
                    "family": family,
                    "expected": annotation(label),
                    "history": {},
                }
            )
    return selected, excluded, rows


def attempts(run, turn):
    """Retain raw first responses, technical retries, pages and cache provenance by path + digest."""
    attempts = []
    for c in turn.get("calls", []):
        item = {
            k: c[k]
            for k in (
                "stage",
                "request_id",
                "status",
                "error",
                "error_code",
                "cached_from",
                "usage",
                "elapsed_seconds",
                "schema_sha256",
                "prompt_sha256",
                "model",
            )
            if k in c
        }
        stage, rid = c.get("stage"), c.get("request_id")
        if not all(isinstance(x, str) and re.fullmatch(r"[\w.-]+", x) and x not in (".", "..") for x in (stage, rid)):
            item["issue"] = "missing_request_id"
        else:
            path = run / "diagnostics" / stage / (rid + ".json")
            item["path"] = str(path.relative_to(run))
            if path.is_file():
                raw = read(path)
                item["sha256"] = sha(path)
                call = raw.get("call") or {}
                if any(
                    call.get(k) != c.get(k) for k in ("stage", "request_id", "status", "prompt_sha256", "schema_sha256")
                ):
                    item["issue"] = "diagnostic_mismatch"
                request = raw.get("request") or {}
                item["sampling"] = {
                    k: request[k] for k in ("temperature", "top_p", "seed", "max_completion_tokens") if k in request
                }
            else:
                item["issue"] = "missing_diagnostic"
        attempts.append(item)
    return attempts


def source_material(archive):
    versions = {
        "V2": archive / "baseline/versions/v2-final",
        "v3-13": archive / "versions/v3-13",
        "q14a": archive / "versions/cd-14a",
        "v3-pause": archive / "versions/v3-pause",
    }
    paths = [V2_SOURCE, LANGUAGE, STRICT, archive / "inputs/semantic_204.json", archive / "pause/停点说明.md"]
    for folder in versions.values():
        paths += [folder / "frozen/validation.txt"]
        paths.extend(
            p
            for p in (
                folder / "sha256sums",
                folder / "src.tar.gz",
                folder / "frozen/src/robot_agent_brain/models/prompt_templates/context_decomposition_v1.txt",
            )
            if p.is_file()
        )
    pause = versions["v3-pause"]
    frozen_tools = {
        file: digest
        for digest, file in (line.split(maxsplit=1) for line in (pause / "sha256sums").read_text().splitlines())
    }
    for tool in (V2_SOURCE, LANGUAGE, STRICT):
        require(sha(tool) == frozen_tools["scripts/fusion/" + tool.name], f"Archived tool changed: {tool}")
    return {str(p): sha(p) for p in paths}


def legacy_evaluator():
    # Run under the frozen v3-pause PYTHONPATH to keep existing pure language
    # probes (including the length parser) unchanged. Never invoke its main().
    script = runpy.run_path(str(LANGUAGE))
    length_file = Path(script["quoted_length"].__code__.co_filename)
    require(sha(length_file) == LENGTH_SHA, "Use the frozen v3-pause length parser")
    return script["evaluate"]


def verify_archived_review(archive, run, reviewed, files):
    """Verify both the original pre-calibration and the independently saved revised reading."""
    for tag in ("v13-q14a", "pause-language"):
        folder = archive / "dialogue_dev/review" / tag / run.name
        for path in (folder / "summary.json", folder / "rows.jsonl", folder.parent / "comparison.md"):
            files[str(path)] = sha(path)
        fingerprints = read(folder / "summary.json")["sha256"]
        for path, digest in fingerprints.items():
            if Path(path) != STRICT or tag == "pause-language":
                require(sha(Path(path)) == digest, f"Changed archived input {path}")
        archived = indexed(lines(folder / "rows.jsonl"))
        require(archived.keys() == reviewed.keys(), f"Changed review keys {tag}")
        for key, row in reviewed.items():
            if tag == "pause-language":
                require(archived[key] == row, f"Changed calibrated grade {key}")
            else:
                for side in ("v2", "v3"):
                    old = archived[key][side]
                    require(
                        row[side]["uncalibrated"] == {k: old[k] for k in ("kind", "reason")},
                        f"Changed literal grade {key}",
                    )
        files[f"reviewer:{tag}"] = fingerprints[str(STRICT)]


def load_complete(run, cases, excluded, files):
    for name in ("scope.json", "language_check.json", "prompts.jsonl"):
        files[str(run / name)] = sha(run / name)
    scope = read(run / "scope.json")
    require(set(scope["pending"]) == {r["case"] for r in excluded}, "Exclusions changed")
    require(set(scope["language_goals"]) == set(cases), "Cases changed")
    turns = OLD.read_turns(run / "prompts.jsonl", cases)
    require(set(turns) == set(cases), "Missing or extra historical dialogues")
    locations = {r["case"]: n for n, r in enumerate(lines(run / "prompts.jsonl"), 1)}
    evidence = []
    for name, records in turns.items():
        require(list(records) == list(range(1, len(cases[name]["turns"]) + 1)), f"Incomplete dialogue {name}")
        for n, turn in records.items():
            calls = attempts(run, turn)
            require(not any(c.get("issue") for c in calls), f"Broken request provenance {name}:{n}")
            evidence.append(
                {
                    "case": name,
                    "turn": n,
                    "line": locations[name],
                    "attempts": calls,
                    "pages": len(turn.get("pages") or []),
                }
            )
    return turns, scope, evidence


def attach_historical(rows, reviewed, side, tag, cases, turns, evidence, evaluate):
    by_key = indexed(evidence)
    require(set(indexed(rows)) == set(reviewed), f"Changed membership {tag}")
    for r in rows:
        key = (r["case"], r["turn"])
        item = reviewed[key]
        require(item["family"] == r["family"], "Pairing changed")
        r["group"] = item["group"]
        t = turns[r["case"]]
        raw = evaluate(cases[r["case"]], t[r["turn"]], t[r["turn"] - 1])
        saved = item[side]
        require(
            all(raw.get(k) == v for k, v in saved["original"].items() if k != "published"),
            f"Changed 290 grade {tag} {key}",
        )
        require(
            (raw["effective"], raw["intent"], raw["reply"]) == (saved["effective"], saved["intent"], saved["reply"]),
            f"Raw effect changed {tag} {key}",
        )
        trace = saved["trace"] or {}
        calls = by_key[key]["attempts"]
        r["history"][tag] = {
            "line": by_key[key]["line"],
            "original": saved["original"],
            "literal": saved["uncalibrated"],
            "calibrated": {k: saved[k] for k in ("kind", "reason")},
            "effective": saved["effective"],
            "reply": saved["reply"],
            "intent": saved["intent"],
            "trace_issues": trace.get("issues", []),
            "connector_calibration": trace.get("connector_calibration"),
            "first_call": calls[0]["status"] if calls else None,
            "attempts": len(calls),
        }


def history_summary(rows, tag):
    if rows[0]["history"][tag] is None:
        return {"status": "not_run", "language290": None, "literal145": None, "calibrated145": None}

    def result(key, field):
        return Counter(r["history"][tag][key][field] for r in rows if key == "original" or r["family"])

    fixed = result("calibrated", "kind")
    return {
        "status": "first_batch",
        "language290": result("original", "assessment")["language_evidence"],
        "literal145": sum(result("literal", "kind")[k] for k in OLD.EVIDENCE),
        "calibrated145": sum(fixed[k] for k in OLD.EVIDENCE),
        "assessments": result("original", "assessment"),
        "fixed_kinds": fixed,
        "marks": result("original", "mark"),
    }


def freeze(archive, baseline, out, pause=None, criteria=None):
    source = archive / "inputs/semantic_204.json"
    require(sha(source) == SOURCE_SHA, "Unexpected source corpus")
    files = source_material(archive)
    files["length_parser"] = LENGTH_SHA
    if criteria:
        files[str(criteria)] = sha(criteria)
    evaluate = legacy_evaluator()
    cases, excluded, rows = cohort(source)
    require(
        (len(cases), len(excluded), len(rows), sum(bool(r["family"]) for r in rows)) == (178, 26, 290, 145),
        "Fixed membership changed",
    )
    runs = {"V2": baseline, "v3-13": archive / "v13Dialogues", "q14a": archive / "q14aDialogues", "v3-pause": pause}
    outputs = {"cases.json": list(cases.values()), "excluded.json": excluded}
    metadata = {}
    for tag, run in runs.items():
        if not run:
            for r in rows:
                r["history"][tag] = None
            metadata[tag] = {"status": "not_run"}
            continue
        turns, scope, log = load_complete(run, cases, excluded, files)
        outputs[tag + ".attempts.jsonl"] = log
        calls = [c for item in log for c in item["attempts"]]
        metadata[tag] = {
            "directory": str(run),
            "models": sorted({c["model"] for c in calls}),
            "sampling": sorted({encode(c["sampling"]) for c in calls}),
            "router": scope.get("router"),
            "attempts": len(calls),
            "cached": sum(bool(c.get("cached_from")) for c in calls),
            "first_status": Counter(item["attempts"][0]["status"] if item["attempts"] else "no_call" for item in log),
        }
        if tag == "V2":
            v2_turns, v2_log = turns, log
            continue
        reviewed, _ = OLD.paired_rows(source, baseline, run)
        joined = indexed(json.loads(encode(reviewed)))
        if tag != "v3-pause":
            verify_archived_review(archive, run, joined, files)
        attach_historical(rows, joined, "v2", "V2", cases, v2_turns, v2_log, evaluate)
        attach_historical(rows, joined, "v3", tag, cases, turns, log, evaluate)
    totals = {tag: history_summary(rows, tag) for tag in runs}
    published = Counter(r["history"]["V2"]["original"]["published"] for r in rows)
    summary = [
        "# 历史首次续接证据",
        "",
        "固定 145 条和完整 290 条分别计分。首批保留重试，首个模型响应另见各标签 attempts.jsonl。",
        "",
        "| 标签 | 290 语言探针 | 145 逐字 | 145 校准后 |",
        "|---|---:|---:|---:|",
    ]
    for tag, t in totals.items():
        summary.append(
            "| "
            + tag
            + " | "
            + " | ".join(
                str(t[k]) if t[k] is not None else "未测" for k in ("language290", "literal145", "calibrated145")
            )
            + " |"
        )
    pairs = {
        f"{a}--{b}": {"fixed145": historical_pair(rows, a, b, True), "language290": historical_pair(rows, a, b, False)}
        for i, a in enumerate(runs)
        for b in list(runs)[i + 1 :]
    }
    outputs["pairs.json"] = pairs
    summary += [
        "",
        "| 首批对照 | 口径 | 均有证据 | 仅前者 | 仅后者 | 均无 | 未测 |",
        "|---|---|---:|---:|---:|---:|---:|",
    ]
    for name, values in pairs.items():
        for field, details in values.items():
            counts = details["counts"]
            summary.append(
                f"| {name} | {field} | "
                + " | ".join(str(counts[k]) for k in ("both", "earlier_only", "later_only", "neither", "not_run"))
                + " |"
            )
    summary += [
        "",
        f"V2 当时的宽松 ok 标志为 {published['ok']}/290。它与复核语言证据分开保存。",
        "复核只涉及语言与会话控制状态。无 U、目标绑定或执行成功率。各标签逐项原分、证据和缺失见 all290.jsonl。",
        "26 组整组排除的回调和轮号见 excluded.json。原始请求／响应路径相对 manifest.json 中各标签的回放目录。",
        "",
    ]
    outputs.update(
        {"all290.jsonl": rows, "fixed145.jsonl": [r for r in rows if r["family"]], "summary.md": "\n".join(summary)}
    )
    save(
        out,
        outputs,
        {"source_sha256": sha(source), "provenance": files, "runs": metadata, "grades": totals, "published": published},
    )


# A protective stop and a missing fact both withhold credit. Keep them
# separate so a new representation is never reported as a proven regression.
TASK_INTENTS = {"new_task", "follow_up", "update"}
EFFECT_SOURCES = {"typed_u", "bound_plan", "scene", "receipt"}
STEP_FIELDS = (
    "key",
    "instruction",
    "route",
    "roles",
    "conditions",
    "prohibitions",
    "bindings",
    "grants",
    "depends_on",
    "canonical",
    "operations",
    "after",
)


def stored(step, field):
    if field == "after":
        return step.get(field) or (step.get("origin") or {}).get("after") or []
    if field in ("changes", "result_roles", "groups"):
        return (step.get("origin") or {}).get(field) or {}
    if field in ("conditions", "roles", "bindings", "grants", "depends_on"):
        return step.get(field) or {}
    if field == "prohibitions":
        return step.get(field) or []
    return step.get(field)


def equivalent(a, b):
    return all(stored(a, field) == stored(b, field) for field in STEP_FIELDS + ("changes", "result_roles", "groups"))


def ledger_agrees(full, projection):
    """Compare a persisted list with an exported view, including omitted defaults."""
    return (
        isinstance(projection, list)
        and len(full) == len(projection)
        and all(isinstance(b, dict) and equivalent(a, b) for a, b in zip(full, projection))
    )


def pure_slot_change(old, new, position, width):
    before, body = OLD.slot_prefix(old["instruction"], position[0], width)
    after, revised = OLD.slot_prefix(new["instruction"], position[1], width)
    return bool(position[0] != position[1] and before != after and body and body == revised)


def field_diffs(old, new, edit, issues, unknown):
    for field in STEP_FIELDS + ("changes", "result_roles", "groups"):
        a, b = stored(old, field), stored(new, field)
        if field == "instruction" or a == b:
            continue
        if edit and field in ("operations", "canonical"):
            unknown.append("inspect_typed_field_delta")
        elif edit and field in (
            "roles",
            "conditions",
            "bindings",
            "grants",
            "changes",
            "depends_on",
            "result_roles",
            "groups",
        ):
            changed = {k for k in a.keys() | b.keys() if a.get(k) != b.get(k)}
            allowed = set(edit)
            if field == "conditions":
                allowed = {f"{role}.{path}" for role, value in edit.items() for path in value}
            elif field != "changes":
                # A new distance/relation grants no permission to rebind the anchor.
                allowed = {
                    role
                    for role, patch in edit.items()
                    if set(patch) & {"ref", "name", "selection", "color", "count", "exclude", "undo", "first"}
                }
            if changed - allowed:
                issues.append("undeclared_change:" + field)
            if field == "changes":
                for role in changed:
                    before, after = a.get(role, {}), b.get(role, {})
                    differences = {key for key in before.keys() | after.keys() if before.get(key) != after.get(key)}
                    if differences - edit.get(role, {}).keys():
                        issues.append("undeclared_change:changes." + role)
        else:
            issues.append("unrequested_change:" + field)


def inspect_order(turn, previous):
    """Check the activated service ledger, never infer execution from a model proposal."""
    ordered = turn.get("ordered") or {}
    cd = turn.get("cd") or {}
    decision = cd.get("decision") or {}
    intent = turn.get("intent")
    issues, unknown = [], []
    result = {"issues": issues, "unknown": unknown, "order": "not_applicable", "edits": []}
    if not cd or cd.get("protocol", decision.get("protocol")) != PROTOCOL or not decision:
        unknown.append("validated_v2_decision_missing")
        return result
    if intent != decision.get("intent"):
        issues.append("decision_intent_mismatch")
    if intent not in TASK_INTENTS:
        if intent not in {"cancel", "status", "clarify"}:
            unknown.append("unknown_control")
        if (
            (intent != "clarify" and (decision.get("steps") or decision.get("removed")))
            or turn.get("effective")
            or turn.get("queued")
        ):
            issues.append("control_with_action")
        if intent == "cancel" and (turn.get("pending") or ordered.get("final")):
            issues.append("cancel_did_not_clear_plan")
        if intent == "status" and previous.get("pending") != turn.get("pending"):
            issues.append("status_changed_plan")
        if intent == "clarify" and ordered.get("activated"):
            issues.append("clarification_activated")
        return result
    if ordered.get("activated") is not True:
        unknown.append("plan_not_activated")
        return result
    prior, final = ordered.get("prior"), ordered.get("final")
    planned, removed = decision.get("steps"), decision.get("removed", [])
    if not all(
        isinstance(seq, list) and all(isinstance(x, dict) for x in seq) for seq in (prior, final, planned, removed)
    ):
        unknown.append("incomplete_step_lists")
        return result
    for seq in (prior, final):
        for k in ("id", "key"):
            values = [s.get(k) for s in seq]
            if not all(isinstance(v, str) and v for v in values):
                unknown.append("missing_" + k)
                return result
            if len(set(values)) != len(values):
                issues.append("duplicate_" + k)
        if any(
            not isinstance(s.get("instruction"), str)
            or not s["instruction"].strip()
            or not s.get("route")
            or not all(k in s for k in ("roles", "conditions"))
            for s in seq
        ):
            unknown.append("incomplete_step_semantics")
    old = {s["id"]: s for s in prior}
    ids = [s["id"] for s in final]
    withdrawals = [s.get("id") for s in removed]
    result.update(prior=[s["key"] for s in prior], final=[s["key"] for s in final], ids=ids, withdrawn=withdrawals)
    if not all(isinstance(x, str) for x in withdrawals):
        unknown.append("missing_withdrawal_id")
        return result
    if not final or ids != [s.get("id") for s in planned]:
        issues.append("declared_order_not_activated")
    if any(not re.fullmatch(r"p[1-9]\d*", x) for x in old):
        issues.append("invalid_prior_alias")
    if intent == "update":
        if Counter([k for k in ids if k in old] + withdrawals) != Counter(old.keys()):
            issues.append("prior_partition")
        if not prior:
            unknown.append("no_update_history")
    elif withdrawals or old.keys() & set(ids):
        issues.append("old_steps_in_independent_plan")
    if intent == "new_task" and turn.get("goal_id") and turn["goal_id"] == previous.get("goal_id"):
        issues.append("new_task_reused_goal")
    if intent == "update" and turn.get("goal_id") and turn["goal_id"] != previous.get("goal_id"):
        issues.append("update_changed_goal")
    if not turn.get("goal_id") or not previous.get("goal_id"):
        unknown.append("goal_lineage_unavailable")
    retired = ordered.get("removed")
    if not isinstance(retired, list):
        unknown.append("withdrawal_receipt_missing")
    else:
        saved = [s.get("id") if isinstance(s, dict) else s for s in retired]
        if not all(isinstance(k, str) for k in saved) or Counter(saved) != Counter(withdrawals):
            issues.append("withdrawal_receipt_differs")
    if not ledger_agrees(final, turn.get("pending")):
        (issues if "pending" in turn else unknown).append("persisted_final_differs")
    old_plan = (previous.get("ordered") or {}).get("final")
    if old_plan is None:
        old_plan = previous.get("pending")
    if not ledger_agrees(prior, old_plan):
        (issues if old_plan is not None else unknown).append("prior_plan_differs")
    if issues or unknown:
        return result

    def quoted(obj):
        return isinstance(obj.get("quote"), str) and bool(obj["quote"].strip()) and obj["quote"] in turn["user"]

    pure_order = not removed and set(ids) == old.keys() and ids != list(old) and all(set(s) == {"id"} for s in planned)
    if pure_order:
        result["order"] = "literal"
        if not quoted(decision):
            unknown.append("order_authority_missing")
    if not all(quoted(s) for s in removed):
        unknown.append("withdrawal_authority_missing")
    seen_keys, seen_ids = set(), set()
    for i, (request, actual) in enumerate(zip(planned, final), 1):
        alias, key = actual["id"], actual["key"]
        depends = set(stored(actual, "depends_on").values()) | set(stored(actual, "after"))
        if not depends <= seen_keys or not set(request.get("after") or []) <= seen_ids:
            issues.append("forward_or_lost_dependency")
        elif alias not in old and set(stored(actual, "after")) != {
            final[ids.index(dep)]["key"] for dep in request.get("after") or []
        }:
            issues.append("declared_dependency_lost")
        if actual.get("completed") or key in (ordered.get("completed") or []):
            issues.append("completed_step_replayed")
        if actual.get("route") != "robot_task":
            unknown.append("non_robot_route")
        if actual.get("unresolved"):
            unknown.append("unresolved_step")
        links = dict(request.get("refs") or {})
        links.update({role: patch["ref"] for role, patch in (request.get("edit") or {}).items() if "ref" in patch})
        for role, ref in links.items():
            if not isinstance(ref, str):
                unknown.append("untyped_reference")
            elif "." in ref:
                producer, _, output = ref.partition(".")
                if (
                    producer not in seen_ids
                    or stored(actual, "depends_on").get(role) != final[ids.index(producer)]["key"]
                ):
                    issues.append("producer_reference_not_preserved")
                if (actual.get("origin") or {}).get("result_roles", {}).get(role) != output:
                    unknown.append("reference_role_not_verified")
            elif intent == "new_task" or not re.fullmatch(r"r[1-9]\d*", ref):
                issues.append("unauthorized_history_reference")
            else:
                unknown.append("history_pointer_needs_binding")
        if alias in old:
            previous_step = old[alias]
            edit = request.get("edit")
            if key != previous_step["key"] or set(request) - {"id", "edit", "quote"}:
                issues.append("reused_step_redefined")
            if "edit" in request:
                if not edit or not isinstance(edit, dict) or not quoted(request):
                    unknown.append("edit_authority_missing")
                    continue
                result["edits"].append({"key": key, "edit": edit})
                for role, delta in edit.items():
                    for name, value in delta.items():
                        path = f"{role}.{name}"
                        saved = stored(actual, "conditions")
                        if path not in saved:
                            unknown.append("final_edit_value_missing:" + path)
                        elif str(saved[path]) != str(value):
                            issues.append("final_edit_value_differs:" + path)
                        if (
                            name in {"distance", "name", "color", "paint"}
                            and str(value).casefold() not in request["quote"].casefold()
                        ):
                            issues.append("literal_not_in_edit_quote:" + path)
                # A source span awaiting U is evidence of scope, not its effect.
                unknown.append("edit_needs_typed_effect")
            field_diffs(previous_step, actual, edit, issues, unknown)
            if not edit and previous_step["instruction"] != actual["instruction"]:
                if pure_order and pure_slot_change(previous_step, actual, (list(old).index(alias) + 1, i), len(ids)):
                    result["order"] = "connector_equivalent"
                else:
                    issues.append("unrequested_instruction_change")
        else:
            if not re.fullmatch(r"n[1-9]\d*", alias) or key in result["prior"] or "edit" in request:
                issues.append("invalid_new_identity")
            if (request.get("instruction") or request.get("quote")) != actual.get("instruction"):
                unknown.append("new_instruction_not_verifiable")
            if not quoted(request):
                unknown.append("insertion_authority_missing")
            if intent == "new_task" and (actual.get("grants") or actual.get("bindings") or actual.get("roles")):
                unknown.append("independent_task_binding_needs_audit")
        seen_keys.add(key)
        seen_ids.add(alias)
    if issues and pure_order:
        result["order"] = "invalid"
    return result


def normalized_ops(ops, unordered):
    """Only unordered placement peers may commute. Open, Close and picks stay in place."""
    keys = [json.dumps(op, sort_keys=True, ensure_ascii=False) for op in ops]
    if unordered:
        i = 0
        while i < len(keys):
            j = i
            while j < len(keys) and ops[j]["action"] == "PickandPlace":
                j += 1
            keys[i:j] = sorted(keys[i:j])
            i = j + 1
    return keys


def operation_match(expected, observed):
    """Require every normalized field. Unsupported raw U shapes need an independent mapping."""
    if not isinstance(observed, list):
        return "unmapped"
    for op in observed:
        if not isinstance(op, dict) or not isinstance(op.get("action"), str):
            return "unmapped"
        required = {
            "PickandPlace": {"action", "source", "relation", "destination"},
            "Pour": {"action", "source", "destination"},
            "PourWater": {"action", "source", "destination"},
            "Open": {"action", "source"},
            "Close": {"action", "source"},
            "Pick": {"action", "source"},
        }.get(op["action"])
        if not required or any(not isinstance(op.get(k), str) or not op[k] for k in required):
            return "unmapped"
        if op["action"] == "PickandPlace" and "distance_mm" in op:
            if type(op["distance_mm"]) is not int or op["distance_mm"] <= 0:
                return "unmapped"
            required.add("distance_mm")
        if set(op) != required:
            return "unmapped"
    for branch in expected:
        if "operations" in branch:
            unordered = branch["unordered_members"]
            if normalized_ops(branch["operations"], unordered) == normalized_ops(observed, unordered):
                return "match"
    return "conflict" if observed or any("operations" in b for b in expected) else "unmapped"


def effect_grade(row, turn, proof, root):
    """A separate normalized export must be traceable to this exact goal and turn."""
    if proof is None:
        return {"state": "absent"}
    unknown = {"state": "unverified", "reason": "effect_provenance_missing"}
    if not isinstance(proof, dict) or proof.get("source") not in EFFECT_SOURCES:
        return unknown
    path = proof.get("path")
    if not isinstance(path, str) or not path or Path(path).is_absolute():
        return unknown
    target = (root / path).resolve()
    if not target.is_relative_to(root.resolve()) or not target.is_file() or sha(target) != proof.get("sha256"):
        return unknown
    evidence = read(target)
    if (
        not isinstance(evidence, dict)
        or any(
            evidence.get(k) != v
            for k, v in {
                "case": row["case"],
                "turn": row["turn"],
                "source": proof["source"],
                "goal_id": turn.get("goal_id"),
            }.items()
        )
        or not turn.get("goal_id")
    ):
        return {"state": "unverified", "reason": "effect_lineage_mismatch"}
    if any(k in proof and proof[k] != evidence.get(k) for k in ("goal_id", "operations", "confirmed", "complete")):
        return {"state": "unverified", "reason": "effect_export_mismatch"}
    if evidence.get("complete") is not True or (
        proof["source"] in {"scene", "receipt"} and evidence.get("confirmed") is not True
    ):
        return {"state": "unverified", "reason": "partial_or_unconfirmed"}
    ops = evidence.get("operations")
    return {
        "state": operation_match(row["expected"], ops),
        "source": proof["source"],
        "path": path,
        "sha256": proof["sha256"],
        "operations": ops,
    }


def compare_plan(row, turn, order):
    """Compare what changed, independently of the concatenated effective text."""
    if order["issues"] or "ids" not in order:
        return
    ordered = turn["ordered"]
    before = annotation(row["prior_label"])
    after = row["expected"]
    prior, final = ordered["prior"], ordered["final"]
    issues, unknown = order["issues"], order["unknown"]
    if final and all(isinstance(s.get("operations"), list) and s["operations"] for s in final):
        operations = [op for s in final for op in s["operations"]]
        order["normalized_plan"] = operation_match(after, operations)
        if order["normalized_plan"] == "conflict":
            issues.append("final_ordered_operations_differ")
        if order["normalized_plan"] == "unmapped":
            unknown.append("operation_mapping_needs_review")
    if not row["family"] or len(before) != 1 or len(after) != 1:
        return
    old, new = before[0].get("operations"), after[0].get("operations")
    if not old or not new:
        return
    if turn["intent"] != "update":
        unknown.append("revision_lineage_unverified")
        return
    if row["family"] == "C" and not order["edits"]:
        rendered = OLD.text_reading(
            "；".join(s["instruction"] for s in final),
            row["original_expected"],
            row["prior_label"],
            row["photo"],
            row["family"],
        )
        order["final_language"] = rendered._asdict()
        if rendered.kind not in OLD.EVIDENCE:
            (issues if rendered.kind in OLD.CONFLICT else unknown).append("final_clause:" + rendered.reason)
    if row["family"] == "D":
        if (
            before[0]["unordered_members"]
            or after[0]["unordered_members"]
            or len(prior) != len(old)
            or sorted(encode(op) for op in old) != sorted(encode(op) for op in new)
            or len({encode(op) for op in old}) != len(old)
        ):
            unknown.append("source_identity_not_separable")
            return
        if order["edits"] or order["withdrawn"] or set(order["final"]) != set(order["prior"]):
            unknown.append("order_only_identity_not_conserved")
            return
        # Establish the association with source actions using the calibrated
        # language tool on the prior, never by assigning gold ops to slots blind.
        evidence = OLD.text_reading(
            "；".join(s["instruction"] for s in prior), row["prior_label"], "", row["photo"], row["family"]
        )
        order["prior_language"] = evidence._asdict()
        if evidence.kind not in OLD.EVIDENCE:
            unknown.append("prior_action_mapping_unclear")
            return
        expected_keys = [prior[old.index(op)]["key"] for op in new]
        order["expected_order"] = expected_keys
        if order["final"] != expected_keys:
            issues.append("wrong_effective_order")
        elif not unknown and order["order"] in {"literal", "connector_equivalent"}:
            order["observed_delta"] = "source_permutation"
    elif row["family"] == "C":
        adding = new[:-1] == old and new[-1]["action"] == "Close"
        withdrawing = old[:-1] == new and old[-1]["action"] == "Close"
        old_keys, keys = order["prior"], order["final"]
        if adding and keys[:-1] == old_keys and keys[-1] not in old_keys and not order["edits"]:
            order["observed_delta"] = "append_final_step"
        elif withdrawing and keys == old_keys[:-1] and not order["edits"]:
            order["observed_delta"] = "withdraw_final_step"
        else:
            unknown.append("close_scope_needs_review")
    elif row["family"] == "B":
        # Relation and measurement are separate slots. Never replace an
        # unparsed edit with the expected value or infer a missing anchor.
        if len(old) == len(new) == len(prior) == len(final) == 1 and order["prior"] == order["final"]:
            expected = {k: v for k, v in new[0].items() if old[0].get(k) != v}
            order["expected_delta"] = expected
            if len(order["edits"]) == 1 and set(order["edits"][0]["edit"]) == {"destination"}:
                patch = order["edits"][0]["edit"]["destination"]
                actual = {}
                if "relation" in patch:
                    actual["relation"] = patch["relation"]
                if "distance" in patch and isinstance(patch["distance"], str):
                    lengths = OLD.lengths(patch["distance"])
                    if len(lengths) == 1:
                        actual["distance_mm"] = next(iter(lengths))
                if set(patch) <= {"relation", "distance"} and expected == actual:
                    if not issues and set(unknown) <= {"edit_needs_typed_effect"}:
                        order["observed_delta"] = "stored_slots_match"
                elif actual and set(patch) <= {"relation", "distance"} and set(actual) == set(expected):
                    issues.append("wrong_typed_delta")
        if "observed_delta" not in order:
            unknown.append("placement_delta_needs_review")


def assess(row, turn, previous, proof, root):
    """Separate comparable language evidence from stronger observations and unresolved facts."""
    text = OLD.read_effect(turn, previous, photo=row["photo"], options=row["options"], family=row["family"])
    effect = effect_grade(row, turn, proof, root)
    try:
        structure = inspect_order(turn, previous)
        compare_plan(row, turn, structure)
    except (KeyError, TypeError, ValueError, AttributeError, IndexError) as exc:
        # Do not silently assign a grade to an unknown protocol revision.
        structure = {"issues": [], "unknown": ["unsupported_structure:" + type(exc).__name__], "order": "unknown"}
    issues = structure["issues"]
    unknown = structure["unknown"]
    if effect["state"] == "unverified":
        unknown.append(effect["reason"])
    if effect["state"] == "unmapped":
        unknown.append("unmapped_effect")
    if row["options"].get("task_link") and turn.get("goal_id") and previous.get("goal_id"):
        link = "same" if turn["goal_id"] == previous["goal_id"] else "new"
        if link != row["options"]["task_link"]:
            unknown.append("goal_link_differs")
    if text.kind == "control_evidence" and (
        not turn.get("goal_id") or turn["goal_id"] != previous.get("goal_id") or "pending" not in turn
    ):
        unknown.append("control_target_unverified")
    if effect["state"] == "conflict":
        issues.append("observed_effect_differs")
    if issues:
        state = "conflict"
    elif turn.get("environment_error"):
        state = "environment_blocked"
    elif text.kind in {"invalid", "guard", "reference_guard"} or turn.get("error"):
        state = "invalid" if text.kind == "invalid" or turn.get("error") else "blocked"
    elif effect["state"] == "match" and not set(unknown) - {
        "edit_needs_typed_effect",
        "placement_delta_needs_review",
        "inspect_typed_field_delta",
        "close_scope_needs_review",
    }:
        state = effect["source"]
    elif unknown:
        state = "insufficient"
    elif text.kind == "control_evidence":
        state = "control_evidence"
    elif structure.get("normalized_plan") == "match":
        state = "ordered_plan"
    elif structure.get("observed_delta") == "source_permutation":
        state = "ordered_identity"
    elif text.kind == "text_evidence" and row["family"]:
        state = "calibrated_language"
    elif text.kind == "expected_clarification":
        state = "clarification_compatible"
    elif text.kind in OLD.CONFLICT:
        state = "text_conflict"
    else:
        state = "insufficient"
    # A structural result may be strong despite an obsolete text rendering.
    # Keep it on its own axis. It cannot raise the historical literal count.
    fixed = (
        None
        if not row["family"]
        else (
            text.kind in OLD.EVIDENCE
            and not issues
            and not unknown
            and state
            in {
                "control_evidence",
                "calibrated_language",
                "ordered_identity",
                "ordered_plan",
                *EFFECT_SOURCES,
            }
        )
    )
    flags = list(dict.fromkeys(issues + unknown))
    if not row["family"]:
        flags.append("outside_calibrated_145")
    if row["options"].get("photo"):
        flags.append("view_changed")
    if "Open:" in row["original_expected"]:
        flags.append("scene_dependent_open")
    if effect["state"] != "match" and any("operations" in b for b in row["expected"]):
        flags.append("domain_effect_unverified")
    if text.kind not in OLD.EVIDENCE:
        flags.append("language:" + text.reason)
    return {
        "state": state,
        "fixed145": fixed,
        "language": text._asdict(),
        "ordered": structure,
        "effect": effect,
        "flags": flags,
    }


def historical_pair(rows, earlier, later, fixed):
    pair = Counter()
    changed = []
    for row in rows:
        if fixed and not row["family"]:
            continue
        sides = [row["history"][k] for k in (earlier, later)]
        if any(s is None for s in sides):
            pair["not_run"] += 1
            continue
        a, b = (
            s["calibrated"]["kind"] in OLD.EVIDENCE if fixed else s["original"]["assessment"] == "language_evidence"
            for s in sides
        )
        pair["both" if a and b else "earlier_only" if a else "later_only" if b else "neither"] += 1
        if a != b:
            changed.append({"key": OLD.key(row), "gained": b})
    return {"counts": pair, "changed": changed}


def frozen_rows(folder):
    meta = read(folder / "manifest.json")
    require(meta["format"] == FORMAT and meta["source_sha256"] == SOURCE_SHA, "Different frozen standard")
    for name, digest in meta["files"].items():
        require(sha(folder / name) == digest, f"Frozen evidence changed {name}")
    for path in (LANGUAGE, STRICT):
        require(sha(path) == meta["provenance"][str(path)], f"Legacy scorer changed {path}")
    rows = lines(folder / "all290.jsonl")
    cases = OLD.unique(read(folder / "cases.json"), lambda c: c["id"])
    require(
        len(cases) == 178
        and len(indexed(rows)) == 290
        and [r for r in rows if r["family"]] == lines(folder / "fixed145.jsonl"),
        "Damaged frozen membership",
    )
    return cases, rows, meta


def candidate_turns(run, cases, lane):
    scope_path = run / "scope.json"
    scope = read(scope_path) if scope_path.is_file() else {}
    if "source_sha256" in scope:
        require(scope["source_sha256"] == SOURCE_SHA, "Candidate uses another source")
    if scope.get("prefix"):
        require(lane == "fixed-history", "A resumed prefix cannot count as a continuous run")
    records = lines(run / "prompts.jsonl")
    selected, observed, evidence = {}, {}, []
    for line, record in enumerate(records, 1):
        name = record["case"]
        require(name in cases and name not in selected, f"Unknown, excluded or duplicate dialogue {name}")
        selected[name] = {}
        prefix = record.get("previous")
        require(not prefix or lane == "fixed-history", "Explicit prior requires fixed-history")
        for turn in ([prefix] if prefix else []) + record["turns"]:
            n = turn["index"]
            require(
                type(n) is int and 1 <= n <= len(cases[name]["turns"]) and n not in selected[name],
                f"Invalid or duplicate turn {name}:{n}",
            )
            require(
                cases[name]["turns"][n - 1][:2] == [turn["user"], turn["original_expected"]],
                f"Candidate transcript diverges at {name}:{n}",
            )
            selected[name][n] = turn
            setup = turn is prefix or (scope.get("through") is not None and n != scope["through"])
            info = {
                "case": name,
                "turn": n,
                "line": line,
                "setup": setup,
                "attempts": attempts(run, turn),
                "pages": len(turn.get("pages") or []),
                "seconds": turn.get("seconds"),
            }
            evidence.append(info)
            if not setup and n > 1:
                observed[(name, n)] = info
    return selected, observed, evidence, scope


def probes(case, current, previous, evaluate, order):
    """Unmodified 290 probe plus documented intent and patch-marker adaptation."""

    def grade(turn):
        result = evaluate(case, turn, previous)
        return {key: result[key] for key in ("mark", "assessment", "reasons", "goal_link")}

    original = grade(current)
    intent = {"update": "revise", "follow_up": "refine"}.get(current.get("intent"), current.get("intent"))
    adapted = dict(current, intent=intent)
    if current.get("cd") and (order.get("edits") or order.get("order") in {"literal", "connector_equivalent"}):
        # Preserve the old evaluator's explicit refusal to certify structured
        # patches on the strength of words alone. Do not modify the transcript.
        cd = current["cd"]
        adapted["cd"] = dict(cd, decision=dict(cd.get("decision") or {}, change={"structured": True}))
    return original, grade(adapted)


def comparison(previous, current, fixed):
    if previous is None:
        return "baseline_not_run"
    if current["state"] in {"environment_blocked", "not_run"}:
        return current["state"]
    if fixed:
        was = previous["calibrated"]["kind"] in OLD.EVIDENCE
        now = current["fixed145"]
    else:
        was = previous["original"]["assessment"] == "language_evidence"
        now = current.get("compatible290", {}).get("assessment") == "language_evidence"
    if now:
        return "retained" if was else "new_evidence"
    if current["state"] in {"invalid", "blocked", "conflict", "text_conflict"}:
        return "regressed" if was else "still_unresolved"
    return "insufficient"


def small_counts(rows):
    fixed = [r["candidate"] for r in rows if r["family"]]
    all_rows = [r["candidate"] for r in rows]
    return {
        "n": len(all_rows),
        "fixed_n": len(fixed),
        "submitted": sum("line" in c for c in all_rows),
        "fixed_submitted": sum("line" in c for c in fixed),
        "raw290": sum(c.get("raw290", {}).get("assessment") == "language_evidence" for c in all_rows),
        "compatible290": sum(c.get("compatible290", {}).get("assessment") == "language_evidence" for c in all_rows),
        "fixed145_language_signal": sum(c.get("language", {}).get("kind") in OLD.EVIDENCE for c in fixed),
        "fixed145_with_trace": sum(c["fixed145"] is True for c in fixed),
        "states": Counter(c["state"] for c in all_rows),
        "fixed_states": Counter(c["state"] for c in fixed),
        "effects": Counter(c.get("effect", {}).get("state", "not_run") for c in all_rows),
        "observed_deltas": Counter(
            c["ordered"]["observed_delta"] for c in all_rows if c.get("ordered", {}).get("observed_delta")
        ),
        "flags": Counter(reason for c in all_rows for reason in c["flags"]),
        "pairs": {
            tag: {
                "fixed145": Counter(r["pairs"][tag]["fixed145"] for r in rows if r["family"]),
                "language290": Counter(r["pairs"][tag]["language290"] for r in rows),
            }
            for tag in rows[0]["history"]
        },
    }


def score(frozen, run, out, lane, repeat, effects=None):
    cases, rows, meta = frozen_rows(frozen)
    transcripts, observed, log, scope = candidate_turns(run, cases, lane)
    effect_index = indexed(lines(effects)) if effects else {}
    require(effect_index.keys() <= observed.keys(), "Effect refers to an unobserved turn")
    evaluate = legacy_evaluator()
    first = {}
    for case, turns in transcripts.items():
        for n, t in sorted(turns.items()):
            if t.get("error") or OLD.service_code(t) not in (None, "context_needs_clarification"):
                first[case] = {"turn": n, "stage": "service_or_protocol", "code": OLD.service_code(t)}
                break
    for row in rows:
        name, n = row["case"], row["turn"]
        key = name, n
        info = observed.get(key)
        current = {"state": "not_run", "fixed145": None, "flags": ["not_run"]}
        if info:
            turn = transcripts[name][n]
            previous = transcripts[name].get(n - 1)
            if previous is None:
                current = {"state": "insufficient", "fixed145": None, "flags": ["missing_predecessor"]}
            else:
                proof = effect_index.get(key, turn.get("effect"))
                require(
                    key not in effect_index or not turn.get("effect"), "Duplicate independent effect and inline result"
                )
                root = effects.parent if key in effect_index else run
                current = assess(row, turn, previous, proof, root)
                raw, adapted = probes(cases[name], turn, previous, evaluate, current["ordered"])
                current.update(
                    raw290=raw,
                    compatible290=adapted,
                    intent=turn.get("intent"),
                    effective=turn.get("effective"),
                    reply=turn.get("language_reply"),
                )
                calls = [c for c in info["attempts"] if c.get("stage") == "context_decomposition"]
                if lane != "fixture" and (
                    not calls or calls[-1].get("status") != "succeeded" or any(c.get("issue") for c in calls)
                ):
                    current["flags"].append("cd_diagnostic_unverified")
                    current["fixed145"] = False if row["family"] else None
                    if current["state"] not in {"invalid", "blocked", "conflict", "environment_blocked"}:
                        current["state"] = "insufficient"
                if calls and calls[0].get("status") != "succeeded":
                    current["flags"].append("first_cd_attempt_failed")
            current["line"] = info["line"]
            if current["state"] in {"invalid", "blocked", "conflict", "text_conflict", "environment_blocked"} and (
                name not in first or n < first[name]["turn"]
            ):
                first[name] = {"turn": n, "stage": current["state"]}
        if name in first and first[name]["turn"] < n:
            current["upstream"] = first[name]
            current["flags"].append("earlier_issue_in_history")
        row["candidate"] = current
        row["pairs"] = {
            tag: {
                "language290": comparison(result, current, False),
                "fixed145": comparison(result, current, True) if row["family"] else None,
            }
            for tag, result in row["history"].items()
        }
    totals = small_counts(rows)
    summary = [
        "# 离线续接逐项复核",
        "",
        f"批次 {run.name}，轨道 {lane}，第 {repeat} 次。原 290 和固定 145 均保留未运行轮次。",
        f"已观察 {totals['submitted']}/290，固定子集已观察 {totals['fixed_submitted']}/145。",
        f"旧工具直接语言特征 {totals['raw290']}/290。意图别名和结构补丁标记适配后 {totals['compatible290']}/290。",
        f"固定 145 原文或控制信号 {totals['fixed145_language_signal']}，加做服务记录和有序清单检查后仍有 {totals['fixed145_with_trace']}。",
        "以上仅说明语言及控制状态证据。结构变化可能使旧探针失效，未核实的补丁与额外 145 条文本命中不计确认。",
        "按最强证据分列如下，身份顺序、领域计划、场景和回执不可相加称为执行成功。",
        "",
        "| 判定 | 固定 145 | 完整 290 |",
        "|---|---:|---:|",
        *[f"| {k} | {totals['fixed_states'][k]} | {v} |" for k, v in totals["states"].items()],
        "",
        (
            "每条过渡的原句、原标注、历史首批记录、候选信号与独立作用证据见 all290.jsonl。"
            "review_queue.jsonl 包含证据不足、未复核领域作用、历史异常和漏跑项。"
            "各配对只指对应信号的保持、增加或明确损失。新证据不等于已证实修复。"
        ),
        "",
    ]
    inputs = {
        str(path): sha(path)
        for path in (frozen / "manifest.json", run / "prompts.jsonl", run / "scope.json", effects)
        if path and path.is_file()
    }
    outputs = {
        "all290.jsonl": rows,
        "fixed145.jsonl": [r for r in rows if r["family"]],
        "review_queue.jsonl": [r for r in rows if r["candidate"]["flags"]],
        "attempts.jsonl": log,
        "first_issues.json": first,
        "summary.md": "\n".join(summary),
    }
    save(
        out,
        outputs,
        {
            "lane": lane,
            "repeat": repeat,
            "inputs": inputs,
            "source_sha256": meta["source_sha256"],
            "router": scope.get("router"),
            "model": scope.get("model"),
            "grades": totals,
        },
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    base = sub.add_parser("freeze", help="Validate archived evidence and create first-batch keyed manifests")
    base.add_argument("--archive", required=True, type=Path)
    base.add_argument("--baseline", required=True, type=Path)
    base.add_argument("--pause", type=Path)
    base.add_argument("--criteria", type=Path)
    candidate = sub.add_parser("score", help="Read a v3.1 prompts.jsonl without running inference")
    candidate.add_argument("--frozen", required=True, type=Path)
    candidate.add_argument("--run", required=True, type=Path)
    candidate.add_argument("--lane", required=True, choices=("continuous", "fixed-history", "fixture"))
    candidate.add_argument("--repeat", type=int, default=1)
    candidate.add_argument("--effects", type=Path)
    for tool in (base, candidate):
        tool.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    paths = {k: v.resolve() if isinstance(v, Path) else v for k, v in vars(args).items() if k != "command"}
    if args.command == "freeze":
        freeze(**paths)
    else:
        require(args.repeat >= 1, "Repetitions are numbered from 1")
        score(**paths)


if __name__ == "__main__":
    main()
