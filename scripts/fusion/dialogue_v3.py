r"""Replay the real-device dialogue corpus at the simulator's C+D boundary.

Run from the Brain checkout with its environment. Passing --url opts into
local inference. Without it, the default is an offline scope / baseline audit.

    python scripts/fusion/dialogue_v3.py "$V/inputs/semantic_204.json" "$V/audit204" \
        --baseline "$V2/dialogueCore148" --dry-run
    python scripts/fusion/dialogue_v3.py "$V/inputs/semantic_204.json" "$V/cd204" \
        --baseline "$V2/dialogueCore148" --url http://127.0.0.1:8080/v1 --cache
    python scripts/fusion/dialogue_v3.py "$V/inputs/semantic_204.json" "$V/one" \
        --url http://127.0.0.1:8080/v1 --turn apple_left:3 --prefix "$V/cd204"

The model sees current text and the production projection of previous turns.
Only after C+D returns do we attach the V2 fixture's generic disposition for
the next turn. A fixture plan is always unexecuted. No U, binding, skill,
scene, Gateway, control or real-device protocol is run. A route stub groups
the corpus's robot clauses unless --router-url opts into a real local JEV.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import statistics
import time
from collections import Counter
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace as State

import httpx

from robot_agent_brain.context_v3.reader import STAGE
from robot_agent_brain.contracts.measured_length import LENGTH, UNITS, quoted_length
from robot_agent_brain.models.qwen_http import QwenHTTPProvider, QwenProviderError
from robot_agent_brain.models.task_decomposition import (
    Clause,
    source_complete,
    source_spans,
)
from robot_agent_brain.response_language import responding_in
from robot_agent_brain.session.conversation_memory import ConversationMemory
from robot_agent_brain.session.dialogue_state import DialogueState
from robot_agent_brain.web.gateway import durable_json
from robot_agent_brain.web.protocol import loopback_url
from robot_agent_brain.web.service import AgentService


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def sha(value):
    return hashlib.sha256(value).hexdigest()


def group(name):
    if name.startswith("stress_"):
        return "stress"
    match = re.fullmatch(r"continuity-(EN-)?([BCD])\d+", name)
    return (match[1] or "") + match[2] if match else "basic"


def split_cases(cases):
    applicable, excluded, seen = [], {}, set()
    for case in cases:
        name = case["id"]
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", name) or name in seen or not case["turns"]:
            raise ValueError(f"Invalid or duplicate case ID / empty dialogue: {name!r}")
        seen.add(name)
        callbacks = [t[0] for t in case["turns"] if t[0].startswith("@")]
        if callbacks:
            excluded[name] = {"callbacks": callbacks, "reason": "real-device submission or control feedback"}
        else:
            applicable.append(case)
    return applicable, excluded


def counts(cases):
    n = sum(len(c["turns"]) for c in cases)
    return {"cases": len(cases), "utterances": n, "transitions": n - len(cases)}


def scene_links(folder):
    """Only link the independently mapped simulator cases. Never ingest their objects."""
    result = {}
    for suite in ("carried", "projected"):
        path = folder / suite / "gold.json"
        if path.is_file():
            rows = read(path)
            for key, row in rows.get("cases", rows).items():
                result[row["id"]] = {"suite": suite, "case": key}
    return result


class RobotGrouping:
    """No classifier or inferred labels. This only joins adjacent clauses for C+D."""

    def decide(self, clauses):
        self.calls = []
        return ["robot_task"] * len(clauses)


class CachedClient:
    """Optional exact-request cache below the production validator.

    The key includes endpoint, model, system prompt, locale, all ordered JSON
    fields, schema, budgets and projected memory. Never match on user text.
    Only a previously validated answer is written, and every hit is re-parsed.
    """

    def __init__(self, http, folder):
        self.http, self.folder = http, folder
        self.hits, self.pending = {}, {}

    def post(self, url, *, headers, json, timeout):
        key = sha(encode([url, json]).encode())
        path = self.folder / (key + ".json")
        request_id = headers["X-Request-ID"]
        if path.is_file():
            entry = read(path)
            if sha(encode([entry["url"], entry["request"]]).encode()) != key:
                raise ValueError("dialogue_cache_key_mismatch")
            self.hits[request_id] = entry["request_id"]
            return httpx.Response(200, json=entry["response"], request=httpx.Request("POST", url))
        response = self.http.post(url, json=json, headers=headers, timeout=timeout)
        self.pending[request_id] = (path, url, json, response)
        return response

    def finish(self, call):
        rid = call["request_id"]
        if rid in self.hits:
            call["cached_from"] = self.hits.pop(rid)
        item = self.pending.pop(rid, None)
        if item and call.get("status") == "succeeded":
            path, url, request, response = item
            durable_json(path, {"url": url, "request": request, "request_id": rid, "response": response.json()})


class ReplayProvider(QwenHTTPProvider):
    def _call_request(self, request, *args, **kwargs):
        if request.stage != STAGE:
            raise RuntimeError(f"Unexpected model stage in C+D replay: {request.stage}")
        return super()._call_request(request, *args, **kwargs)

    def _record_evidence(self, record, payload, raw):
        # The raw diagnostic, page trace and aggregate must agree on cache use.
        if isinstance(self.client, CachedClient):
            self.client.finish(record)
        super()._record_evidence(record, payload, raw)


def make_provider(args, http, model):
    client = CachedClient(http, args.out / "cache") if args.cache else http
    provider = ReplayProvider(
        args.url,
        model,
        timeout=180,
        client=client,
        planner_max_completion_tokens=args.budget,
        fusion_router_url=args.router_url,
        fusion_router_model=args.router_model,
        fusion_router_weights=args.router_weights,
        fusion_evidence_dir=args.out / "diagnostics",
    )
    if not args.router_url:
        provider.fusion_router = RobotGrouping()
    else:
        provider.fusion_router.client = http
    return provider


def session_for(provider, folder, memory):
    # No scene or arm inventory is known. An empty arms mapping projects {}
    # instead of falsely declaring a particular gripper empty or occupied.
    session = State(
        conversation_memory=memory,
        dialogue=DialogueState(),
        scene=None,
        arm_states=State(arms={}),
        pipeline=State(asset_catalog=None),
        sync_state="synchronized",
        pending_execution_request=None,
        pending_step_ledger=[],
        last_recovery_evidence=None,
    )
    app = State(
        provider=provider,
        get_session=lambda _: session,
        _save_session=lambda _: None,
        store=State(directory=lambda _: folder),
    )
    config = State(
        context_mode="v3",
        conversation_recovery_enabled=True,
        conversation_recovery_max_failed_user_turns=5,
        execution_enabled=False,
    )
    return session, State(app=app, config=config, progress={})


def disposition(expected):
    """Same generic post-decision history as dialogue_replay.py (V2)."""
    if any(s in expected for s in ("needs_clarification", "target_not_visible", "unsupported")):
        return {
            "outcome": "clarification_required",
            "executed": False,
            "error": {"code": "grounding_ambiguous"},
            "clarification_question": "请进一步说明对象或目标。",
        }
    return {"outcome": "plan_ready", "executed": False}


def check_memory(memory, owner):
    """Enforce isolation before a restored prefix is allowed into any prompt."""
    if any(t.session_id != owner for t in memory.recent_turns):
        raise ValueError("Checkpoint session mismatch")
    if (
        memory.goals.confirmed
        or memory.goals.predictions
        or any(
            t.executed or t.scene_before or t.scene_after or any(f.roles for f in t.context_facts)
            for t in memory.recent_turns
        )
        or any(p.bindings or p.canonical or p.grants or p.roles for p in memory.pending_context)
    ):
        raise ValueError("Unexpected authority in a language-only replay")


def replay_turn(session, service, name, index, item):
    text, expected = item[:2]
    language = "zh-CN" if re.search("[\u3400-\u9fff]", text) else "en-US"
    req = State(
        command=text, language=language, change_kind="scene_edit", sessionID=name, clientRequestID=f"{name}-{index}"
    )
    provider = service.app.provider
    session.fusion_context = {"predictions": []}
    decision = effective = injected = error = None
    started = time.perf_counter()
    with provider.web_task(req.clientRequestID), responding_in(language):
        try:
            reply = AgentService._maybe_recover(service, session, req)
            if isinstance(reply, str):
                run = session.fusion_context["cd"]
                # Verify the immutable no-scene snapshot, then activate only
                # the language ledger. Never call start(), U or a step runner.
                run.verify(session, None)
                AgentService.decomposition(service, req, session)
                req.command = effective = reply
                result = disposition(expected)
                injected = result["outcome"]
            else:
                result = reply
        except (ValueError, QwenProviderError) as exc:
            error = {"code": getattr(exc, "code", type(exc).__name__), "message": str(exc)}
            result = {"outcome": "failed", "error": error, "executed": False}
        run = session.fusion_context.get("cd")
        if run:
            decision = run.decision.intent
        calls = list(provider.calls)
        if any(c.get("evidence_error") for c in calls):
            raise RuntimeError(f"Cannot persist model evidence for {req.clientRequestID}")
        pages = list(provider.last_decomposition_pages)
        meta = AgentService._record_conversation_turn(service, req, index, result, None, False, raw_user_command=text)
        if not meta:
            raise RuntimeError(service.progress)
    # Exercise the same typed, bounded conversation projection after every turn.
    memory = session.conversation_memory = ConversationMemory.model_validate_json(
        session.conversation_memory.model_dump_json()
    )
    check_memory(memory, name)
    goal = memory.goals
    return {
        "index": index,
        "user": text,
        "original_expected": expected,
        "language": language,
        "intent": decision,
        "effective": effective,
        "language_reply": result.get("reply"),
        "error": error,
        "service_error": None if injected else result.get("error"),
        "fixture_disposition": injected,
        "goal_id": goal.goal_id,
        "current_goal": goal.current_goal,
        "lifecycle": goal.lifecycle,
        "queued": list(goal.queued_goals),
        "remaining": list(goal.remaining),
        "pending": [p.model_dump(mode="json", exclude_defaults=True) for p in memory.pending_context],
        "before": run.snapshot.memory if run else None,
        "cd": run.trace() if run else None,
        "calls": calls,
        "pages": pages,
        "seconds": time.perf_counter() - started,
    }


def checkpoint(folder, name, index):
    return folder / "cases" / name / "checkpoints" / f"{index}.json"


def load_checkpoint(folder, case, index):
    data = read(checkpoint(folder, case["id"], index))
    if data["case"] != case["id"] or data["prefix"] != case["turns"][:index] or data["turn"]["index"] != index:
        raise ValueError("Checkpoint does not match the source case and preceding turns")
    memory = ConversationMemory.model_validate(data["memory"])
    check_memory(memory, case["id"])
    if (
        not memory.recent_turns
        or memory.recent_turns[-1].turn_id != f"web-{index}"
        or data["turn"]["user"] != memory.recent_turns[-1].raw_user_text
        or [data["turn"]["user"], data["turn"]["original_expected"]] != case["turns"][index - 1][:2]
    ):
        raise ValueError("Checkpoint session or turn mismatch")
    return memory, data["turn"]


def scenario(case, provider, out, *, through=None, prefix=None, resume=False):
    name = case["id"]
    start = through if prefix else 1
    previous = None
    memory = ConversationMemory()
    if prefix:
        memory, previous = load_checkpoint(prefix, case, start - 1)
    session, service = session_for(provider, out / "cases" / name, memory)
    records = []
    for index in range(start, (through or len(case["turns"])) + 1):
        path = checkpoint(out, name, index)
        if resume and path.is_file():
            session.conversation_memory, record = load_checkpoint(out, case, index)
        else:
            record = replay_turn(session, service, name, index, case["turns"][index - 1])
            # Infrastructure failure is resumable. It must not feed a made-up
            # clarification into all the remaining turns of this conversation.
            if record["error"] and (
                record["error"]["code"] == "router_unavailable"
                or any(c["stage"] == STAGE and c.get("http_status") != 200 for c in record["calls"])
            ):
                durable_json(path.with_suffix(".interrupted.json"), record)
                raise RuntimeError(f"Interrupted at {name}:{index}, resume after checking diagnostics")
            durable_json(
                path,
                {
                    "case": name,
                    "prefix": case["turns"][:index],
                    "turn": record,
                    "memory": session.conversation_memory.model_dump(mode="json"),
                },
            )
        records.append(record)
    return {"case": name, "previous": previous, "turns": records}


# Everything below this point is offline evaluation. No annotations, tags or
# inferred roles are available to the provider, dispatcher or memory builder.
NOT_EXECUTED = r"尚未执行|还未执行|没有执行|not (?:been )?executed|hasn.t been executed|no robot motion was executed"
DIRECTIONS = {
    "right_of": r"右|right",
    "left_of": r"左|left",
    "behind": r"后|背|behind|back|rear",
    "front_of": r"前|front",
}
MARKERS = {
    **DIRECTIONS,
    "Close:": r"关|合|推回|close|shut",
    "Pour": r"倒|倾|pour",
    "PickandPlace:": (
        r"放|送|转|搬|收|拿|摆|装|移|挪|塞|丢|投|put|transfer|place|move|drop|into|pack|"
        r"store|bring|set|lay|sort|load|stack|organize"
    ),
    "Pick:": r"拿|取|夹|抓|拾|提|pick|grab|lift|grasp|hold|take",
}


def distances(text):
    cm = set()
    for m in LENGTH.finditer(text):
        try:
            value, unit = quoted_length(m.group())
        except ValueError:
            continue
        cm.add(round(100 * value * UNITS[unit][0], 6))
    return cm


def language_mark(turn, previous):
    """Comparable V2 language markers, never a task-success verdict.

    Normalize renamed intents and V3's English negative status template. This
    deliberately retains V2's coarse action-marker test. Recheck both versions
    below rather than granting stronger semantics to a historical "ok".
    """
    tag = {"clarify": "ask", "continue": "refine"}.get(turn["intent"], turn["intent"])
    text = " ".join([turn["effective"] or "", *turn["queued"]]).strip()
    expected, reply = turn["original_expected"], turn["language_reply"] or ""
    if tag == "status":
        if not re.search(NOT_EXECUTED, reply, re.IGNORECASE):
            return "check"
        return "ok" if expected.startswith("status:") else "status"
    if expected == "cancelled":
        return "ok" if tag == "cancel" and not text else "check"
    if expected.startswith("needs_clarification"):
        if tag == "ask" and reply and not text:
            return "ok"
        if previous["intent"] == "cancel" and tag == "new_task" and text == turn["user"]:
            return "fresh"
        return "partial" if tag in ("revise", "refine") and text else "check"
    if not text or tag not in ("revise", "refine", "new_task", "append") or turn["error"]:
        return "check"
    if {int(n) for n in re.findall(r"\b(\d+)cm\b", expected)} - distances(text):
        return "check"
    if any(key in expected and not re.search(pattern, text, re.IGNORECASE) for key, pattern in MARKERS.items()):
        return "check"
    if (
        ":inside:" in expected
        and "Close:" not in expected
        and re.search(r"关上|关掉|关抽屉|close the drawer", text, re.IGNORECASE)
    ):
        return "check"
    if "PickandPlace" in expected and tag in ("append", "revise") and text == turn["user"]:
        return "check"
    return "ok"


# Human-readable labels in semantic_204 are fixture-specific (apple_A is
# right in f008 but left in f009). These are language probes, NOT a mapping
# to simulator instance IDs. An absent literal or paraphrase needs review.
ALIASES = {
    "apple": "苹果|apple",
    "banana": "香蕉|banana",
    "bottle": "瓶|bottle",
    "cube": "方块|cube",
    "cup": "杯|cup",
    "tray": "托盘|tray",
    "basket": "篮|basket",
    "cabinet": "柜|cabinet",
    "baseball": "棒球|baseball",
    "杯子": "杯|mug|cup",
    "勺子": "勺|spoon",
    "叉子": "叉|fork",
    "盘子": "盘|plate",
    "罐子": r"罐|\bcan\b",
    "袋子": "袋|bag",
    "苹果": "苹果|apple",
    "香蕉": "香蕉|banana",
    "刷子": "刷|brush",
    "毛巾": "毛巾|towel",
    "锅": "锅|pot",
    "球": "球|ball",
    "碗": "碗|bowl",
    "抽屉": "抽屉|drawer",
    "微波炉": "微波炉|microwave",
    "柜子": "柜|cabinet",
    "保鲜盒": "保鲜盒|food container",
    "水瓶": "水瓶|water bottle",
    "海绵": "海绵|sponge",
    "玉米": "玉米|corn",
    "土豆": "土豆|potato",
    "红椒": "红.{0,3}椒|red pepper",
    "鸭子": "鸭|duck",
    "积木": "积木|block",
    "玩偶": "玩偶|玩具|toy",
    "黄瓜": "黄瓜|cucumber",
    "巧克力": "巧克力|chocolate",
    "铲子": "铲|餐具",
    "绿菜": "绿.{0,3}菜",
    "绿块": "绿.{0,3}方块",
    "蓝块": "蓝.{0,3}方块",
    "饮料罐": "罐|can",
    "零食袋": "零食袋|snack bag",
    "条形包装": "条形包装|bar",
    "绿袋": "绿.{0,6}(?:袋|零食)|green (?:snack )?bag",
    "蓝袋": "蓝.{0,5}(?:包|袋)|blue (?:snack bag|one)",
    "棕袋": "棕.{0,4}袋|brown bag",
    "黄刀": "黄.{0,5}刀",
    "蓝叉": "蓝.{0,5}叉",
    "红勺": "红.{0,5}勺|red.{0,12}spoon",
    "红色香肠": "红.{0,3}香肠",
    "红罐": "红.{0,6}罐|red can",
    "蓝罐": r"(?:蓝|blue).{0,12}?(?:罐|\bcan\b)",
    "绿罐": r"(?:绿|green).{0,12}?(?:罐|\bcan\b)",
    "橙球": "橙.{0,4}球",
    "粉球": "粉.{0,4}球",
    "白碗": "白.{0,4}碗|white bowl",
    "上层抽屉": "上.{0,6}抽屉|top drawer",
    "中层抽屉": "中.{0,6}抽屉",
    "下层抽屉": "(?:下|底).{0,6}抽屉",
}
SELECTORS = {
    "苹果甲": ("苹果", "左"),
    "苹果乙": ("苹果", "右"),
    "杯甲": ("杯子", "左"),
    "杯丁": ("杯子", "右"),
    "左瓶": ("瓶", "左"),
    "右瓶": ("瓶", "右"),
    "左勺": ("勺子", "左"),
    "右勺": ("勺子", "右"),
    "左盘": ("盘子", "左"),
    "右盘": ("盘子", "右"),
    "左碗": ("碗", "左"),
    "右碗": ("碗", "右"),
}


def noun(label, photo, *, collective=False):
    base, _, suffix = label.partition("_")
    base, side = SELECTORS.get(label, (base, None))
    if base == "apple" and suffix:
        side = {"fixture:f008": {"A": "右", "B": "左"}, "fixture:f009": {"A": "左", "B": "中", "C": "右"}}.get(
            photo, {}
        ).get(suffix)
    if base == "cube":
        side = {"A": "左", "C": "右"}.get(suffix)
    name = ALIASES.get(base, re.escape(base))
    if side is None or collective:
        return name
    prefix = {"左": "左|left", "右": "右|right", "中": "中间|middle"}[side]
    return rf"(?:{prefix})[^，。；,;]{{0,18}}?(?:{name})"


def probes(expected, text, photo):
    """Flag missing evidence, stale suffixes, duplicate goals and changed order.

    Independent text checks cannot recover visual sets or implicit prerequisites
    such as an Open action required only by a particular drawer's initial state.
    Alternatives separated by | are respected, ~ allows member permutations.
    """
    unordered = expected.startswith("~")
    actions = [a.split(":") for a in expected.removeprefix("~").split(",")]
    if any(
        len(a) < (4 if a[0] == "PickandPlace" else 3 if a[0].startswith("Pour") else 2)
        or a[0] not in {"Pick", "PickandPlace", "Pour", "PourWater", "Open", "Close"}
        for a in actions
    ):
        return ["unscored_annotation"]
    moves = [a for a in actions if a[0] == "PickandPlace"]
    reasons = []
    positions = []
    subjects = [a[1] for a in moves]
    same_kind = [noun(s, photo, collective=True) for s in subjects]
    for action in actions:
        kind, label = action[:2]
        if kind in ("Open", "Close"):
            continue  # Opening can be inferred only after scene binding.
        key = noun(label, photo, collective=True)
        plural = (
            unordered
            and same_kind.count(key) > 1
            and not all(re.search(noun(s, photo), text, re.IGNORECASE) for s in subjects)
        )
        match = re.search(noun(label, photo, collective=plural), text, re.IGNORECASE)
        if not match:
            reasons.append("subject:" + label)
        if plural and not re.search(r"两|2|都|全部|除|both|two|other|all", text, re.IGNORECASE):
            reasons.append("quantity:" + label)
        if kind == "PickandPlace" and match:
            positions.append(match.start())
        target = action[3] if kind == "PickandPlace" else action[2] if kind.startswith("Pour") else None
        if target and not re.search(noun(target, photo), text, re.IGNORECASE):
            reasons.append("destination:" + target)
    if not unordered and len(positions) > 1:
        if any(a >= b for a, b in pairwise(positions)):
            reasons.append("subject_order")
        # Test an ordered pair's role assignments within its own clauses.
        elif len(moves) == 2:
            for move, start, end in zip(moves, positions, [positions[1], len(text)], strict=True):
                clause = text[start:end]
                if move[2] in DIRECTIONS and not re.search(DIRECTIONS[move[2]], clause, re.IGNORECASE):
                    reasons.append("relative_placement:" + move[1])
                if moves[0][3] != moves[1][3] and not re.search(noun(move[3], photo), clause, re.IGNORECASE):
                    reasons.append("placement_target:" + move[1])
    if len(moves) == 1:
        relation = moves[0][2]
        if relation in DIRECTIONS:
            # Avoid counting "然后" or a source selector as a landing.
            basis = re.search(noun(moves[0][3], photo), text, re.IGNORECASE)
            span = text[basis.end() :] if basis and not re.search("[a-z]", text, re.IGNORECASE) else text
            if not re.search(DIRECTIONS[relation], span.replace("然后", ""), re.IGNORECASE):
                reasons.append("landing:" + relation)
        elif relation == "on" and not re.search(r"上|on\b|onto\b", text, re.IGNORECASE):
            reasons.append("landing:on")
        elif relation == "inside" and not re.search(r"进|入|里|内|收|装|\bin(?:to|side)?\b", text, re.IGNORECASE):
            reasons.append("landing:inside")
    cm = {int(n) for n in re.findall(r":(\d+)cm", expected)}
    if distances(text) != cm:
        reasons.append("distance")
    stripped = re.sub(
        r"(?:别|不要|不用|无需|不必|不再|不)再?关|(?:do not|don't|never) (?:close|shut)", "", text, flags=re.IGNORECASE
    )
    closes = list(re.finditer(r"关(?:上|掉|好|闭|门|抽屉|柜门)?|推回|\b(?:close|shut)\b", stripped, re.IGNORECASE))
    if len(closes) != sum(a[0] == "Close" for a in actions):
        reasons.append("close_count")
    if closes and positions and closes[-1].start() < max(positions):
        reasons.append("close_order")
    placements = re.findall(r"放[进在到入]|(?:put|place)\b", text, re.IGNORECASE)
    if len(placements) > len(moves):
        reasons.append("repeated_placement" if moves else "unexpected_placement")
    return list(dict.fromkeys(reasons))


def evaluate(case, current, previous):
    index = current["index"]
    item = case["turns"][index - 1]
    options = item[2] if len(item) > 2 else {}
    expected = item[1]
    marker = language_mark(current, previous)
    previous_id, goal_id = previous["goal_id"], current["goal_id"]
    link = ("same" if previous_id == goal_id else "new") if previous_id and goal_id else None
    details = {
        "mark": marker,
        "intent": current["intent"],
        "effective": current["effective"],
        "reply": current["language_reply"],
        "goal_link": link,
    }

    def verdict(tag, *reasons):
        return dict(details, assessment=tag, reasons=list(reasons))

    if current.get("cd") is None and "cd" in current:
        return verdict("error", "no_validated_cd")
    if current.get("error") and current["intent"] not in ("ask", "clarify"):
        return verdict("error", "decision_failure")
    if current.get("service_error") and current["service_error"].get("code") != "context_needs_clarification":
        return verdict("blocked", current["service_error"].get("code"))
    if current["intent"] == "status" and marker == "check":
        return verdict("mismatch", "unexecuted_status_not_confirmed")
    if options.get("photo"):
        if marker == "status" and re.search(r"执行|做完|already|done", item[0], re.IGNORECASE):
            return verdict("protocol_difference", "simulator_reports_unexecuted_plan_after_view_change")
        if marker == "status":
            return verdict("mismatch", "status_instead_of_referent_request")
        return verdict("needs_scene", "photo_change_unobserved")
    if expected == "cancelled":
        if (
            marker != "ok"
            or current["lifecycle"] != "cancelled"
            or current.get("pending")
            or current["current_goal"]
            or current.get("remaining")
        ):
            return verdict("mismatch", "cancel_not_cleared")
    elif expected.startswith("status:"):
        if (
            current["intent"] != "status"
            or marker != "ok"
            or current["effective"]
            or current["current_goal"] != previous["current_goal"]
        ):
            return verdict("mismatch", "unexecuted_status_or_preserved_goal_missing")
    elif expected.startswith("needs_clarification"):
        if previous["intent"] == "cancel":
            if marker == "fresh":
                return verdict("needs_scene", "unresolved_fragment_deferred_to_downstream")
            if marker != "ok":
                return verdict("mismatch", "cancelled_goal_reused_or_no_question")
        else:
            return verdict("needs_scene", "second_role_disambiguation")
    else:
        if not current["effective"]:
            return verdict("review", "no_actionable_revision")
        photo = case.get("photo")
        for turn in case["turns"][:index]:
            if len(turn) > 2:
                photo = turn[2].get("photo", photo)
        text = " ".join([current["effective"], *current["queued"]])
        alternatives = [probes(alt, text, photo) for alt in expected.split("|")]
        notes = min(alternatives, key=len)
        # Review an older subject still present in the rewritten command
        # (including explicit exclusions which cannot be graded by presence).
        old = set(re.findall(r"PickandPlace:([^:,|]+)", previous["original_expected"]))
        new = set(re.findall(r"PickandPlace:([^:,|]+)", expected))
        if new and len(new) < len(old):
            for label in sorted(old - new):
                if re.search(noun(label, photo), text, re.IGNORECASE):
                    notes.append("previous_subject_still_named:" + label)
        if marker != "ok":
            notes.append("v2_marker_missing")
        cd = current.get("cd") or {}
        if cd.get("decision", {}).get("change"):
            notes.append("structural_patch_needs_typed_review")
        if notes:
            return verdict("review", *notes)
    if options.get("task_link") and options["task_link"] != link:
        if link == "new" and current["intent"] == "new_task" and current["effective"] == item[0]:
            return verdict("protocol_difference", "standalone_goal_has_new_id")
        return verdict("review", "goal_link_differs")
    return verdict("language_evidence")


def jsonlines(path):
    with path.open(encoding="utf-8") as stream:
        return [json.loads(line) for line in stream if line.strip()]


def baseline(path, cases):
    """Join by ID and 1-based turn. V2's published idx is not source order."""
    if path is None:
        return {}, {}
    records = jsonlines(path / "prompts.jsonl")
    labels = read(path / "language_check.json")
    runs = {rec["case"]: rec for rec in records}
    gold = {(r["case"], r["turn"]): r for r in labels}
    keys = {(c["id"], n) for c in cases for n in range(2, len(c["turns"]) + 1)}
    if (
        len(records) != len(runs)
        or len(gold) != len(labels)
        or keys != set(gold)
        or set(runs) != {c["id"] for c in cases}
    ):
        raise ValueError("V2 cases / transition keys differ, or contain duplicates")
    for case in cases:
        name = case["id"]
        for n, (raw, actual) in enumerate(zip(case["turns"], runs[name]["turns"], strict=True), 1):
            if actual["index"] != n or raw[:2] != [actual["user"], actual["original_expected"]]:
                raise ValueError(f"V2 source mismatch at {name}:{n}")
            if n > 1:
                row = gold[name, n]
                if (
                    raw[:2] != [row["user"], row["original_expected"]]
                    or row["target"] != actual["effective"]
                    or row["intent"] != actual["intent"]
                ):
                    raise ValueError(f"V2 annotation mismatch at {name}:{n}")
    return runs, gold


