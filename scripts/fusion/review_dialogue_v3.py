r"""Offline second reading of frozen dialogue_v3.py traces, with no simulator imports.

    python scripts/fusion/review_dialogue_v3.py "$V"/v{08,10}Dialogues \
        --source "$V/inputs/semantic_204.json" --baseline "$V2/dialogueCore148" \
        --out "$V/dialogue_dev/review/first"

The paired slice is defined by the input alone. Both sides use the same
observable language constraints. The additional V3 trace checks cannot turn
an uncommitted model proposal into an observed revision. No image, U, binding
or execution evidence exists in this experiment. Never write to a run folder.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import Counter
from pathlib import Path
from typing import NamedTuple


class Reading(NamedTuple):
    kind: str
    reason: str


EVIDENCE = {"text_evidence", "control_evidence"}
CONFLICT = {"wrong_edit", "lost_reference", "trace_conflict"}
CONTINUITY = re.compile(r"continuity-(?:EN-)?([BCD])\d+$")


def paired_family(name, label):
    """Freeze the comparison denominator even when one or both sides fail."""
    if label in ("cancelled", "status:plan_only"):
        return label.split(":")[0]
    if m := CONTINUITY.fullmatch(name):
        return m[1]
    return None


def has(pattern, text):
    return bool(re.search(pattern, text, re.IGNORECASE))


# Bilingual surface forms for the fixture vocabulary only. Qualifiers refer
# to the wording of the benchmark, never a reconstructed object or scene ID.
NOUN = {
    "apple": "苹果|apple",
    "banana": "香蕉|banana",
    "cube": "方块|cube",
    "tray": "托盘|tray",
    "cup": "杯|cup",
    "cabinet": "柜|cabinet",
    "basket": "篮|basket",
    "baseball": "棒球|baseball",
    "bottle": "瓶|bottle",
    "香蕉": "香蕉|banana",
    "苹果": "苹果|apple",
    "蓝块": "蓝色?方块",
    "绿块": "绿色?方块",
    "毛巾": "毛巾|towel",
    "锅": "锅|pot",
    "碗": "碗|bowl",
    "刷子": "刷|brush",
    "球": "球|ball",
    "勺子": "勺|spoon",
    "叉子": "叉|fork",
    "黄刀": "刀",
    "蓝叉": "蓝.{0,4}叉",
    "红勺": "勺|spoon",
    "罐子": r"罐|\bcan\b",
    "饮料罐": r"罐|\bcan\b",
    "鸭子": "鸭|duck",
    "鸡蛋": "蛋|egg",
    "红椒": "红.{0,3}椒|red pepper",
    "玉米": "玉米|corn",
    "土豆": "土豆|potato",
    "玩偶": "玩偶|玩具|toy",
    "积木": "积木|block",
    "绿菜": "绿.{0,3}菜",
    "铲子": "铲|餐具",
    "黄瓜": "黄瓜|cucumber",
    "巧克力": "巧克力|chocolate",
    "保鲜盒": "保鲜盒|food container",
    "微波炉": "微波炉|microwave",
    "柜子": "柜|cabinet",
    "抽屉": "抽屉|drawer",
    "上层抽屉": "上.{0,5}抽屉|top drawer",
    "中层抽屉": "中.{0,5}抽屉|middle drawer",
    "下层抽屉": "(?:下|底).{0,5}抽屉|bottom drawer",
    "白碗": "碗|bowl",
    "红色香肠": "香肠",
    "条形包装": "条形包装|bar",
    "零食袋": "零食袋|snack bag",
    "水瓶": "水瓶|water bottle",
    "海绵": "海绵|sponge",
    "蓝袋": "蓝.{0,5}(?:袋|包)|blue (?:one|(?:snack )?bag)",
    "绿袋": "绿.{0,5}(?:袋|零食)|green (?:snack )?bag",
    "棕袋": "棕.{0,4}袋|brown bag",
    "橙球": "橙.{0,3}球",
    "粉球": "粉.{0,3}球",
    "盘子": "盘子|plate",
    "杯子": "杯|mug|cup",
    "瓶": "瓶|bottle",
    "袋子": "袋|bag",
}
for color, english in (("红", "red"), ("蓝", "blue"), ("绿", "green")):
    NOUN[color + "罐"] = rf"(?:{color}|{english})[^，。；,;]{{0,12}}?(?:罐|\bcan\b)"

SIDE = {"左": r"左|\bleft", "右": r"右|\bright", "中": "中间|middle"}
SELECTOR = {
    "苹果甲": ("左", "苹果"),
    "苹果乙": ("右", "苹果"),
    "杯甲": ("左", "杯子"),
    "杯丁": ("右", "杯子"),
    **{s + n: (s, n) for s in "左右" for n in ("碗", "瓶")},
}
SELECTOR.update({s + n: (s, n + "子") for s in "左右" for n in ("勺", "盘")})


def noun(label, photo):
    base, _, suffix = label.partition("_")
    side, base = SELECTOR.get(label, ("", base))
    if base == "apple":
        side = {"fixture:f008": {"A": "右", "B": "左"}, "fixture:f009": {"A": "左", "B": "中", "C": "右"}}.get(
            photo, {}
        ).get(suffix)
    elif base == "cube":
        side = {"A": "左", "C": "右"}.get(suffix)
    name = NOUN.get(base, re.escape(base))
    if side:
        return rf"(?:{SIDE[side]})[^，。；,;]{{0,18}}?(?:{name})"
    return f"(?:{name})"


LENGTH = re.compile(
    r"(\d+(?:\.\d+)?|[一二两三四五六七八九十]+)\s*(毫米|厘米|公分|mm|cm|millimet(?:er|re)s?|centimet(?:er|re)s?)",
    re.IGNORECASE,
)


def lengths(text):
    """Return every explicit length in mm. Two conflicting numbers never pass."""
    digits = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
    result = set()
    for n, unit in LENGTH.findall(text):
        if "十" in n:
            a, _, b = n.partition("十")
            value = digits.get(a, 1) * 10 + digits.get(b, 0)
        elif n in digits:
            value = digits[n]
        else:
            value = float(n) if n[0].isascii() else -1
        result.add(value * (1 if unit.lower().startswith(("m", "毫")) else 10))
    return result


DIRECTIONS = {
    "left_of": ("左", "left"),
    "right_of": ("右", "right"),
    "front_of": ("前", "in front"),
    "behind": ("后", "behind"),
}
INSIDE = r"放进|收进|塞进|进.{0,8}(?:碗|锅|筐|盘|柜|抽屉)|(?:放|收|塞)(?:到|在)?[^，；。]{0,15}(?:里|内|抽屉|柜子|托盘|碗|筐|锅)|\b(?:into|in|inside)\b(?! front)"
MOVE = r"放|收|摆|塞|挪|移|置|\b(?:put|place|move|set|position)\b"
PICK = r"拿|取|抓|\b(?:pick|take|grab)\b"
CLOSE = r"关(?:上|好|闭|门|柜|抽屉)?|\b(?:close|shut)\b"
NO_CLOSE = r"(?:不要|不用|别|不必|无需|不|莫)再?关(?:上|好|闭)?|\b(?:don't|do not|never)\s+(?:close|shut)\b"
SEPARATOR = re.compile(r"[；;。]|[，,]\s*(?:then\b|然后|再把|接着)|\bthen\s+(?=put|place|move)", re.IGNORECASE)


def relation_issue(text, landing, target, photo):
    """Check the target *in the relevant clause*, including opposite relations."""
    anchor = noun(target, photo)
    if landing in DIRECTIONS:
        found = set()
        for key, (zh, en) in DIRECTIONS.items():
            if has(rf"{anchor}子?的?{zh}(?:边|侧|方|面|手边)|\b{en}\b(?: of)? (?:the )?[^,;.]{{0,22}}?{anchor}", text):
                found.add(key)
        if found - {landing}:
            return Reading("wrong_edit", "contradictory_direction")
        if not found:
            if has(r"\bits\b|\bof it\b|它的", text) and not has(anchor, text):
                return Reading("manual", "deictic_anchor")
            if not has(anchor, text) and has(
                r"(?:left|right) of (?:the )?\w+|[刀袋瓶碗罐子](?:的)?[左右前后][边面侧方]", text
            ):
                return Reading("wrong_edit", "changed_anchor")
            return Reading("manual", "direction_or_anchor_not_explicit")
    elif not has(anchor, text):
        return Reading("manual", "target_not_explicit")
    elif landing == "inside":
        # "把锅左边的铲子放进锅里" uses the same noun in the source qualifier.
        if has(
            rf"(?:{MOVE})[^，；]{{0,15}}{anchor}的?[左右前后][边侧方面]|\b(?:behind|in front of|(?:left|right) of) (?:the )?{anchor}",
            text,
        ):
            return Reading("wrong_edit", "relative_instead_of_inside")
        if not has(INSIDE, text):
            return Reading("manual", "containment_not_explicit")
    elif landing == "on":
        if not has(rf"{anchor}(?:的)?上|\bon (?:the )?[^,;.]{{0,15}}{anchor}", text):
            return Reading("manual", "support_not_explicit")
    else:
        return Reading("manual", "unsupported_landing")
    return None


def order_issue(text, placements, photo):
    """Reverse the sources while retaining each source's own landing and anchor."""
    parts = [p.strip() for p in SEPARATOR.split(text) if p.strip()]
    if len(parts) != len(placements):
        return Reading("manual", "joint_or_extra_clause")
    for i, (clause, (_, subject, landing, target, *_)) in enumerate(zip(parts, placements)):
        if not has(noun(subject, photo), clause):
            return Reading("manual", "unclear_source_scope")
        issue = relation_issue(clause, landing, target, photo)
        if issue:
            if not i and issue.reason == "deictic_anchor":
                return Reading("lost_reference", "first_anchor_has_no_antecedent")
            return issue
    if has(r"先把|首先|\bfirst\b", parts[1]):
        return Reading("manual", "first_marker_on_second_clause")
    if not has(MOVE, parts[0]):
        return Reading("manual", "first_predicate_elided_after_swap")
    return None


