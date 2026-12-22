"""Grade recorded campaign matrices offline, without loading a Brain service or a model.

python scripts/fusion/grade_v3.py ROOT --suite 120 stable120R --suite zh zhStable \
    --suite en enStableR --suite 55 static55

ROOT may be the V2 baseline or the V3 campaign. Output defaults to ROOT/audit.
With --out DIR, give compare_v3.py --v2-dimensions DIR or --v3-dimensions DIR.
Existing statecheck.py projections in audit/TAG_effects.json enable spatial selectors.

Turn labels are anchored to the frozen user files. Router policy follows the manual
row assignments in tools/user_clauses.py. No historical model clause or predicted
route supplies a label. Split checks use independently marked action groups, with
explicit alternatives for coordinated actions. Context compares historical targets
to canonical operation IDs. Binding checks the committed patch, query result or
command roles. Skill compares plan semantics, independent of execution success.
Missing evidence and unsupported assertions stay ungraded.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
from collections import Counter, defaultdict
from pathlib import Path

if __package__:
    from . import compare_v3 as report
else:
    import compare_v3 as report


# The selectors below refer to specific spreadsheet row numbers. Refuse revised
# sheets, including a changed prompt or turn order, before applying these labels.
FROZEN = {
    "spec_120.json": "d74785815063bca315b47ed31010745e4cd5de11e0b1f1c3b7d91725424c2de3",
    "operation_matrix_zh.txt": "7e99e4e6954b28105801542e15b88330da2ecabb2da5dc92c51cc5a63bd09f08",
    "operation_matrix_en.txt": "608a46155e03cfa017884ef8eec6557649e1a1915e41bf6bbec8856eabaa6eab",
    "state_checks.txt": "a18f8fd9959dab6da3a2a6dcfc21409b2785047b50da63578ac8e02bebc12e2a",
    "matrix.json": "26c748bf6c338288912dd8f80de121107d17b5e23fd7abae73a9a98654ac37b4",
    "final/matrix.json": "6c4bdcb5fb8ad374cd83b28399231b4119eee4a77fbc57d087b47a1e9d6a75c8",
}
SOURCE = "grade_v3/1"
PRESETS_SHA256 = "8cd20830019f5361b8b3ae9aa97ba5643c18abcc9de9275fa421000363a7d45f"
EDIT = "scene_edit"
LAYOUT = "scene_layout"
NOUN = {"apple": "a", "banana": "b", "mug": "m", "basket": "k", "baseball": "f", "tray": "t"}


def frozen(inputs, filename):
    data = (inputs / filename).read_bytes()
    if hashlib.sha256(data).hexdigest() != FROZEN[filename]:
        raise ValueError(f"Unknown revision of {inputs / filename}. Review row labels before grading.")
    return data.decode("utf-8")


def load_labels(inputs, matrix):
    if matrix == "55":
        choices = {}
        for file in ("final/matrix.json", "matrix.json"):
            if (inputs / file).exists():
                choices[file] = {
                    i: {"instructions": line[2].splitlines(), "scene": line[3], "notes": line[4].splitlines()}
                    for i, line in enumerate(json.loads(frozen(inputs, file)), 2)
                }
        if not choices:
            raise ValueError("Missing frozen preset matrix")
        fixtures = sorted({case["scene"] for cases in choices.values() for case in cases.values()})
        if hashlib.sha256(b"".join((inputs / path).read_bytes() for path in fixtures)).hexdigest() != PRESETS_SHA256:
            raise ValueError("Preset scenes differ from the frozen object ID oracle")
        return choices
    if matrix == "120":
        file = "spec_120.json"
        cases = {r["row"]: r for r in json.loads(frozen(inputs, file))["rows"]}
        section = "120"
    elif matrix in ("zh", "en"):
        file = f"operation_matrix_{matrix}.txt"
        cases = {}
        for line in frozen(inputs, file).splitlines():
            number, text = line.split(" ", 1)
            cases[int(number)] = {"instructions": text.split(" / ")}
        section = "pair"
    else:
        raise ValueError(f"Unknown matrix {matrix}, use 120, zh, en or 55")
    for line in frozen(inputs, "state_checks.txt").split(f"[{section}]\n", 1)[1].split("[", 1)[0].splitlines():
        number, text = line.split(" ", 1)
        case = cases[int(number)]
        case["state"] = text.split(" | ")
        if len(case["state"]) != len(case["instructions"]):
            raise ValueError(f"Missing turn assertion for {matrix} row {number}")
    return {file: cases}


def select_sheet(choices, rows):
    """Only complete user sequences qualify, including unsubmitted turns in the manifest."""
    actual = defaultdict(list)
    for row in rows:
        m = re.fullmatch(r"excel-row-(\d+)", row["row"])
        if not m:
            raise ValueError(f"Not a matrix row: {row['row']}")
        n = int(m[1])
        if row["turn"] != len(actual[n]) + 1:
            raise ValueError(f"Duplicate or incomplete history at row {n}")
        actual[n].append(row["user"])
    for file, cases in choices.items():
        if all(i in cases and texts == cases[i]["instructions"] for i, texts in actual.items()):
            return file, cases
    raise ValueError("Manifest row or user history differs from the frozen matrix")


def action_groups(matrix, n, turn, text):
    """Allowed source segments, in order. Cuts reference the frozen user text.

    Most rows have one action. Qualifiers after a comma stay with their action.
    Multiple creation clauses may form a single simultaneous edit. Rows 93, 111
    and 112 permit a grouped edit per the minimum in state_checks.txt.
    """
    if matrix == "55":
        # Other preset turns have route labels but no split oracle.
        return [text.split("，")] if (n, turn) == (13, 1) else []
    if matrix == "120":
        parts = text.split("，")
        if n in (119, 120):
            return [parts[:2] + ["，".join(parts[2:])]]
        if n in (93, 111, 112):
            i = 0 if n == 111 else 1
            grouped = parts[:i] + ["，".join(parts[i : i + 2])] + parts[i + 2 :]
            return [grouped, parts]
        if n >= 92:
            return [parts]
        if (n, turn) in ((15, 2), (88, 2), (89, 2)) or (turn == 1 and n in (17, 18, 19, 30, 57, 77, 80, 87)):
            return [[text], parts]
    elif n >= 33:
        if matrix == "en" and n == 42:
            return [re.split(r" and |\. Then ", text)]
        return [text.split("，" if matrix == "zh" else ", ")]
    elif n == 7 and matrix == "zh":
        return [[text], text.split("，")]
    return [[text]]


def core(text):
    """Remove separators and leading sequence words only. Never drop content words."""
    trimmed = text.strip(" \n\t，,。.;；!?！？").casefold()
    return re.sub(r"^(?:先|再|最后|然后|接着|(?:and )?(?:first|then|finally) |and )", "", trimmed).strip()


def split_score(row, groups, proof):
    if not groups:
        return None, None
    proof["requires_multiple_steps"] = min(map(len, groups)) > 1
    proof["allowed_source_groups"] = groups
    ctx = row["context"]
    steps = ctx["source_steps"]
    if ctx["prepared"] or ctx["reused"] or ctx["change"] or not steps:
        proof["split_skip"] = "no_fresh_source_steps"
        return None, None
    observed = []
    for step in steps:
        if step.get("origin", "current") != "current":
            proof["split_skip"] = "other_source"
            return None, None
        start, stop = step.get("source_span") or (step.get("start"), step.get("end"))
        text = step.get("source_text", step.get("instruction"))
        if (
            not text
            or type(start) is not int
            or type(stop) is not int
            or not 0 <= start < stop <= len(row["user"])
            or row["user"][start:stop] != text
        ):
            proof["split_skip"] = "no_verbatim_user_span"
            return None, None
        if observed and start < observed[-1][1]:
            proof["split_error"] = "overlapping_source_spans"
            return False, None
        observed.append((start, stop, text))
    proof["observed_source_groups"] = [t for _, _, t in observed]
    match = next((g for g in groups if [core(t) for t in g] == [core(t) for _, _, t in observed]), None)
    return bool(match), match


def routes(matrix, n, turn, case, parts):
    if matrix == "55":
        return case["notes"][turn - 1].split("|")[1].split("+")
    result = [EDIT] * len(parts)
    if matrix == "120":
        layout_last = {16, *range(20, 29), 31, 73, 75, 115, 119, 120}
        if (turn == len(case["instructions"]) and n in layout_last) or (n, turn) == (91, 2):
            result[-1] = LAYOUT
        if n in (107, 108, 109, 121):
            result = [EDIT, LAYOUT, EDIT]
    elif n == 38:
        result = [EDIT, LAYOUT, EDIT]
    elif n in (8, 9, 10) and turn == 2:
        result[-1] = LAYOUT
    return result


# Existing target(s) of the last turn. Adds, ambiguous choices and compound
# intra-turn edits are excluded. Additional middle-turn selectors follow.
TARGETS_120 = {
    "a": (
        2,
        5,
        6,
        7,
        13,
        16,
        20,
        22,
        23,
        24,
        26,
        27,
        28,
        39,
        41,
        42,
        43,
        45,
        52,
        54,
        55,
        57,
        59,
        60,
        61,
        62,
        63,
        65,
        66,
        71,
        72,
        73,
        75,
        76,
        77,
        78,
    ),
    "b": (3, 9, 37, 44, 53, 67, 68, 82, 84),
    "m": (4, 8, 38, 69, 83),
    "f": (10, 12),
    "k": (70,),
    "t": (50, 51, 56, 58, 64),
    "*": (21, 25, 46, 47, 74),
    "green": (40,),
    "red": (48, 49),
    "others": (79, 80, 81),
    "left": (85,),
    "right": (86,),
    "front": (87,),
    "nearest": (88,),
    "farthest": (89,),
}
TARGETS_PAIR = {
    "a": (2, 3, 4, 8, 9, 10, 14, 15, 16, 17, 21, 23, 24, 26, 27),
    "t": (19,),
    "b": (20, 22, 25, 29),
    "red": (18,),
    "others": (28,),
    "left": (30,),
    "nearest": (31,),
    "farthest": (32,),
}
MIDDLE_120 = {(51, 2): "t", (58, 2): "t", (79, 2): "left", (80, 2): "red", (81, 2): "left", (91, 2): "a"}


def selection(matrix, n, turn, final):
    large = matrix == "120"
    if not final:
        key = (MIDDLE_120 if large else {(28, 2): "left"}).get((n, turn))
        return key, large and (n, turn) == (91, 2)
    table = TARGETS_120 if large else TARGETS_PAIR
    key = next((k for k, rows in table.items() if n in rows), None)
    context = n in {21, 25, 47, 51, 58, *range(62, 85)} if large else 24 <= n <= 29
    return key, context


def objects(folder, filename):
    return report.index(report.read(folder / filename).get("objects", []), lambda o: o["object_id_in_scene"], filename)


def prop(obj, kind):
    return next((c.get("properties") or {} for c in obj["components"] if c["component_type"] == kind), {})


def noun(obj):
    return NOUN.get((prop(obj, "Semantic").get("semantic_name") or "").lower())


def committed(folder):
    result = report.read(folder / "task_result.json")
    receipts = result.get("commitReceipts") or []
    sid = report.read(folder / "scene_identity.json")
    if not sid.get("sceneDigest") or not receipts or result.get("outcome") != "scene_updated":
        return False
    if any(r.get("status") != "committed" or not r.get("transactionID") for r in receipts):
        return False
    if len({r["transactionID"] for r in receipts}) != len(receipts):
        return False
    if report.read(folder / "before_scene_identity.json") == sid:
        return False
    return all(receipts[-1].get(k) == sid.get(k) for k in ("scene_id", "scene_version", "sceneDigest"))


def prior_targets(folder, previous, expected_state, projection, selector, follow, proof):
    """Validate history first. An observed wrong setup must not become the next turn's gold."""
    before = report.read(folder / "before_scene_identity.json")
    prior = folder.parent / f"{previous['turn']:04d}"
    if not committed(prior) or report.read(prior / "scene_identity.json") != before:
        proof["target_skip"] = "previous_commit_unverified"
        return None
    proof["prior_task"] = previous["task"]
    proof["prior_digest"] = before["sceneDigest"]
    objects_now = objects(folder, "before_scene.json")
    if not objects_now or objects(prior, "scene.json") != objects_now:
        proof["target_skip"] = "prior_snapshot_mismatch"
        return None
    present = {k: noun(v) for k, v in objects_now.items() if noun(v)}
    if Counter(present.values()) != Counter(expected_state.split()[0].strip("-")):
        proof["target_skip"] = "unexpected_prior_inventory"
        return None
    if projection:
        if projection.get("taskID") is None or not projection.get("after"):
            proof["target_skip"] = "incomplete_prior_projection"
            return None
        if (
            projection.get("taskID") != previous["task"]
            or projection.get("expected") != expected_state
            or projection.get("after") != before
            or (projection.get("directory") and not projection["directory"].endswith(previous["folder"]))
        ):
            raise ValueError(f"Stale effect projection at {prior}")
        if projection.get("ok") is not True:
            proof["target_skip"] = "prior_effect_failed"
            return None
        proof["prior_effect"] = expected_state
    apples = {i for i, k in present.items() if k == "a"}
    if selector == "*" or selector in NOUN.values():
        wanted = {i for i, k in present.items() if selector in (k, "*")}
    elif selector == "others":
        wanted = apples
    else:
        actual = {x["id"]: x for x in projection.get("actual", [])}
        if not actual or {k: x["name"] for k, x in actual.items()} != present:
            proof["target_skip"] = "missing_prior_geometry_or_color"
            return None
        if selector in ("red", "green"):
            wanted = {k for k in apples if actual[k].get("instance_color") == selector}
        else:
            axis = int(selector == "front")
            values = {k: actual[k]["center"][axis] for k in apples}
            if selector in ("nearest", "farthest"):
                anchor = next(k for k in present if present[k] == "k")
                values = {k: math.dist(actual[k]["center"], actual[anchor]["center"]) for k in apples}
            proof["selector_values"] = values
            extreme = (min if selector in ("left", "nearest") else max)(values.values())
            wanted = {k for k, v in values.items() if abs(v - extreme) <= 1e-6}
            if len(wanted) != 1:
                proof["target_skip"] = "tied_selector"
                return None
    if follow:
        old = objects(prior, "before_scene.json")
        if not (prior / "before_scene.json").is_file():
            proof["target_skip"] = "missing_history_snapshot"
            return None
        changed = {k for k in present if old.get(k) != objects_now[k]}
        proof["history_changed_ids"] = sorted(changed)
        if selector == "others":
            if not projection:
                proof["target_skip"] = "missing_exclusion_prerequisite"
                return None
            wanted -= changed
        elif not wanted <= changed:
            proof["target_skip"] = "historical_target_not_affected"
            return None
    if not wanted:
        proof["target_skip"] = "empty_selection"
        return None
    return wanted