def paired_rows(selected, v2, gold, v3, *, through=None):
    rows = []
    for case in selected:
        name = case["id"]
        if v3:
            record = v3[name]
            first = through if record.get("previous") else 1
            numbers = list(range(first, (through or len(case["turns"])) + 1))
            if [t["index"] for t in record["turns"]] != numbers:
                raise ValueError(f"Incomplete or duplicate V3 turns for {name}")
            for t in [record.get("previous"), *record["turns"]]:
                if t and [t["user"], t["original_expected"]] != case["turns"][t["index"] - 1][:2]:
                    raise ValueError(f"V3 source mismatch at {name}:{t['index']}")
        for n in [through] if through else range(2, len(case["turns"]) + 1):
            if n == 1:
                continue
            raw = case["turns"][n - 1]
            row = {
                "case": name,
                "turn": n,
                "group": group(name),
                "user": raw[0],
                "previous": case["turns"][n - 2][0],
                "original_expected": raw[1],
                "options": raw[2] if len(raw) > 2 else {},
            }
            for version, runs in (("v2", v2), ("v3", v3)):
                if not runs:
                    continue
                record = runs[name]
                turns = {t["index"]: t for t in record["turns"]}
                current = turns[n]
                previous = turns.get(n - 1) or record["previous"]
                if raw[:2] != [current["user"], current["original_expected"]] or previous["index"] != n - 1:
                    raise ValueError(f"Invalid {version} turn or prefix at {name}:{n}")
                row[version] = evaluate(case, current, previous)
                if version == "v2":
                    orig = gold[name, n]
                    row[version].update(published=orig["result"], published_idx=orig["idx"])
                else:
                    history = current.get("before") or {}
                    trace = current.get("cd") or {}
                    row[version].update(
                        steps=trace.get("steps", []),
                        error=current.get("error"),
                        prior_steps=history.get("remaining_steps", []),
                        prior_status=history.get("task_status"),
                        attempts=[
                            {
                                "path": f"diagnostics/{c['stage']}/{c['request_id']}.json",
                                "error": c.get("error") or c.get("route_error"),
                                "cached_from": c.get("cached_from"),
                            }
                            for c in current["calls"]
                        ],
                    )
            rows.append(row)
    return rows