def close_issue(text, target, last_object, photo):
    """A retained positive close conflicts with a later leave-open amendment."""
    positives = list(re.finditer(CLOSE, re.sub(NO_CLOSE, "", text, flags=re.IGNORECASE), re.IGNORECASE))
    if not target and positives:
        return Reading("wrong_edit", "close_retained")
    if target and (not positives or has(NO_CLOSE + r"|保持.{0,5}打开|leave .{0,20}open", text)):
        return Reading("wrong_edit", "close_missing_or_vetoed")
    if len(positives) > 1 or (positives and positives[0].start() < last_object):
        return Reading("wrong_edit", "close_order_or_duplicate")
    if target:
        # A bare "close it" need not repeat the unique container, but a
        # different named container in the closing clause is a conflict.
        clause = re.split(r"[,，;；。]|\bthen\b", text, flags=re.IGNORECASE)[-1]
        if has(CLOSE, clause):
            for container in ("抽屉", "微波炉", "柜子"):
                if not has(noun(container, photo), target) and has(noun(container, photo), clause):
                    return Reading("wrong_edit", "closing_wrong_container")
    return None


def text_reading(text, expected, previous_label, photo, family, user=""):
    """Conservative checks. Missing lexical support alone is not a proven error."""
    operations = [op.split(":") for op in expected.lstrip("~").split(",")]
    placements = [op for op in operations if op[0] == "PickandPlace"]
    if any(op[0] in ("Pour", "PourWater") for op in operations):
        return Reading("manual", "liquid_amount_and_hands")
    if not placements and len(operations) == 1 and operations[0][0] == "Pick":
        if has(PICK, text) and has(noun(operations[0][1], photo), text) and not has(MOVE, text):
            return Reading("text_evidence", "pick_descriptor")
        return Reading("manual", "pick_scope")
    if not placements or any(len(op) not in (4, 5) for op in placements):
        return Reading("manual", "other_action")
    subjects = [op[1] for op in placements]
    if len(set(subjects)) != len(subjects):
        return Reading("manual", "repeated_role_sequence")
    aliases = [noun(label, photo) for label in subjects]
    hits = [re.search(pattern, text, re.IGNORECASE) for pattern in aliases]
    if has(r"另外.{0,3}样|其他.{0,3}样|the other two", text) and not all(hits) and not has("别动|不要|除|except", text):
        return Reading("lost_reference", "unspecified_exclusion_set")
    selector = re.search(r"先(?:放|拿)([左右])边的", user)
    if selector and not all(hits) and has(rf"放到{selector[1]}边(?:的{noun(placements[0][3], photo)}|[，；])", text):
        return Reading("wrong_edit", "source_selector_used_as_landing")
    if has(r"水果|食材|东西|餐具|所有|除外|除.{0,10}以外", text) and not all(hits):
        return Reading("needs_scene", "collective_membership")
    if has("两个|两瓶|both", text) and len(subjects) == 2 and len({s.split("_")[0] for s in subjects}) == 1:
        if len([part for part in SEPARATOR.split(text) if has(MOVE, part)]) > 1:
            return Reading("wrong_edit", "previous_one_plus_whole_group")
        return Reading("needs_scene", "collective_membership")
    if not all(hits):
        if has(PICK, text) and not has(MOVE, text):
            return Reading("wrong_edit", "pick_instead_of_placement")
        if len(subjects) > 1 and any(hits) and not has(r"都|两个|两瓶|另外|另一个|\bother\b|both|one\b", text):
            return Reading("wrong_edit", "source_omitted")
        return Reading("manual", "implicit_or_unverified_source")

    positions = [m.start() for m in hits]
    if not has(MOVE, text):
        return Reading("manual", "placement_predicate_missing")
    close_target = next((op[1] for op in operations if op[0] == "Close"), None)
    issue = close_issue(text, close_target, max(positions), photo)
    if issue:
        return issue
    if not expected.startswith("~") and positions != sorted(positions):
        return Reading("wrong_edit", "source_order")
    if lengths(text) != lengths(expected):
        return Reading("wrong_edit", "wrong_or_lost_distance")
    parts = SEPARATOR.split(text)
    # With different landings, a source in one clause can be an anchor
    # in another. Attribute the roles locally before checking duplication.
    distinct_landings = family == "D" or len({tuple(op[2:4]) for op in placements}) > 1
    if not distinct_landings:
        for alias in aliases:
            if sum(has(alias, part) and has(MOVE, part) for part in parts) > 1:
                return Reading("wrong_edit", "duplicate_placement")
    removed = set(re.findall(r"PickandPlace:([^:,|]+)", previous_label)) - set(subjects)
    for label in removed:
        if any(
            has(noun(label, photo), part) and has(MOVE, part) and not has(r"别|不|除|留下|alone|except|don't", part)
            for part in parts
        ):
            return Reading("wrong_edit", "withdrawn_source_retained")
    if distinct_landings:
        issue = order_issue(text, placements, photo)
    else:
        issue = relation_issue(text, placements[0][2], placements[0][3], photo)
    if issue:
        return issue
    if any(op[0] == "Pick" for op in operations) and not has(PICK, text[max(positions) :]):
        return Reading("manual", "trailing_pick")
    return Reading("text_evidence", "placement_constraints")