def canonical_ids(payload, apple_ids, proof):
    """Read only the operation's target. An anchor mentioned in the same edit is not its target."""
    edit = payload.get("scene_edit") or {}
    entities = {x["entity_id"]: x for x in edit.get("entities") or []}
    targets = [entities.get(op.get("target")) for op in edit.get("operations") or []]
    if not targets:
        targets = (payload.get("arrangement_spec") or {}).get("members") or []
    if not targets or not all(targets):
        return None
    resolved = set()
    for entity in targets:
        included = set(entity.get("scene_object_ids") or [])
        excluded = set(entity.get("exclude_scene_object_ids") or [])
        if excluded and not included:
            if entity.get("semantic_name") != "apple" or not excluded <= apple_ids:
                return None
            included = apple_ids - excluded
            if len(included) > 1 and entity.get("quantity_mode") != "all":
                return None
        if not included:
            return None
        resolved.update(included - excluded)
    proof["canonical_target_ids"] = sorted(resolved)
    return resolved


def patch_score(folder, wanted, proof, replace=False):
    patch = report.read(folder / "artifacts/scene_patch.json")
    base = report.read(folder / "before_scene_identity.json")
    if not committed(folder) or not patch.get("operations") or not base.get("sceneDigest"):
        proof["binding_skip"] = "missing_committed_patch"
        return None
    if patch.get("scene_id") != base["scene_id"] or patch.get("base_scene_version") != base["scene_version"]:
        proof["binding_skip"] = "patch_does_not_span_turn"
        return None
    old = objects(folder, "before_scene.json")
    now = objects(folder, "scene.json")
    if not now or not wanted <= old.keys():
        proof["binding_skip"] = "missing_target_snapshot"
        return None
    touched = {op.get("object_id_in_scene") for op in patch["operations"]}
    if None in touched:
        proof["binding_skip"] = "missing_patch_id"
        return None
    proof["patch_target_ids"] = sorted(touched)
    proof["other_changes"] = sorted(i for i in old if i not in wanted and old[i] != now.get(i))
    if replace:
        return touched & old.keys() == wanted and not proof["other_changes"] and old.keys() - now.keys() == wanted
    return touched == wanted and not proof["other_changes"] and not now.keys() - old.keys()