def cost(records, through, *, transitions=False):
    """Count attempts from raw traces. The V2 history hook excludes D."""
    turns = [
        t
        for rec in records.values()
        for t in rec["turns"]
        if (not through or t["index"] == through) and (not transitions or t["index"] > 1)
    ]
    calls = [c for t in turns for c in t["calls"]]
    actual = [c for c in calls if not c.get("cached_from")]
    large = [c for c in actual if c["stage"] != "decision_router"]
    uncached = sorted(t["seconds"] for t in turns if not any(c.get("cached_from") for c in t["calls"]))
    tokens = {
        key: sum((c.get("usage") or {}).get(key, 0) for c in large) for key in ("prompt_tokens", "completion_tokens")
    }
    return {
        "utterances": len(turns),
        "stages": Counter(c["stage"] for c in actual),
        "cache_hits": len(calls) - len(actual),
        "large_model_attempts": len(large),
        "mean_large_model_attempts": len(large) / len(turns) if turns else None,
        "tokens": tokens,
        "missing_usage": sum(not c.get("usage") for c in large),
        "uncached_utterances": len(uncached),
        "median_s": statistics.median(uncached) if uncached else None,
        "p95_s": uncached[math.ceil(0.95 * len(uncached)) - 1] if uncached else None,
    }