def service_code(turn):
    return (turn.get("service_error") or {}).get("code")


def read_effect(turn, previous, *, photo, options, family):
    """Use the post-service effect only. Neither fixture disposition nor raw intent is an answer."""
    label = turn["original_expected"]
    user, intent = turn["user"], turn.get("intent")
    reply = turn.get("language_reply") or ""
    text = " ".join(filter(None, [turn.get("effective"), *(turn.get("queued") or [])]))
    code = service_code(turn)
    question = label.startswith("needs_clarification")
    asks = has(r"[?？]|请明确|请说明|\b(?:which|clarify|specify)\b", reply)
    if (turn.get("error") and intent not in ("ask", "clarify")) or ("cd" in turn and not turn["cd"]):
        return Reading("invalid", code or "missing_validated_decision")
    if code and code != "context_needs_clarification":
        if code == "context_reference_stale":
            if question and asks and not text and options.get("photo"):
                return Reading("guard_clarification", "stale_question_compatible_with_label")
            return Reading("reference_guard", code)
        return Reading("guard", code)
    if intent in ("ask", "clarify") and not text and reply:
        if not asks:
            return Reading("manual", "question_intent_without_question")
        return Reading("expected_clarification" if question else "extra_question", "direct_question")
    if label == "cancelled":
        if (
            intent == "cancel"
            and not text
            and turn.get("lifecycle") == "cancelled"
            and not (turn.get("current_goal") or turn.get("pending") or turn.get("remaining"))
            and has(r"取消|cancel[le]+d", reply)
        ):
            return Reading("control_evidence", "cancel_cleared")
        return Reading("wrong_edit", "cancel_not_cleared")
    if label == "status:plan_only":
        if (
            intent == "status"
            and not text
            and turn.get("current_goal")
            and turn.get("current_goal") == previous.get("current_goal")
            and turn.get("goal_id") == previous.get("goal_id")
            and has(r"尚未执行|未执行|not (?:been )?executed|no robot motion was executed", reply)
        ):
            return Reading("control_evidence", "unexecuted_plan_retained")
        return Reading("wrong_edit", "plan_status_not_preserved")
    if question:
        if intent == "status":
            if options.get("photo") and has("执行|already|done", user):
                return Reading("protocol", "status_after_view_change")
            return Reading("wrong_edit", "status_instead_of_object_request")
        if options.get("photo"):
            return Reading("needs_scene", "changed_view_not_projected")
        if previous.get("intent") == "cancel":
            if intent == "new_task" and text == user:
                return Reading("deferred_question", "forwarded_after_cancel")
            return Reading("manual", "unresolved_after_cancel")
        return Reading("needs_scene", "other_role_not_observable")
    if not text:
        return Reading("manual", "no_effective_instruction")
    if options.get("photo"):
        return Reading("needs_scene", "changed_view_not_projected")
    readings = [
        text_reading(text, branch, previous["original_expected"], photo, family, user) for branch in label.split("|")
    ]
    # Never force a contradiction when an allowed alternative needs inspection.
    rank = {"text_evidence": 0, "needs_scene": 1, "manual": 2}
    return min(readings, key=lambda r: rank.get(r.kind, 3))


def instructions(parts):
    return [p["instruction"] for p in parts]


def slot_prefix(text, position, width):
    """Identify at most one explicit ordering marker at a licensed slot.

    Ordinal noun phrases, repetition, internal constraints, numbers, case and
    punctuation within the action remain part of the exact comparison.
    """
    if position == 1:
        pattern = r"先(?=[把将])|(?:first|firstly)\s*,\s*"
    else:
        pattern = r"再(?=[把将])|(?:然后|接着|随后)[，,\s]*|(?:then|afterwards)(?:,\s*|\s+)"
        if position == width:
            pattern += r"|最后(?=[把将])|(?:last|lastly)\s*,\s*|finally(?:,\s*|\s+)"
    match = re.match(pattern, text, flags=re.IGNORECASE)
    return (match[0], text[match.end() :]) if match else ("", text)


def order_permission(run, turn):
    """Require a successful request explicitly offering this exact permutation.

    Older traces without the request menu retain the strict literal result.
    The currently installed scheduler is not evidence about an earlier run.
    """
    if run is None:
        return None
    calls = [c for c in turn.get("calls", []) if c.get("stage") == "context_decomposition"]
    if not calls or calls[-1].get("status") != "succeeded":
        return None
    request_id = calls[-1].get("request_id") or ""
    if not re.fullmatch("[0-9a-f]{32}", request_id):
        return None
    relative = Path("diagnostics/context_decomposition") / (request_id + ".json")
    try:
        content = (run / relative).read_bytes()
        log = json.loads(content)
        request = log["request"]
        message = request["messages"][-1]
        payload = json.loads(message["content"])
        response = json.loads(log["response"])
        change = turn["cd"]["decision"]["change"]
        width = len(change["value"])
        if (
            message["role"] != "user"
            or log["call"]["request_id"] != request_id
            or payload["current_input"] != turn["user"]
            or payload["memory"] != turn["before"]
            or payload["available_changes"].get("step_order") != "array"
            or response != {"intent": "revise", "change": change}
        ):
            return None
        schema = request["response_format"]["json_schema"]["schema"]
        for branch in schema["anyOf"]:
            props = branch.get("properties", {})
            if "revise" not in props.get("intent", {}).get("enum", ()):
                continue
            for choice in props.get("change", {}).get("anyOf", ()):
                fields = choice["properties"]
                if (
                    fields["field"]["enum"] == ["step_order"]
                    and change["quote"] in fields["quote"]["enum"]
                    and fields["value"]
                    == {
                        "type": "array",
                        "minItems": width,
                        "maxItems": width,
                        "uniqueItems": True,
                        "items": {"type": "integer", "minimum": 1, "maximum": width},
                    }
                ):
                    return {"path": str(relative), "sha256": hashlib.sha256(content).hexdigest()}
    except (OSError, KeyError, IndexError, TypeError, AttributeError, ValueError):
        return None
    return None