# Explicit query and edit targets from the independent presetcheck.py oracle.
# The saved replies, estimated counts and whole-turn verdicts never supply IDs.
QUERY_IDS = {
    (7, 1): [7],
    (11, 3): [7],
    (14, 1): [7, 8],
    (15, 2): [7],
    (18, 1): [9],
    (20, 2): [9],
    (21, 1): [8],
    (21, 4): [8],
    (24, 1): [7, 8],
    (26, 3): [9],
    (29, 1): [10, 15],
    (30, 2): [15],
    (31, 1): [10],
    (32, 1): [9],
    (34, 2): [8],
    (37, 1): [34, 35, 36],
    (39, 1): [38],
    (39, 3): [38],
    (40, 1): [37],
    (40, 2): [37, 38],
    (41, 1): [34],
    (41, 4): [35],
    (43, 1): [7],
    (44, 2): [9],
    (45, 1): [7, 8],
    (45, 3): [7, 8],
    (46, 1): [10],
    (46, 4): [10],
    (50, 1): [7, 8],
    (51, 3): [10],
    (52, 1): [72, 73, 74, 75],
    (54, 1): [81],
    (54, 3): [81],
    (55, 3): [78, 79],
    (56, 1): [65, 66, 67, 68, 69, 70],
    (56, 3): [63],
    (56, 4): [82, 83],
}
EDIT_IDS = {
    (11, 1): [7],
    (11, 2): [7],
    (11, 4): [7],
    (14, 3): [9],
    (15, 1): [8],
    (21, 2): [8],
    (21, 3): [7],
    (24, 2): [8],
    (26, 1): [9],
    (26, 2): [11],
    (26, 4): [9],
    (30, 1): [15],
    (39, 2): [38],
    (41, 2): [34],
    (41, 3): [36],
    (44, 1): [9],
    (44, 3): [9],
    (45, 2): [7, 8],
    (46, 2): [10],
    (46, 3): [11],
    (50, 2): [7],
    (51, 1): [10],
    (51, 2): [10],
    (51, 4): [11],
    (54, 2): [81],
}
PICK = {
    (8, 1): 7,
    (10, 2): 7,
    (22, 1): 7,
    (24, 3): 8,
    (25, 2): 7,
    (29, 2): 10,
    (31, 2): 10,
    (31, 3): 15,
    (38, 1): 38,
    (40, 3): 37,
    (47, 1): 11,
    (49, 2): 9,
    (50, 3): 7,
}
# Match the frozen campaign's explicit left/right arm convention.
ARMS = {
    (23, 1): {7: "arm1", 8: "arm2"},
    (24, 3): {8: "arm2"},
    (25, 2): {7: "arm1"},
    (28, 1): {15: "arm1", 10: "arm2"},
    (31, 2): {10: "arm1"},
    (31, 3): {15: "arm2"},
    (47, 1): {11: "arm2"},
    (48, 1): {7: "arm1", 8: "arm2"},
    (50, 3): {7: "arm1"},
}
P, Z = "PickUp", "PlaceOn"