def verify_requests(folder, records):
    """Check that every attempt points to the original request for this turn."""
    seen = set()
    checked = Counter()
    for name, record in records.items():
        for t in record["turns"]:
            for call in t["calls"]:
                stage, rid = call["stage"], call["request_id"]
                if stage not in {STAGE, "decision_router"} or rid in seen or not re.fullmatch("[a-f0-9]{32}", rid):
                    raise ValueError("Unexpected model stage or duplicate attempt ID")
                seen.add(rid)
                path = folder / "diagnostics" / stage / (rid + ".json")
                packet = read(path)
                if (
                    packet["task_id"] != f"{name}-{t['index']}"
                    or packet["call"]["request_id"] != rid
                    or packet["call"]["stage"] != stage
                ):
                    raise ValueError(f"Wrong raw evidence for {name}:{t['index']}")
                if stage == STAGE:
                    payload = json.loads(packet["request"]["messages"][-1]["content"])
                    if (
                        payload["current_input"] != t["user"]
                        or payload["memory"].get("references")
                        or payload["memory"].get("holding")
                        or (t["before"] is not None and payload["memory"] != t["before"])
                    ):
                        raise ValueError(f"Wrong projected language input for {name}:{t['index']}")
                if source := call.get("cached_from"):
                    # The process may have stopped after persisting the original
                    # diagnostic and before checkpointing its turn.
                    if not re.fullmatch("[a-f0-9]{32}", source) or source == rid:
                        raise ValueError("Missing source request for cache hit")
                    original = read(path.with_name(source + ".json"))
                    if (
                        original["call"].get("status") != "succeeded"
                        or original["request"] != packet["request"]
                        or original["response"] != packet["response"]
                    ):
                        raise ValueError("The cached request or response differs from the original")
                checked[stage] += 1
    return checked