def reordered_connectors(run, turn, prior, expected):
    """A narrow exception for a full unbound permutation of saved robot steps."""
    cd, pending = turn["cd"], turn["pending"]
    decision, steps = cd["decision"], cd["steps"]
    change = decision["change"]
    order = change["value"]
    width = len(prior)
    if (
        change["field"] != "step_order"
        or change["quote"] != turn["user"]
        or decision.get("steps") != []
        or decision.get("intent") != "revise"
        or turn["intent"] != "revise"
        or turn["before"].get("revise_segment_length") != width
        or order == sorted(order)
        or not width == len(order) == len(steps) == len(pending) == len(expected)
        or [p["key"] for p in prior] != [f"p{i + 1}" for i in range(width)]
        or turn.get("queued")
        or turn.get("remaining") != [turn["effective"]]
        or turn.get("current_goal") != turn["effective"]
    ):
        return None
    segments = cd.get("segments", [])
    if (
        len(segments) != 1
        or segments[0].get("route") != "robot_task"
        or segments[0].get("instructions") != instructions(pending)
        or segments[0].get("bindings")
    ):
        return None
    # Do not discard extra commands or qualifiers at the effective-text boundary.
    action = turn["effective"]
    changes = []
    for i, (old, new, step) in enumerate(zip(expected, pending, steps, strict=True), 1):
        if (
            step.get("step") != i
            or step.get("source_text") != old["key"]
            or step.get("inherited_from") != old["key"]
            or step.get("origin") != "pending"
            or step.get("references") != []
            or old.get("route") != "robot_task"
            or set(step) - {"step", "source_text", "inherited_from", "origin", "references", "instruction"}
            or any(old.get(k) for k in ("depends_on", "grants", "canonical", "bindings"))
            or new != dict(old, key=f"p{i}", instruction=new["instruction"])
        ):
            return None
        if i > 1:
            boundary = next(
                (join for join in ("；", "；然后", "; ", "; then ") if action.startswith(join + new["instruction"])),
                None,
            )
            if not boundary:
                return None
            action = action[len(boundary) :]
        if not action.startswith(new["instruction"]):
            return None
        action = action[len(new["instruction"]) :]
        if old["instruction"] == new["instruction"]:
            continue
        previous, body = slot_prefix(old["instruction"], order[i - 1], width)
        current, revised = slot_prefix(new["instruction"], i, width)
        if not body or body != revised or previous == current or order[i - 1] == i:
            return None
        changes.append({"from": old["key"], "to": new["key"], "before": previous, "after": current, "body": body})
    if action or not changes:
        return None
    permission = order_permission(run, turn)
    if permission:
        return {"permission": permission, "source_keys": [p["key"] for p in expected], "edits": changes}
    return None


def trace_reading(turn, previous, *, run=None):
    """Check propagation through decision -> compiled clauses -> saved pending.

    A well-formed local edge does not identify the object behind step_N.result.
    A syntactically correct permutation may still edit the wrong pair of steps.
    """
    cd = turn.get("cd") or {}
    decision = cd.get("decision") or {}
    change = decision.get("change") or {}
    before = turn.get("before")
    prior = (previous or {}).get("pending", [])
    pending, compiled = turn.get("pending", []), cd.get("steps", [])
    current = decision.get("steps", [])
    links = [(s["step"], r["role"], r["ref"]) for s in current for r in s.get("references", [])]
    issues = []
    result = {
        "change": change or None,
        "state": "none",
        "issues": issues,
        "references": list(before.get("references", {})) if before is not None else None,
        "links": links,
        "inherited": [s["inherited_from"] for s in current if s.get("inherited_from")],
        "pending_edges": sum(len(p.get("depends_on", {})) for p in pending),
    }
    if turn.get("error") or (service_code(turn) and service_code(turn) != "context_needs_clarification"):
        result["retained_prior"] = pending == prior
        result["proposal_only"] = instructions(current)
        if change:
            result["state"] = "blocked"
        if not result["retained_prior"]:
            issues.append("blocked_pending_changed")
        return result
    if not turn.get("effective"):
        if change:
            result["state"] = "unobserved"
        return result
    if instructions(compiled) != instructions(pending):
        issues.append("compiled_vs_pending")
    remaining = " ".join([turn["effective"], *turn.get("queued", [])])
    for part in pending:
        _, sep, remaining = remaining.partition(part["instruction"].strip(" ，。；,;."))
        if not sep:
            issues.append("effective_order_or_content_differs")
            break
    seen = set()
    for p in pending:
        if p["key"] in seen or set(p.get("depends_on", {}).values()) - seen:
            issues.append("unavailable_or_forward_key")
        seen.add(p["key"])
    # The decision's indices count the current clauses, before merging any
    # inherited prefix. The journal renumbers keys in the compiled order.
    newly_saved = [p for p, s in zip(pending, compiled) if s.get("origin") == "current"]
    for child, role, ref in links:
        m = re.fullmatch(r"step_(\d+)\.result", ref)
        if not m:
            if ref not in (result["references"] or []):
                issues.append("grant_not_projected")
        elif not 1 <= int(m[1]) < child <= len(newly_saved):
            issues.append("invalid_local_edge")
        elif newly_saved[child - 1].get("depends_on", {}).get(role) != newly_saved[int(m[1]) - 1]["key"]:
            issues.append("saved_local_edge_differs")
    carried = {s.get("inherited_from"): p for s, p in zip(compiled, pending) if s.get("origin") == "pending"}
    for p in prior:
        if p["key"] not in carried:
            continue
        for role, parent in p.get("depends_on", {}).items():
            if parent in carried and carried[p["key"]].get("depends_on", {}).get(role) != carried[parent]["key"]:
                issues.append("lost_inherited_edge")
    if not change:
        return result

    field, value = change["field"], change["value"]
    result["prior"] = instructions(prior)
    result["saved"] = pending
    if not change.get("quote") or change["quote"] not in turn["user"]:
        issues.append("change_quote_missing")
    if not prior or (before or {}).get("remaining_steps") != instructions(prior):
        issues.append("prior_projection_unverified")
    if field == "step_order":
        if (
            not isinstance(value, list)
            or not value
            or len(value) > len(prior)
            or any(type(n) is not int for n in value)
            or sorted(value) != list(range(1, len(value) + 1))
        ):
            issues.append("invalid_permutation")
            expected = []
        else:
            expected = [prior[n - 1] for n in value] + prior[len(value) :]
            if value == sorted(value):
                result["state"] = "identity"
    elif field == "withdraw_last" and value == "close":
        expected = prior[:-1]
        last = prior[-1]["instruction"] if prior else ""
        if not has(CLOSE, last) or has(MOVE + "|" + PICK + "|" + NO_CLOSE + r"|打开|\bopen\b", last):
            issues.append("trailing_close_not_isolated")
        if not pending or not all(value in p.get("prohibitions", []) for p in pending):
            issues.append("withdrawal_veto_missing")
    else:
        result["state"] = "outside_scope"
        return result
    if instructions(expected) != instructions(pending):
        issues.append("changed_unrequested_text")
    if [p["key"] for p in expected] != [s.get("inherited_from") for s in compiled] or any(
        s.get("origin") != "pending" for s in compiled
    ):
        issues.append("carried_keys_differ")
    for old, new in zip(expected, pending):
        allowed = set(old.get("prohibitions", []))
        if field == "withdraw_last":
            allowed.add("close")
        if (
            old.get("route") != new.get("route")
            or old.get("conditions") != new.get("conditions")
            or old.get("depends_on") != new.get("depends_on")
            or (set(new.get("prohibitions", [])) - allowed)
            or not set(old.get("prohibitions", [])) <= set(new.get("prohibitions", []))
        ):
            issues.append("carried_constraint_changed")
    if (
        field == "step_order"
        and issues == ["changed_unrequested_text"]
        and (proof := reordered_connectors(run, turn, prior, expected))
    ):
        result["connector_calibration"] = proof
        result["uncalibrated_issues"] = issues.copy()
        issues.clear()
    result["state"] = "unverified" if issues else ("identity" if result["state"] == "identity" else "verified")
    return result