def extreme_pair(before, kind, *, right=False):
    """Preset pairs have a wide gap. Leave close or tied placements unjudged."""
    items = [(prop(o, "Transform").get("position"), i) for i, o in before.items() if noun(o) == kind]
    if len(items) != 2 or not all(p for p, _ in items) or abs(items[0][0][0] - items[1][0][0]) < 0.02:
        return None
    return (max if right else min)(items, key=lambda pair: pair[0][0])[1]


def plan_options(key, before, history, folder):
    """Return allowed action sequences, or no assertion if prerequisites are unclear."""
    n, t = key

    def executed(turn, action, target):
        previous = history.get((n, turn)) or {}
        if previous.get("outcome") == "plan_ready" and previous.get("executed") is False:
            return False
        if (
            previous.get("executed") is True
            and previous.get("verified_runs")
            and previous.get("outcome") == "scene_updated"
        ):
            prior = report.read(folder.parent / f"{turn:04d}" / "task_result.json")
            commands = (prior.get("plan") or {}).get("commands") or []
            operations = [(c.get("skill_name"), (c.get("parameters") or {}).get("target")) for c in commands]
            if action == P:
                # A verified grasp of another object or a subsequent release
                # cannot justify omitting the requested pickup.
                return True if [op for op in operations if op[0] != "retreat"] == [(P, target)] else None
            if (action, target) in operations and ("Close", target) not in operations:
                return True
        return None

    if key in PICK:
        return [[(P, PICK[key])]]
    if key in ARMS:
        a, b = ARMS[key]
        return [[(P, a), (P, b)], [(P, b), (P, a)]]
    if key in ((20, 1), (33, 1), (34, 1), (35, 1), (36, 1)):
        return [[("Open", 8 if n == 34 else 9)]]
    if key in ((19, 3), (20, 3), (34, 3), (35, 3), (36, 4)):
        return [[("Close", 8 if n == 34 else 9)]]
    if key in ((17, 1), (19, 1)):
        return [[("Open", 9), (P, 7), (Z, 9)]]
    if key == (15, 3):
        return [[(P, 7), (Z, 12)]]
    if key in ((16, 3), (16, 4)):
        # Use the selection scene even if execution has since moved the apple.
        source = extreme_pair(objects(folder.parent / "0003", "before_scene.json"), "a")
        if source is not None and source in before:
            return [[(P, source), (Z, 12 if t == 3 else 13)]]
    if key in ((12, 1), (14, 2)):
        return [[(P, a), (Z, 13), (P, b), (Z, 13)] for a, b in ((7, 8), (8, 7))]
    if key in ((19, 2), (35, 2), (36, 3)):
        opened = executed(1, "Open", 9)
        if opened is not None:
            return [[*([("Open", 9)] if not opened else []), (P, 8 if n == 19 else 10), (Z, 9)]]
    if key in ((10, 3), (25, 3), (49, 3)):
        source = 9 if n == 49 else 7
        held = executed(t - 1, P, source)
        target = [i for i, obj in before.items() if noun(obj) == ("k" if n == 10 else "t")]
        if len(target) == 1 and held is not None:
            return [[*([] if held else [(P, source)]), (Z, target[0])]]
    if key in ((27, 1), (29, 3), (30, 3), (31, 4)):
        held = {10: executed(2, P, 10) if n in (29, 31) else False, 15: executed(3, P, 15) if n == 31 else False}
        if None not in held.values():
            picks = [(P, i) for i in held if not held[i]]
            orders = [picks, picks[::-1]] if len(picks) > 1 else [picks]
            return [order + [("Pour", 15)] for order in orders]
    return []