def cd_audit(records, through):
    """Recheck serialized evidence. Span coverage alone says nothing about semantic splitting."""
    totals = Counter()
    prompts = Counter()
    for rec in records.values():
        for t in rec["turns"]:
            if through and t["index"] != through:
                continue
            totals["turns"] += 1
            calls = [c for c in t["calls"] if c["stage"] == STAGE]
            prompts.update(c["prompt_sha256"] for c in calls)
            totals["multiple_attempts_or_pages"] += len(calls) > 1
            if not t["cd"]:
                totals["no_validated_decision"] += 1
                continue
            totals["validated_decisions"] += 1
            decision = t["cd"]["decision"]
            steps = decision.get("steps")
            if not steps:
                totals["non_step_decisions"] += 1
                continue
            totals["step_decisions"] += 1
            totals["compiled"] += bool(t["effective"])
            totals["multi_step_inputs"] += len(steps) > 1
            totals["multi_pending_inputs"] += len(t["before"]["remaining_steps"]) > 1
            try:
                spans = source_spans(t["user"], [Clause(instruction=s["source_text"]) for s in steps], 0)
                if source_complete(t["user"], spans[-1][1]) and spans == [tuple(s["source_span"]) for s in steps]:
                    totals["complete_source_coverage"] += 1
            except (ValueError, KeyError, TypeError):
                continue
    return {**totals, "prompt_sha256": prompts}