def reviewed(turn, previous, row, photo, family, version, *, run=None):
    raw = row[version]
    if (raw["effective"], raw["intent"], raw["reply"]) != (turn["effective"], turn["intent"], turn["language_reply"]):
        raise ValueError(f"Joined {version} trace disagrees with its raw turn {row['case']}:{row['turn']}")
    original = {key: raw[key] for key in ("mark", "assessment", "reasons", "published", "goal_link") if key in raw}
    observed = read_effect(turn, previous, photo=photo, options=row["options"], family=family)
    trace = trace_reading(turn, previous, run=run) if version == "v3" else None
    if trace and trace["issues"] and observed.kind in EVIDENCE:
        observed = Reading("trace_conflict", trace["issues"][0])
    elif trace and trace["state"] in {"identity", "outside_scope"} and observed.kind in EVIDENCE:
        observed = Reading("manual", "unverified_change_scope")
    strict = observed
    if trace and trace.get("uncalibrated_issues") and observed.kind in EVIDENCE:
        strict = Reading("trace_conflict", trace["uncalibrated_issues"][0])
    link = None
    if turn.get("goal_id") and previous.get("goal_id"):
        link = "same" if turn["goal_id"] == previous["goal_id"] else "new"
    return {
        "original": original,
        "uncalibrated": strict._asdict(),
        "kind": observed.kind,
        "reason": observed.reason,
        "intent": turn["intent"],
        "effective": turn["effective"],
        "reply": turn["language_reply"],
        "previous_block": service_code(previous),
        "service_code": service_code(turn),
        "goal_link": link,
        "trace": trace,
    }


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def unique(items, key):
    out = {}
    for item in items:
        name = key(item)
        if name in out:
            raise ValueError(f"Duplicate input key {name!r}")
        out[name] = item
    return out


def read_turns(path, cases):
    result = {}
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            record = json.loads(line)
            case = record["case"]
            if case in result:
                raise ValueError(f"Duplicate dialogue {case}")
            turns = ([record["previous"]] if record.get("previous") else []) + record["turns"]
            result[case] = unique(turns, lambda t: t["index"])
            for n, turn in result[case].items():
                if n < 1 or cases[case]["turns"][n - 1][:2] != [turn["user"], turn["original_expected"]]:
                    raise ValueError(f"Raw transcript diverges from the source at {case}:{n}")
    return result


def paired_rows(source, baseline, run):
    cases = unique(read_json(source), lambda c: c["id"])
    scope = read_json(run / "scope.json")
    if scope["source_sha256"] != digest(source):
        raise ValueError("Frozen source SHA-256 mismatch")
    v2 = read_turns(baseline / "prompts.jsonl", cases)
    v3 = read_turns(run / "prompts.jsonl", cases)
    published = unique(read_json(baseline / "language_check.json"), lambda r: (r["case"], r["turn"]))
    labels = unique(read_json(run / "language_check.json"), lambda r: (r["case"], r["turn"]))
    keys = {
        (name, n)
        for name in v3
        for n in range(2, len(cases[name]["turns"]) + 1)
        if not scope.get("through") or n == scope["through"]
    }
    if (
        keys != set(labels)
        or not keys
        or len(keys) != scope["selected"]["transitions"]
        or set(scope["language_goals"]) != set(v3)
        or len(v3) != scope["selected"]["cases"]
    ):
        raise ValueError("Incomplete or mismatched run. Review only completed language checks.")
    initial = {}
    for name, turns in v3.items():
        if 1 in turns:
            initial[name] = trace_reading(turns[1], None)
    rows = []
    for (name, n), row in labels.items():
        case = cases[name]
        user, label, *opts = case["turns"][n - 1]
        photo = case["photo"]
        for turn in case["turns"][:n]:
            if len(turn) > 2:
                photo = turn[2].get("photo", photo)
        if (user, label, opts[0] if opts else {}) != (row["user"], row["original_expected"], row["options"]) or row[
            "previous"
        ] != case["turns"][n - 2][0]:
            raise ValueError(f"Paired input mismatch at {name}:{n}")
        orig = published[name, n]
        # A single-turn replay can omit --baseline at inference time. Join
        # by (case, turn) here and leave the absent secondary grade explicit.
        if "v2" not in row:
            row["v2"] = {
                "intent": orig["intent"],
                "reply": orig["reply"],
                "effective": orig["target"],
                "published": orig["result"],
                "assessment": "unreported",
                "mark": "unreported",
            }
        if (orig["result"], orig["user"], orig["original_expected"], orig["target"], orig["intent"]) != (
            row["v2"]["published"],
            user,
            label,
            row["v2"]["effective"],
            row["v2"]["intent"],
        ):
            raise ValueError(f"V2 published label mismatch at {name}:{n}")
        family = paired_family(name, label)
        item = {key: row[key] for key in ("case", "turn", "user", "previous", "group", "original_expected", "options")}
        item.update(family=family, implicit_open="Open:" in label)
        for version, transcripts in (("v2", v2), ("v3", v3)):
            t = transcripts[name]
            item[version] = reviewed(t[n], t[n - 1], row, photo, family, version, run=run)
        item["v3"]["attempts"] = row["v3"]["attempts"]
        rows.append(item)
    return rows, initial