def plan_score(folder, key, before, history, grade):
    proof = grade["evidence"]
    allowed = plan_options(key, before, history, folder)
    if not allowed:
        proof["skill_skip"] = "no_complete_plan_oracle_or_unverified_history"
        return
    proof["allowed_actions"] = allowed
    result = report.read(folder / "task_result.json")
    plan = result.get("plan") or {}
    artifact = report.read(folder / "artifacts/commands.json")
    commands = plan.get("commands")
    if not commands or not all(obj in before for _, obj in allowed[0]):
        proof["skill_skip"] = "missing_plan_or_target"
        return
    if artifact and artifact.get("commands") != commands:
        proof["skill_skip"] = "conflicting_command_evidence"
        return
    identity = report.read(folder / "before_scene_identity.json")
    if (
        not identity
        or not plan.get("scene_digest")
        or (plan.get("request_id") and result.get("request_id") and plan["request_id"] != result["request_id"])
        or any(
            plan.get(k) != identity.get("sceneDigest" if k == "scene_digest" else k)
            for k in ("scene_id", "scene_version", "scene_digest")
        )
    ):
        proof["skill_skip"] = "plan_scene_not_verified"
        return
    actions, arms, picked = [], {}, {}
    placed_by = {}
    pour_sources = []
    for command in commands:
        name = command.get("skill_name")
        params = command.get("parameters") or {}
        if name == "retreat" or (name == "move_to" and params.get("target") == "home"):
            continue
        # The cooperative pour recipe can explicitly return the two vessels
        # to their pickup sites. Require the actual pickup link, arm and ID.
        ref = params.get("return_to_pickup")
        if name == Z and pour_sources and ref in picked and picked[ref] == (params.get("target"), command.get("arm")):
            proof.setdefault("returned_to_pickup", []).append(picked.pop(ref)[0])
            continue
        for kind in (P, Z) if name == "PickAndPlace" else (name,):
            args = params.get(kind, {}) if name == "PickAndPlace" else params
            obj = args.get("target")
            actions.append((kind, obj))
            if kind == P:
                arms[obj] = command.get("arm")
                if command.get("command_id") is not None:
                    picked[command["command_id"]] = obj, command.get("arm")
            if kind == "Pour":
                pour_sources.append(args.get("source"))
            if kind == Z:
                placed_by[obj] = command.get("arm")
    proof.update(actions=actions, arms=arms, expected_arms=ARMS.get(key, {}), pour_sources=pour_sources)
    pour_ok = pour_sources == ([10] if ("Pour", 15) in allowed[0] else [])
    grade["binding"] = set(actions) == set(allowed[0]) and set(pour_sources) == (
        {10} if ("Pour", 15) in allowed[0] else set()
    )
    arm_ok = all(arms.get(k) == v for k, v in ARMS.get(key, {}).items())
    if key in ((10, 3), (25, 3), (49, 3)) and allowed[0][0][0] == Z:
        prior = report.read(folder.parent / "0002/task_result.json")
        held_by = next(c.get("arm") for c in prior["plan"]["commands"] if c["skill_name"] == P)
        proof.update(held_by=held_by, placed_by=placed_by)
        if not held_by:
            proof["skill_skip"] = "unverified_holding_arm"
            return
        arm_ok = placed_by.get(allowed[0][0][1]) == held_by
    grade["skill"] = actions in allowed and pour_ok and arm_ok