def summarize(rows, v2, v3, through):
    labels = [r["original_expected"] for r in rows]
    result = {
        "transitions": len(rows),
        "annotations": {
            "action": sum(any(action in s for action in ("Pick", "Pour")) for s in labels),
            "clarification": sum(s.startswith("needs_clarification") for s in labels),
            "status": sum(s.startswith("status:") for s in labels),
            "cancel": labels.count("cancelled"),
            "goal_links": Counter(r["options"].get("task_link", "unspecified") for r in rows),
            "unobserved_photo_changes": sum("photo" in r["options"] for r in rows),
            "unverified_open_prerequisites": sum("Open:" in s for s in labels),
        },
    }
    for version, records in (("v2", v2), ("v3", v3)):
        if not records:
            continue
        data = [r[version] for r in rows]
        result[version] = {
            "markers": Counter(d["mark"] for d in data),
            "assessment": Counter(d["assessment"] for d in data),
            "intents": Counter(d["intent"] or "invalid" for d in data),
            "groups": {
                g: Counter(r[version]["assessment"] for r in rows if r["group"] == g)
                for g in sorted({r["group"] for r in rows})
            },
            "cost": cost(records, through),
            "transition_cost": cost(records, through, transitions=True),
        }
        if version == "v2":
            result["v2"].update(
                published=Counter(d["published"] for d in data),
                marker_drift=sum(d["published"] != d["mark"] for d in data),
            )
        else:
            result["v3"]["cd"] = cd_audit(records, through)
            result["v3"]["blocked_by"] = Counter(d["reasons"][0] for d in data if d["assessment"] == "blocked")
            if through:
                result["v3"]["including_setup_cost"] = cost(records, None)
    if v2 and v3:
        result["paired"] = {
            key: Counter(r["v2"][key] + " -> " + r["v3"][key] for r in rows) for key in ("mark", "assessment")
        }
    return result