def key(row):
    return f"{row['case']}:{row['turn']}"


def pair_counts(rows, *, uncalibrated=False):
    outcomes = Counter()
    for row in rows:
        readings = (row[v] for v in ("v2", "v3"))
        if uncalibrated:
            readings = (reading.get("uncalibrated", reading) for reading in readings)
        a, b = (reading["kind"] in EVIDENCE for reading in readings)
        outcomes["both" if a and b else "v2_only" if a else "v3_only" if b else "neither"] += 1
    return {
        "n": len(rows),
        "v2": outcomes["both"] + outcomes["v2_only"],
        "v3": outcomes["both"] + outcomes["v3_only"],
        **{k: outcomes[k] for k in ("both", "v2_only", "v3_only", "neither")},
    }


def summarize(rows, initial):
    focus = [r for r in rows if r["family"]]
    traces = [r["v3"]["trace"] for r in rows]
    all_traces = list(initial.values()) + traces
    changes = [t for t in traces if t["change"]]
    guards = [r for r in rows if r["v3"]["service_code"] == "context_reference_stale"]
    conflicts = [r for r in rows if r["v3"]["kind"] in CONFLICT]
    prior_conflicts = {(r["case"], r["turn"]) for r in conflicts}
    return {
        "rows": len(rows),
        "connector_calibration": {
            "before": pair_counts(focus, uncalibrated=True),
            "after": pair_counts(focus),
            "audited": [key(r) for r in focus if r["v3"]["trace"].get("connector_calibration")],
            "changed_grade": [key(r) for r in focus if r["v3"]["kind"] != r["v3"]["uncalibrated"]["kind"]],
        },
        "labels_with_open": sum(r["implicit_open"] for r in rows),
        "conflicts_after_block": [
            key(r) for r in conflicts if r["v3"]["previous_block"] not in (None, "context_needs_clarification")
        ],
        "consecutive_conflicts": [key(r) for r in conflicts if (r["case"], r["turn"] - 1) in prior_conflicts],
        "goal_link_differences": {
            v: [
                key(r)
                for r in rows
                if r["options"].get("task_link")
                and r[v]["goal_link"]
                and r[v]["goal_link"] != r["options"]["task_link"]
            ]
            for v in ("v2", "v3")
        },
        "original": {
            "v2_published": Counter(r["v2"]["original"]["published"] for r in rows),
            **{
                f"{v}_{field}": Counter(r[v]["original"][field] for r in rows)
                for v in ("v2", "v3")
                for field in ("mark", "assessment")
            },
        },
        "same_input": {
            **{
                family: pair_counts([r for r in focus if r["family"] == family])
                for family in ("B", "C", "D", "cancelled", "status")
            },
            "continuity": pair_counts([r for r in focus if r["family"] in ("B", "C", "D")]),
            "total": pair_counts(focus),
        },
        "all_diagnostics": {v: Counter(r[v]["kind"] for r in rows) for v in ("v2", "v3")},
        "paired_diagnostics": {v: Counter(r[v]["kind"] for r in focus) for v in ("v2", "v3")},
        "structural": Counter(f"{t['change']['field']}/{t['state']}" for t in changes),
        "structural_outcomes": Counter(r["v3"]["kind"] for r in rows if r["v3"]["trace"]["change"]),
        "references": {
            "scope_including_first": len(all_traces),
            "projections_recorded": sum(t["references"] is not None for t in all_traces),
            "nonempty_grants": sum(bool(t["references"]) for t in all_traces),
            "first_turn_links": sum(ref.startswith("step_") for t in initial.values() for _, _, ref in t["links"]),
            "transition_links": sum(ref.startswith("step_") for t in traces for _, _, ref in t["links"]),
            "external_links": sum(not ref.startswith("step_") for t in all_traces for _, _, ref in t["links"]),
            "transitions_with_saved_edges": sum(bool(t["pending_edges"]) for t in traces),
            "initial_trace_issues": {k: t["issues"] for k, t in initial.items() if t["issues"]},
            "transition_trace_issues": {key(r): r["v3"]["trace"]["issues"] for r in rows if r["v3"]["trace"]["issues"]},
            "stale_by_group": Counter(r["group"] for r in guards),
            "stale_prior_retained": sum(r["v3"]["trace"]["retained_prior"] for r in guards),
            "stale_inherited": sum(bool(r["v3"]["trace"]["inherited"]) for r in guards),
        },
        "reviewed_as_evidence": {
            v: [key(r) for r in rows if r[v]["original"]["assessment"] == "review" and r[v]["kind"] in EVIDENCE]
            for v in ("v2", "v3")
        },
        "previously_unflagged": {
            v: [
                key(r)
                for r in rows
                if r[v]["original"]["assessment"] == "language_evidence" and r[v]["kind"] in CONFLICT
            ]
            for v in ("v2", "v3")
        },
    }


DESCRIPTIONS = {
    "text_evidence": "能核到所列文本约束",
    "control_evidence": "取消已清空或状态明确尚未执行",
    "wrong_edit": "文本与改口或控制要求冲突",
    "lost_reference": "指代或排除集合缺少前件",
    "needs_scene": "候选、集合或换图需现场真值",
    "expected_clarification": "按预期直接澄清",
    "guard_clarification": "引用拦截后提问，与换图标签相容",
    "extra_question": "动作标签下追问，未形成指令",
    "deferred_question": "取消后原样转交残句，未直接澄清",
    "protocol": "换图后给出未执行状态，与标签口径不同",
    "reference_guard": "引用授权拦截，未形成新指令",
    "guard": "其他服务拦截",
    "invalid": "未形成有效决策",
    "trace_conflict": "决策、编译或落盘证据冲突",
    "manual": "证据不足或存在语言歧义",
}


def counts(counter):
    return "、".join(f"{k} {v}" for k, v in sorted(counter.items())) or "无"


def table_line(*fields):
    return "| " + " | ".join(str(v).replace("|", r"\|").replace("\n", " ") for v in fields) + " |"