def preset_score(root, folder, case, key, history, grade):
    proof = grade["evidence"]
    saved = objects(folder.parent.parent, "original_scene.json")
    fixture = objects(root / "inputs", case["scene"])
    if not fixture or saved != fixture:
        proof["preset_skip"] = "unverified_initial_fixture"
        return
    before = objects(folder, "before_scene.json")
    if key in QUERY_IDS:
        wanted = set(QUERY_IDS[key])
        query = report.read(folder / "artifacts/query_result.json")
        proof.update(target_ids=sorted(wanted), selector="preset_query_ids")
        if not wanted <= before.keys() or not isinstance(query.get("object_ids"), list):
            proof["binding_skip"] = "missing_query_result_or_target"
            return
        actual = set(query["object_ids"] or [])
        if query.get("reference_object_id") is not None:
            actual.add(query["reference_object_id"])
        proof["query_ids"] = sorted(actual)
        grade["binding"] = actual == wanted
    elif (
        key in EDIT_IDS or key in ((4, 2), (5, 2), (6, 2), (6, 4), (9, 2)) or (key == (55, 2) and "前" in grade["user"])
    ):
        ids = EDIT_IDS.get(key, [79])
        if key in ((4, 2), (9, 2)):
            selected = extreme_pair(before, "f" if key[0] == 4 else "a", right=key[0] == 9)
            if selected is None:
                proof["binding_skip"] = "missing_spatial_pair"
                return
            ids = [selected]
        if key in ((5, 2), (6, 2), (6, 4)):
            role = {(5, 2): "a", (6, 2): "t", (6, 4): "b"}[key]
            ids = sorted(i for i, obj in before.items() if noun(obj) == role)
            if len(ids) != (4 if key[0] == 5 else 1):
                proof["binding_skip"] = "unexpected_prior_inventory"
                return
        proof.update(target_ids=ids, selector="preset_edit_ids")
        grade["binding"] = patch_score(folder, set(ids), proof, replace=key == (6, 4))
        if key in ((5, 2), (6, 2), (11, 2)):
            previous = folder.parent / "0001"
            proof["history_dependent"] = True
            if (
                committed(previous)
                and report.read(previous / "scene_identity.json") == report.read(folder / "before_scene_identity.json")
                and all(before.get(i) != objects(previous, "before_scene.json").get(i) for i in ids)
            ):
                actual = canonical_ids(report.read(folder / "canonical_payload.json"), set(), proof)
                if actual is not None:
                    grade["context"] = actual == set(ids)
            if grade["context"] is None:
                proof["context_skip"] = "unverified_history_or_canonical_ids"
    elif grade["expected_routes"] == ["robot_task"]:
        plan_score(folder, key, before, history, grade)