def arguments(argv):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("source", type=Path, help="Frozen real-device cases.json / semantic_204.json")
    p.add_argument("out", type=Path)
    p.add_argument("--baseline", type=Path, help="V2 run directory with prompts.jsonl and language_check.json")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--url", "--base-url", type=loopback_url, help="Local Qwen /v1 endpoint, enables inference")
    mode.add_argument("--dry-run", action="store_true", help="Only verify scope, expectations and V2 (default)")
    mode.add_argument("--audit", action="store_true", help="Regrade a completed run locally, preserving raw logs")
    p.add_argument("--model", help="Default: discover ID from the local /models endpoint")
    p.add_argument("--budget", type=int, default=4096)
    p.add_argument("--router-url", type=loopback_url, help="Optional local JEV endpoint for C+D plus routing")
    p.add_argument("--router-model", default="Qwen3-1.7B")
    p.add_argument("--router-weights", type=Path)
    p.add_argument("--cache", action="store_true", help="Reuse validated answers to identical CD wire requests")
    p.add_argument("--resume", action="store_true", help="Resume from completed turn checkpoints in out")
    p.add_argument("--group", action="append", choices=["basic", "B", "C", "D", "EN-B", "EN-C", "EN-D", "stress"])
    p.add_argument("--only", type=re.compile, help="Regex on case ID, for example ^apple_")
    p.add_argument("--turn", help="One CASE:N (1-based). Replay the prefix, or load it via --prefix.")
    p.add_argument("--prefix", type=Path, help="Existing V3 run providing the prior checkpoint for --turn")
    args = p.parse_args(argv)
    if args.router_weights and not args.router_url:
        p.error("--router-weights requires --router-url")
    if args.prefix and not args.turn:
        p.error("--prefix requires --turn")
    if args.audit and (args.only or args.group or args.turn or args.resume):
        p.error("--audit uses the completed run's selection")
    if args.budget < 1:
        p.error("--budget must be positive")
    return args