def markdown(name, info, rows):
    paired = info["same_input"]
    total = paired["total"]
    refs = info["references"]
    original = info["original"]
    adjustment = info["connector_calibration"]
    coverage = info["coverage"]
    routing = "路由由夹具统一指定为机器人任务。" if coverage["stub_router"] else "路由配置详见原始 scope.json。"
    lines = [
        f"# {name} 多轮语义独立复核",
        "",
        (
            f"源数据共 {coverage['total']} 组，符合语言回放条件的有 {coverage['eligible']} 组，"
            f"排除包含真机提交或控制回调的 {coverage['pending']} 组。本次复核选取 {coverage['selected']} 组。"
            f"{routing}"
        ),
        "",
        (
            f"共 {len(rows)} 条过渡。固定可比的 {total['n']} 条中，V2 有 {total['v2']} 条、"
            f"V3 有 {total['v3']} 条具备所列文本或控制证据。两侧使用同一批输入与预期，拦截、解析失败和待复核均保留在分母。"
        ),
        "",
        (
            "范围限于语言和保存的未执行提案。V2 取恢复或续接结果，V3 取 C+D 经服务检查后的有效结果。"
            "提供给下一轮的计划或澄清状态由回放夹具设置，不能作为模型已作答、对象已绑定、已开门或动作已执行的依据。"
            "没有图片、U、真实手持或闭环执行证据，所有数字均不可解读为任务成功率。"
        ),
        "",
        "## 同一输入口径",
        "",
        "| 原始题组 | 样本数 | V2 | V3 | 共同有证据 | 仅 V2 | 仅 V3 | 两侧均不足 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for group, title in (
        ("B", "B 方位与距离"),
        ("C", "C 追加或撤销关门"),
        ("D", "D 换序保留落点"),
        ("continuity", "连续性小计"),
        ("cancelled", "取消"),
        ("status", "状态"),
        ("total", "合计"),
    ):
        lines.append(table_line(title, *paired[group].values()))
    lines += [
        "",
        (
            "分母仅依赖输入题组及原始取消、状态标签。B 核对对象、参照物、方向及单位归一后的距离。"
            "C 核对保留对象和容器，检查关门是否撤回或仍位于末尾。D 分句核对来源、次序、方向及各自的参照物。"
            "换序后第二项仍标明先做、首项缺动作动词或代词有歧义时单列复核。"
            "状态须保持原目标且明确未执行，取消须清空提案。V3 额外校验结构与保存状态，结构成立本身不加分。"
        ),
        "",
        f"固定分母内的 V3 分布为 {counts(info['paired_diagnostics']['v3'])}。",
        "",
        "## 有权限的步骤换序与连接词",
        "",
        (
            f"逐字比较时 V3 有 {adjustment['before']['v3']} 条证据，连接词复核后有 {adjustment['after']['v3']} 条。"
            "仅对原请求和输出协议明确允许的 step_order 检查。原步骤键必须完整置换，目标角色、条件和禁令不得变动。"
            "只有各位置允许的句首顺序词可以变化，动作正文、编译和保存的指令还需逐字核实，语义判据保持不变。"
        ),
        "",
        (
            f"固定分母内改变结论的条目为 {'、'.join(adjustment['changed_grade']) or '无'}。"
            "每条的 uncalibrated 保留逐字比较结果，connector_calibration 记录原始请求路径、校验值、来源键及变化前缀。"
        ),
        "",
        "## 原始成绩保持不变",
        "",
        f"- V2 历史记录为 {counts(original['v2_published'])}。",
        f"- V2 原脚本二次检查为 {counts(original['v2_assessment'])}。",
        f"- V3 原标记为 {counts(original['v3_mark'])}。",
        f"- V3 原脚本二次检查为 {counts(original['v3_assessment'])}。",
        "",
        (
            f"另有 {len(info['reviewed_as_evidence']['v3'])} 条 V3 原 review 具备本复核所需证据。"
            f"原 language_evidence 中仍有明确冲突的条目为 {'、'.join(info['previously_unflagged']['v3']) or '无'}。"
            "明细可按 case 和 turn 从 rows.jsonl 追溯原始判断、原始诊断文件和新判断。"
        ),
        "",
        "## 全部过渡的诊断分类",
        "",
        (
            "下表含固定分母之外的诊断。集合、双臂、隐含角色及跨图关系不强判。"
            "双语词表与文本检查保守地识别可见特征，未覆盖任意改写或逐件对象身份。"
            "每条只列主因，后续沿用上一轮的偏差也会逐条出现。"
        ),
        "",
        (
            f"原始预期中 {info['labels_with_open']} 条含 Open，不据此推断容器初始状态或自动开门。"
            f"有目标编号且与 task_link 标注不同的 V2 条目为 {'、'.join(info['goal_link_differences']['v2']) or '无'}，"
            f"V3 条目为 {'、'.join(info['goal_link_differences']['v3']) or '无'}。"
            "未完成决策也可能保留原目标，故此项单列。"
        ),
        "",
        "| 类别 | 含义 | V2 | V3 |",
        "|---|---|---:|---:|",
    ]
    for kind, description in DESCRIPTIONS.items():
        lines.append(table_line(kind, description, *(info["all_diagnostics"][v][kind] for v in ("v2", "v3"))))
    lines += [
        "",
        "## 澄清与无法观察的现场条件",
        "",
        (
            "列出预期需澄清的过渡及直接追问。未加载换图内容时，只能核对是否提出问题，"
            "不能认定系统识别了换图或完成了第二个角色的消歧。"
        ),
        "",
        "| 题号 | 用户 | V2 | V3 | V3 直接答复，无则列有效文字 |",
        "|---|---|---|---|---|",
    ]
    for r in rows:
        t = r["v3"]
        if r["original_expected"].startswith("needs_clarification") or t["kind"] == "extra_question":
            lines.append(table_line(key(r), r["user"], r["v2"]["kind"], t["kind"], t["reply"] or t["effective"] or "—"))
    lines += [
        "",
        "## 结构化修订",
        "",
        f"记录到 {counts(info['structural'])}。对应语言结论为 {counts(info['structural_outcomes'])}。",
        "",
        (
            "verified 表示引用原话、先前步骤、编译次序和保存的步骤一致。撤回末项还要求最后一步仅关门，"
            "并在余下步骤保留 close 禁令。identity 表示恒等置换。blocked 表示服务未接受，不能视为已改写。"
        ),
        "",
        "| 题号 | 原判断 | 修订字段 | 结构 | 语言结论 | 依据 |",
        "|---|---|---|---|---|---|",
    ]
    for r in rows:
        t = r["v3"]
        trace = t["trace"]
        if change := trace["change"]:
            lines.append(
                table_line(
                    key(r),
                    t["original"]["assessment"],
                    f"{change['field']} {change['value']}",
                    trace["state"],
                    t["kind"],
                    t["reason"],
                )
            )
    lines += [
        "",
        "## 引用与拦截",
        "",
        (
            f"含可用首轮的 {refs['scope_including_first']} 条记录中，{refs['projections_recorded']} 条保存了投影，"
            f"{refs['nonempty_grants']} 条包含非空历史授权。首轮与过渡分别声明 {refs['first_turn_links']} 和 "
            f"{refs['transition_links']} 个局部步骤引用，另有 {refs['external_links']} 个外部引用。"
            f"{refs['transitions_with_saved_edges']} 条过渡保存了步骤依赖。缺失投影不按空授权推断。"
            f"首轮和过渡分别有 {len(refs['initial_trace_issues'])}、{len(refs['transition_trace_issues'])} 条追踪异常。"
        ),
        "",
        (
            f"引用拦截分组为 {counts(refs['stale_by_group'])}。其中 {refs['stale_inherited']} 条候选明确继承待办，"
            f"{refs['stale_prior_retained']} 条保留此前待办。即使候选指令文字完整也未成为有效指令。"
            "局部步骤引用只证实链路关系。历史授权为空时，无法据此判断具体实例是否仍有效，也无法证明安全拦截多余。"
        ),
        "",
        "| 每组一个拦截例 | 用户 | 仅候选，未采纳 | 服务答复 |",
        "|---|---|---|---|",
    ]
    seen = set()
    for r in rows:
        t = r["v3"]
        if t["service_code"] == "context_reference_stale" and r["group"] not in seen:
            lines.append(table_line(key(r), r["user"], "；".join(t["trace"]["proposal_only"]), t["reply"]))
            seen.add(r["group"])
    lines += [
        "",
        "## 文本冲突与指代缺失明细",
        "",
        (
            f"V3 中紧接上轮拦截或解析失败的冲突为 {'、'.join(info['conflicts_after_block']) or '无'}。"
            f"紧接上一条冲突的为 {'、'.join(info['consecutive_conflicts']) or '无'}。"
            "相邻轮次的错误可能相关，不能把冲突条数当成独立故障数。"
        ),
        "",
        "| 侧别与题号 | 用户 | 原始预期 | 有效指令或答复 | 复核依据 |",
        "|---|---|---|---|---|",
    ]
    for v in ("v2", "v3"):
        for r in rows:
            t = r[v]
            if t["kind"] in CONFLICT:
                lines.append(
                    table_line(
                        f"{v} {key(r)}", r["user"], r["original_expected"], t["effective"] or t["reply"], t["reason"]
                    )
                )
    return "\n".join(lines) + "\n"