def state_score(root, folder, matrix, key, case, history, projections, grade):
    n, turn = key
    proof = grade["evidence"]
    expected = case["state"][turn - 1]
    proof["state_assertion"] = expected
    if turn == len(case["instructions"]) and case.get("expected"):
        proof["case_assertion"] = case["expected"]
    selector, follow = selection(matrix, n, turn, turn == len(case["instructions"]))
    if not selector:
        return
    proof["selector"] = selector
    proof["history_dependent"] = follow
    previous = history[n, turn - 1]
    if (
        previous["task"] is None
        or previous["session"] != grade["session"]
        or (root / previous["folder"]).parent != folder.parent
    ):
        proof["target_skip"] = "unavailable_previous_turn"
        return
    projection = projections.get(f"{n}.{turn - 1}") or {}
    wanted = prior_targets(folder, previous, case["state"][turn - 2], projection, selector, follow, proof)
    if not wanted:
        return
    proof["target_ids"] = sorted(wanted)
    replace = n in (59, 60, 61) if matrix == "120" else n == 23
    grade["binding"] = patch_score(folder, wanted, proof, replace=replace)
    if follow:
        family = {k for k, o in objects(folder, "before_scene.json").items() if noun(o) == "a"}
        actual = canonical_ids(report.read(folder / "canonical_payload.json"), family, proof)
        if actual is None:
            proof["context_skip"] = "no_explicit_canonical_target_ids"
        else:
            grade["context"] = actual == wanted