def main(argv=None):
    args = arguments(argv)
    cases = read(args.source)
    source_hash = sha(args.source.read_bytes())
    applicable, excluded = split_cases(cases)
    out = args.out
    scope_file = out / "scope.json"
    through = None
    v3 = {}
    if args.audit:
        scope = read(scope_file)
        if scope["source_sha256"] != source_hash or scope["mode"] != "inference":
            raise ValueError("Source changed or no live replay to audit")
        args.baseline = args.baseline or (Path(scope["baseline"]) if scope["baseline"] else None)
        selected = [c for c in applicable if c["id"] in scope["language_goals"]]
        through = scope["through"]
        records = jsonlines(out / "prompts.jsonl")
        if [r["case"] for r in records] != scope["language_goals"]:
            raise ValueError("Incomplete or mismatched replay, use --resume before --audit")
        v3 = {r["case"]: r for r in records}
    else:
        selected = [
            c
            for c in applicable
            if (not args.group or group(c["id"]) in args.group) and (not args.only or args.only.search(c["id"]))
        ]
        if args.turn:
            case_id, _, number = args.turn.rpartition(":")
            selected = [c for c in selected if c["id"] == case_id]
            through = int(number)
            if not selected or not 1 <= through <= len(selected[0]["turns"]) or (args.prefix and through == 1):
                raise ValueError("Select one applicable case and a valid 1-based turn")
        if not selected:
            raise ValueError("No applicable cases selected")
        links = scene_links(args.source.parent)
        selected_counts = (
            counts(selected) if through is None else {"cases": 1, "utterances": 1, "transitions": int(through > 1)}
        )
        scope = {
            "mode": "inference" if args.url else "dry-run",
            "source_sha256": source_hash,
            "total": len(cases),
            "eligible": counts(applicable),
            "pending": excluded,
            "groups": {
                g: counts([c for c in applicable if group(c["id"]) == g])
                for g in sorted({group(c["id"]) for c in applicable})
            },
            "language_goals": [c["id"] for c in selected],
            "through": through,
            "selected": selected_counts,
            "prefix": str(args.prefix.resolve()) if args.prefix else None,
            "setup_turns": through - 1 if through and not args.prefix else 0,
            "scene_links": {c["id"]: links[c["id"]] for c in selected if c["id"] in links},
            "baseline": str(args.baseline.resolve()) if args.baseline else None,
            "router": args.router_url or "stub:group_as_robot_task",
            "model": args.model,
            "url": args.url,
            "budget": args.budget,
            "cache": args.cache,
            "router_model": args.router_model if args.router_url else None,
            "router_weights_sha256": sha(args.router_weights.read_bytes()) if args.router_weights else None,
            "boundary": [
                "C+D language only. Prior generic disposition is attached after the model decision.",
                "No photo, scene, arm, granted instance, U result, lease, execution or task-success score.",
                "No typed U means no canonical amendments. Unmerged pending suffixes remain visible.",
                "V2 markers are coarse. language_evidence means checked text features only.",
                "Task link compares simulator goal IDs. Cross-system policy differences are separate.",
                "V2 timing covers recovery/follow-up only. V3 includes decomposition and optional JEV.",
            ],
        }
    old, gold = baseline(args.baseline, applicable)
    v2 = {c["id"]: old[c["id"]] for c in selected} if old else {}
    if not args.audit:
        if scope_file.exists() and not args.resume:
            raise ValueError("Use a new output directory or --resume for the same trial")
        if args.url and not args.model:
            with httpx.Client(trust_env=False, timeout=30) as http:
                scope["model"] = http.get(args.url + "/models").raise_for_status().json()["data"][0]["id"]
        if scope_file.exists() and read(scope_file) != scope:
            raise ValueError("Refusing to mix different trials on resume")
        durable_json(scope_file, scope)
        if args.url:
            with (
                httpx.Client(trust_env=False, timeout=180) as http,
                (out / "prompts.jsonl").open("w", encoding="utf-8") as stream,
            ):
                provider = make_provider(args, http, scope["model"])
                for i, case in enumerate(selected, 1):
                    rec = scenario(case, provider, out, through=through, prefix=args.prefix, resume=args.resume)
                    v3[case["id"]] = rec
                    stream.write(encode(rec) + "\n")
                    stream.flush()
                    print(f"{i}/{len(selected)} {case['id']} {len(rec['turns'])} turns", flush=True)
    rows = paired_rows(selected, v2, gold, v3, through=through)
    summary = summarize(rows, v2, v3, through)
    if v3:
        summary["v3"]["verified_requests"] = verify_requests(out, v3)
    summary.update(
        mode=scope["mode"],
        eligible=scope["eligible"],
        selected=scope["selected"],
        setup_turns=scope.get("setup_turns", 0),
        source_sha256=source_hash,
        baseline=str(args.baseline.resolve()) if args.baseline else None,
        excluded=len(excluded),
        linked_scenes=len(scope["scene_links"]),
        router=scope["router"],
    )
    durable_json(out / ("language_check.json" if v3 else "expectations.json"), rows)
    durable_json(out / "summary.json", summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return summary


if __name__ == "__main__":
    main()