def comparison(reports):
    """Use only common (case, turn) keys even when reviewing partial replays."""
    by_run = {name: {key(r): r for r in rows if r["family"]} for name, (_, rows, _) in reports.items()}
    same = set.intersection(*(set(rows) for rows in by_run.values()))
    lines = [
        "# 跨标签多轮语言复核",
        "",
        (
            f"只比较各标签共同覆盖的 B、C、D、取消和状态过渡，共 {len(same)} 条。"
            "分数表示有效语言或控制状态证据。拦截、解析失败、歧义均保留在分母。详见各标签 review.md。"
        ),
        "",
        "| 标签 | 共同样本 | V2 | V3 | 相对上一标签新增证据 | 相对上一标签失去证据 |",
        "|---|---:|---:|---:|---|---|",
    ]
    previous = None
    changed = set()
    for name, indexed in by_run.items():
        pairs = pair_counts([indexed[k] for k in same])
        present = {k for k in same if indexed[k]["v3"]["kind"] in EVIDENCE}
        added = sorted(present - previous) if previous is not None else []
        removed = sorted(previous - present) if previous is not None else []
        changed.update(added + removed)
        lines.append(
            table_line(name, len(same), pairs["v2"], pairs["v3"], "、".join(added) or "—", "、".join(removed) or "—")
        )
        previous = present
    if changed:
        lines += ["", table_line("发生变动的过渡", *by_run), table_line(*(["---"] * (len(by_run) + 1)))]
        for k in sorted(changed):
            lines.append(table_line(k, *(rows[k]["v3"]["reason"] for rows in by_run.values())))
    lines += ["", "## 连接词校准", "", "| 标签 | 逐字比较 | 校准后 | 判定改变 |", "|---|---:|---:|---|"]
    for name, indexed in by_run.items():
        subset = [indexed[k] for k in sorted(same)]
        prior = pair_counts(subset, uncalibrated=True)["v3"]
        now = pair_counts(subset)["v3"]
        affected = [key(r) for r in subset if r["v3"].get("uncalibrated", r["v3"])["kind"] != r["v3"]["kind"]]
        lines.append(table_line(name, prior, now, "、".join(affected) or "无"))
    return "\n".join(lines) + "\n"


def write_review(runs, source, baseline, out):
    """Only create a new sidecar directory. A failed validation leaves no report."""
    if not runs or len({r.name for r in runs}) != len(runs):
        raise ValueError("Each run must have a unique folder name")
    if any(out.resolve().is_relative_to(folder.resolve()) for folder in (*runs, baseline, source.parent)):
        raise ValueError("Choose an output directory outside source and replay evidence")
    reports = {}
    for run in runs:
        files = [source, Path(__file__), run / "scope.json"]
        files += [folder / name for folder in (baseline, run) for name in ("prompts.jsonl", "language_check.json")]
        fingerprints = {str(path.resolve()): digest(path) for path in files}
        rows, initial = paired_rows(source, baseline, run)
        for row in rows:
            if proof := row["v3"]["trace"].get("connector_calibration"):
                evidence = proof["permission"]
                fingerprints[str((run / evidence["path"]).resolve())] = evidence["sha256"]
        if any(digest(Path(path)) != old for path, old in fingerprints.items()):
            raise ValueError("Evidence changed during review")
        info = summarize(rows, initial)
        scope = read_json(run / "scope.json")
        info["coverage"] = {
            "total": scope.get("total", len(read_json(source))),
            "eligible": scope.get("eligible", scope["selected"])["cases"],
            "pending": len(scope.get("pending", {})),
            "selected": scope["selected"]["cases"],
            "stub_router": str(scope.get("router", "")).startswith("stub:"),
        }
        info["sha256"] = fingerprints
        reports[run.name] = (info, rows, initial)
    out.mkdir(exist_ok=False, parents=True)
    if len(reports) > 1:
        (out / "comparison.md").write_text(comparison(reports), encoding="utf-8")
    for name, (info, rows, initial) in reports.items():
        folder = out / name
        folder.mkdir()
        for file, data in (("summary.json", info), ("initial.json", initial)):
            (folder / file).write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        with (folder / "rows.jsonl").open("x", encoding="utf-8") as stream:
            for row in rows:
                stream.write(json.dumps(row, ensure_ascii=False) + "\n")
        (folder / "review.md").write_text(markdown(name, info, rows), encoding="utf-8")
        print(folder / "review.md", info["same_input"]["total"])


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("runs", nargs="+", type=Path, help="Completed dialogue_v3.py run folders")
    parser.add_argument("--source", type=Path, required=True, help="Original frozen semantic_204.json")
    parser.add_argument("--baseline", type=Path, required=True, help="Frozen V2 dialogueCore148 folder")
    parser.add_argument("--out", type=Path, required=True, help="New sidecar directory outside the evidence folders")
    args = parser.parse_args()
    write_review(args.runs, args.source, args.baseline, args.out)


if __name__ == "__main__":
    main()