def grade_suite(root, matrix, tag):
    rows = report.load_suite(root, tag, with_grades=False)
    file, cases = select_sheet(load_labels(root / "inputs", matrix), rows)
    projections = report.read(root / "audit" / f"{tag}_effects.json")
    history = {}
    grades = []
    for row in rows:
        n, t = int(row["row"].split("-")[-1]), row["turn"]
        case = cases[n]
        if row["scene"] != case.get("scene"):
            raise ValueError(f"Unexpected scene at {tag} {n}.{t}")
        history[n, t] = row
        if row["task"] is None or not row["session"]:
            continue
        proof = {"oracle": file, "oracle_sha256": FROZEN[file]}
        grade = {k: row[k] for k in ("task", "session", "row", "turn", "user", "folder")}
        grade.update(source=f"{SOURCE}/{matrix}", evidence=proof, **dict.fromkeys(report.DIMENSIONS))
        groups = action_groups(matrix, n, t, row["user"])
        grade["split"], match = split_score(row, groups, proof)
        labels = routes(matrix, n, t, case, match or (groups[0] if groups else []))
        if row["expected_routes"] and row["expected_routes"] != labels:
            raise ValueError(f"Conflicting route assertions at {tag} {n}.{t}")
        grade["expected_routes"] = labels
        folder = root / row["folder"]
        if matrix == "55":
            proof["object_oracle"] = "tools/presetcheck.py"
            proof["preset_assertion"] = case["notes"][t - 1]
            preset_score(root, folder, case, (n, t), history, grade)
        else:
            proof.update(route_oracle="tools/user_clauses.py", state_oracle="state_checks.txt")
            minimum = re.search(r"\bsteps:(\d+)", case["state"][t - 1])
            if minimum and min(map(len, groups)) != int(minimum[1]):
                raise ValueError(f"Action boundary oracle conflicts with state_checks for {tag} {n}.{t}")
            state_score(root, folder, matrix, (n, t), case, history, projections, grade)
        grades.append(grade)
    return grades


def save_grades(root, matrix, tag, out=None):
    grades = grade_suite(root, matrix, tag)
    path = (out or root / "audit") / f"{report.name(tag)}_dimensions.json"
    if path.exists() and any(record.get("source") != f"{SOURCE}/{matrix}" for record in report.read(path)):
        raise ValueError(f"Existing independent grades at {path}, select another --out directory")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(grades, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    return path, grades


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("root", type=Path)
    parser.add_argument("--suite", action="append", nargs=2, required=True, metavar=("MATRIX", "TAG"))
    parser.add_argument("--out", type=Path, help="Override output directory (default ROOT/audit)")
    args = parser.parse_args()
    for matrix, tag in args.suite:
        path, grades = save_grades(args.root.resolve(), matrix, tag, args.out)
        print(
            path, len(grades), *(f"{k}={report.fraction(report.rate(g[k] for g in grades))}" for k in report.DIMENSIONS)
        )


if __name__ == "__main__":
    main()
