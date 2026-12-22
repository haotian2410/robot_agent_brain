"""Offline provenance check. Never use the instruction to guess the expected objects.

Compare declared facts with the persisted payload. --steps uses the service
request and model invocation IDs, including intermediate edits and layouts.
A generated group size, an implicit class and a positive instance selection
have different meanings. An alias change is a review item, not a failed task.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

from robot_agent_brain.scene.colors import ColorResolver


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def compare(raw, persisted):
    """Return the differences and denominator for each disjoint check."""
    route = raw["turn_kind"]
    if persisted.get("turn_kind") != route:
        return {"route": 1}, [{"field": "route", "wire": route, "stored": persisted.get("turn_kind")}]
    left = raw if route == "robot_task" else raw.get(route) or {}
    right = persisted.get("task_intent" if route == "robot_task" else route) or {}
    index = {e["entity_id"]: e for e in right.get("entities", ())}
    stats = Counter(route=1)
    changes = []
    implicit = set(raw.get("implicit_quantities", []))

    def check(key, role, a, b):
        stats[key] += 1
        if a != b:
            changes.append({"field": key, "role": role, "wire": a, "stored": b})

    for role in left.get("entities", ()):
        owner = role["entity_id"]
        check("role", owner, True, owner in index)
        if owner not in index:
            continue
        have = index[owner]
        if role.get("semantic_name"):
            # Identity normalization can be legitimate. Surface it separately
            # so a reviewer can check the OLS alias or focused role.
            semantic = have.get("semantic_name") or have.get("aliases") or ""
            check("name", owner, role["semantic_name"], semantic)
        if owner not in implicit:
            if role.get("all_available"):
                check("all", owner, True, have.get("all_available"))
            elif role.get("count") is not None:
                check("count", owner, [role["count"], False], [have.get("count"), bool(have.get("all_available"))])
        for key in ("color", "scene_object_ids", "exclude_scene_object_ids"):
            value = role.get(key)
            if value:
                actual = have.get(key)
                if key == "color" and actual and actual != value:
                    try:
                        if ColorResolver.resolve(value) == ColorResolver.resolve(actual):
                            stats["same_colour_different_spelling"] += 1
                            actual = value
                    except ValueError:
                        pass
                if key == "exclude_scene_object_ids":
                    # A recorded complement can add further IDs to exclude.
                    actual = sorted(set(actual or []) & set(value))
                    value = sorted(value)
                check(key, owner, value, actual)
    attrs = ("target", "source", "destination", "replacement_entity")
    if left.get("operations"):
        def signatures(ops):
            return [[op.get("operation", op.get("task_type")), *(op.get(k) for k in attrs)] for op in ops]
        check("ordered_actions", None, signatures(left["operations"]), signatures(right.get("operations", [])))
    return dict(stats), changes


def run(root, suites):
    links = {str(r["task"]): r for suite in suites for r in read(root / "audit" / f"{suite}_evidence.json")
             if r.get("task") is not None}
    calls = defaultdict(list)
    skipped = Counter()
    stats, diff = Counter(), Counter()
    examples = []
    for file in (root / "diagnostics/task_understanding").glob("*.json"):
        step = read(file)
        tid = str(step.get("task_id"))
        if tid not in links or step["call"]["status"] != "succeeded":
            continue
        value = step.get("expanded") or {}
        if value.get("status") != "accepted" or value.get("turn_kind") not in (
                "robot_task", "scene_query", "scene_edit"):
            continue
        calls[tid].append((file, value))
    for tid, row in links.items():
        if len(calls[tid]) != 1:
            skipped["multi_u" if calls[tid] else "no_accepted_role_envelope"] += 1
            continue
        path = root / row["folder"] / "canonical_payload.json"
        if not path.is_file() or not (payload := read(path)) or payload.get("status") != "accepted":
            skipped["no_accepted_record"] += 1
            continue
        file, value = calls[tid][0]
        subtotal, deltas = compare(value, payload)
        stats.update(subtotal)
        if deltas:
            diff.update(d["field"] for d in deltas)
            examples.append({"task": tid, "suite": row["suite"], "deltas": deltas,
                             "call": str(file.relative_to(root)), "canonical": str(path.relative_to(root))})
    return dict(tasks=len(links), checked=stats, differences=diff, skipped=skipped, review=examples)


def compare_layout(raw, stored):
    """Follow declared fields only. Defaults and implicit members are not predictions."""
    left = raw["arrangement_spec"]
    right = stored.get("arrangement_spec") or {}
    stats, diff = Counter(), []
    for field in ("turn_kind", "operation", "basis", "pattern.kind", "pattern.axis",
                  "items.requested_count", "items.count_mode", "items.category",
                  "items.min_count", "items.max_count", "items.min_distinct"):
        a, b = (raw, stored) if field == "turn_kind" else (left, right)
        for key in field.split("."):
            a, b = (a or {}).get(key), (b or {}).get(key)
        if a is None:
            continue
        label = "route" if field == "turn_kind" else "layout." + field
        stats[label] += 1
        if a != b:
            diff.append(dict(field=label, wire=a, stored=b))
    return dict(stats), diff


def steps(root, suites):
    """Never join on text or response ordering, or substitute another round."""
    tasks = {}
    for suite in suites:
        for row in read(root / "audit" / f"{suite}_evidence.json"):
            if row["task"] is not None:
                key = str(row["task"])
                if key in tasks:
                    raise ValueError("duplicate task " + key)
                tasks[key] = row
    checks, differences, skipped, review = Counter(), Counter(), Counter(), []
    calls = defaultdict(list)
    for file in sorted((root / "diagnostics/task_understanding").glob("*.json")):
        data = read(file)
        tid = str(data.get("task_id"))
        if tid not in tasks:
            continue
        expanded = data.get("expanded") or {}
        if data["call"].get("status") != "succeeded" or expanded.get("status") != "accepted":
            skipped["not_accepted"] += 1
        elif expanded.get("turn_kind") not in ("scene_edit", "scene_query", "robot_task", "scene_layout"):
            skipped["non_role"] += 1
        else:
            calls[tid, data.get("turn")].append((file, data["call"].get("request_id"), expanded))
    for (tid, request), items in calls.items():
        row = tasks[tid]
        session = row["session"]
        if not all(isinstance(i, str) and i and i not in {".",".."} and Path(i).name == i
                   for i in (session, request)):
            skipped["missing_request"] += len(items)
            continue
        parent = root / "runtime/tasks" / session / request / "debug"
        path = parent / "brain_turn.json"
        calls_path = parent / "model_calls.json"
        if not path.is_file() or not calls_path.is_file():
            skipped["missing_debug_pair"] += len(items)
            continue
        refs = {q["request_id"] for q in read(calls_path)
                if q.get("request_id") and q.get("stage") == "task_understanding"}
        paired = [item for item in items if item[1] in refs]
        skipped["unmatched_request"] += len(items) - len(paired)
        if len(paired) != 1:
            skipped["multiple_u_for_one_payload"] += len(paired)
            continue
        saved = read(path)
        if not saved or saved.get("status") != "accepted":
            skipped["no_accepted_record"] += 1
            continue
        source, invocation, expanded = paired[0]
        comparator = compare_layout if expanded["turn_kind"] == "scene_layout" else compare
        stats, changes = comparator(expanded, saved)
        checks.update(stats)
        if changes:
            differences.update(d["field"] for d in changes)
            review.append(dict(task=tid, suite=row["suite"], request=request, invocation=invocation,
                               deltas=changes, call=str(source.relative_to(root)),
                               canonical=str(path.relative_to(root))))
    return dict(tasks=len(tasks), checked=checks, differences=differences, skipped=skipped, review=review)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    cli.add_argument("label")
    cli.add_argument("suites", nargs="+")
    cli.add_argument("--steps", action="store_true")
    args = cli.parse_args()
    result = (steps if args.steps else run)(args.root, args.suites)
    target = args.root / "audit" / f"roles-{args.label}.json"
    target.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print({k: v for k,v in result.items() if k != "review"})
