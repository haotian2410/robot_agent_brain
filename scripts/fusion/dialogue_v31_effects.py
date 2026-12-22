"""Independently audit typed robot U effects of frozen V3.1 C+D transcripts.

    python scripts/fusion/dialogue_v31_effects.py RUN OUT --frozen STANDARD --dry-run
    python scripts/fusion/dialogue_v31_effects.py --verify OUT
    python scripts/fusion/dialogue_v31_effects.py RUN NEW --frozen STANDARD --cache-only --lock-from OUT

Only --url with --model and --model-sha256 enables local U. Supply --cache
DIRECTORY for cross-run reuse or add --cache-only to forbid any network.
Use a fresh OUT each time. --group B --group C --group D or --turn CASE:N
restricts targets. A fixed-history batch generates one sidecar per turn bucket.

The output effects.jsonl is an optional *separate* input to the frozen
review_dialogue_v31.py score --effects command. proofs/ contains both
positive and negative observations, as well as partials excluded from
the sidecar. This never claims to bind, execute or confirm anything.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import uuid
from collections import Counter, deque
from contextlib import nullcontext
from importlib.machinery import PathFinder
from importlib.util import module_from_spec
from pathlib import Path
from types import SimpleNamespace

import httpx

from robot_agent_brain.context_v3.contracts import Pending
from robot_agent_brain.context_v3.manifest import domain, edits, entry
from robot_agent_brain.context_v3.manifest.diff import Program
from robot_agent_brain.context_v3.manifest.protocol import Item, Manifest
from robot_agent_brain.context_v3.manifest.runtime import Run, Segment
from robot_agent_brain.context_v3.manifest.state import (
    PROTOCOL,
    ManifestState,
    Revision,
)
from robot_agent_brain.context_v3.manifest.view import View
from robot_agent_brain.models import fusion_domains, fusion_roles, qwen_http
from robot_agent_brain.models.qwen_http import QwenHTTPProvider, QwenProviderError
from robot_agent_brain.models.task_understanding import TaskUnderstandingRequest
from robot_agent_brain.response_language import responding_in
from robot_agent_brain.scene.colors import color_name
from robot_agent_brain.semantics import action_language
from robot_agent_brain.web.protocol import loopback_url


def sibling(name):
    spec = PathFinder.find_spec(name, [str(Path(__file__).resolve().parent), *sys.path])
    if not spec:
        raise ImportError(f"Place scripts/fusion on PYTHONPATH to import {name}")
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


single = sibling("dialogue_v31")
audit = sibling("review_dialogue_v31")
read, write, encode, sha = single.read, single.write, single.encode, audit.sha
require = audit.require
STAGE = "task_understanding"
KIND = "dialogue.typed-u.v1"
PROJECTION = "typed-u.explicit-opening.v2"


def digest(value):
    return single.sha(encode(value).encode())


def ref(path, root=None):
    return {"path": str(path.relative_to(root) if root else path), "sha256": sha(path)}


class Cache:
    """Cache exact wire requests including locale, model, schema and ordered units.

    Pin the HTTP response separately. Revalidate the original response (including
    rejected answers before a repair) on *every* hit. Never retry for a better
    grade or cache a transport failure as an answer.
    """

    def __init__(self, http, folder, model_sha256, locked=None):
        self.http, self.folder = http, folder
        self.locked = locked
        if locked is not None and http is not None:
            raise RuntimeError("A locked run cannot use HTTP")
        self.identity = {
            "format": KIND,
            "protocol": PROTOCOL,
            "wire": fusion_roles.VERSION,
            "model_sha256": model_sha256,
        }
        self.stats = Counter()
        self.receipts = {}

    def post(self, url, *, headers, json, timeout):
        rid = headers["X-Request-ID"]
        data = {**self.identity, "url": url, "request": json}
        key = digest(data)
        path = self.folder / f"{key}.json"
        if self.locked is not None:
            expected, receipt = self.locked.popleft() if self.locked else (None, None)
            if key != expected or ref(path) != receipt:
                raise RuntimeError("U request or original cache entry differs from locked run")
        if path.exists():
            entry = read(path)
            # Fail closed on a damaged cache. Never replace the first answer.
            if digest(entry["input"]) != key or digest(entry["response"]) != entry["response_sha256"]:
                raise RuntimeError(f"U cache integrity error: {path}")
            self.stats["hits"] += 1
            reply = httpx.Response(200, json=entry["response"], request=httpx.Request("POST", url))
        else:
            if self.http is None:
                self.stats["misses_offline"] += 1
                raise QwenProviderError(key, code="u_cache_miss")
            self.stats["http"] += 1
            reply = self.http.post(url, headers=headers, json=json, timeout=timeout)
            if reply.status_code != 200:
                return reply
            body = reply.json()
            if not isinstance(body, dict) or not body.get("choices"):
                return reply
            entry = {"input": data, "request_id": rid, "response": body, "response_sha256": digest(body)}
            write(path, entry)
        receipt = {**ref(path), "request_sha256": key, "response_sha256": entry["response_sha256"]}
        if entry["request_id"] != rid:
            receipt["cached_from"] = entry["request_id"]
        self.receipts[rid] = receipt
        return reply


class Provider(QwenHTTPProvider):
    def _call_request(self, request, *args, **kwargs):
        if request.stage != STAGE or request.understanding_domain != "robot_task":
            raise RuntimeError("Only robot U is allowed")
        body = json.loads(request.content)
        keys = {"instruction", "step_references", "step_units", "role_names"}
        if kwargs.get("retry_index"):
            keys.update({"previous_output", "validation_error", "explicit_actors_in_text"})
        if (
            set(body) - keys
            or body.get("step_references") != {}
            or (body.get("instruction"), body.get("step_units"), body.get("role_names")) != self.allowed
        ):
            raise RuntimeError("Unexpected robot U input")
        return super()._call_request(request, *args, **kwargs)

    def _record_evidence(self, record, payload, raw):
        if receipt := self.client.receipts.pop(record["request_id"], None):
            record["cache"] = receipt
        super()._record_evidence(record, payload, raw)


def make_provider(args, http):
    client = Cache(http, args.cache, args.model_sha256, getattr(args, "locked", None))
    provider = Provider(
        args.url,
        args.model,
        timeout=args.timeout,
        client=client,
        live_catalog=True,
        understanding_wire_format="compact_v1",
        planner_max_completion_tokens=4096,
        fusion_evidence_dir=args.out / "diagnostics",
    )
    # Select the production fusion grammar without enabling route inference.
    provider.fusion_router = SimpleNamespace(calls=[], payload=None, raw=None)
    return provider


class RobotU:
    """Isolated robot branch of BrainPipeline. Stop before catalog and binding."""

    asset_catalog = None
    assets = None

    def __init__(self, provider):
        self.provider, self.requests, self.aliases = provider, [], {}

    def understand_turn(self, instruction, *, scene, step_kind, resolved_roles, step_units=None, role_names=None):
        if scene is not None or step_kind != "robot_task" or resolved_roles != {}:
            raise RuntimeError("No scene, role grants or other routes allowed")
        req = TaskUnderstandingRequest(
            instruction=instruction,
            route_hint="robot_task",
            step_references={},
            step_units=step_units,
            role_names=role_names,
            preserve_omissions=True,
        )
        p = self.provider
        row = {"instruction": instruction, "step_units": step_units, "attempts": []}
        if role_names:
            row["role_names"] = role_names
        self.requests.append(row)
        p.allowed = (instruction, step_units, role_names)
        with p.web_task(uuid.uuid4().hex):
            try:
                turn = p.understand_turn(req)
                row["parsed"] = turn.model_dump(mode="json")
                return turn
            finally:
                for call in p.calls:
                    path = p.fusion_evidence_dir / STAGE / (call["request_id"] + ".json")
                    if call.get("evidence_error") or call["stage"] != STAGE or read(path)["call"] != call:
                        raise RuntimeError("Incomplete U diagnostic")
                    row["attempts"].append({**ref(path, p.fusion_evidence_dir.parent), **call})
                p.allowed = None


def activated(turn):
    ordered, cd = turn.get("ordered") or {}, turn.get("cd") or {}
    return (
        ordered.get("activated") is True
        and cd.get("activated") is True
        and bool(ordered.get("final"))
        and bool(turn.get("goal_id"))
        and not turn.get("error")
        and not turn.get("environment_error")
        and not turn.get("service_error")
    )


def unalias(step):
    return {k: v for k, v in step.items() if k != "id"}


def restore(session, owner, turn, state):
    """Rehydrate an already accepted decision without rerunning C+D, JEV or activation."""
    ordered, cd = turn["ordered"], turn["cd"]
    raw = cd["decision"]
    require(activated(turn) and cd["protocol"] == raw["protocol"] == PROTOCOL, "inactive_or_incompatible")
    require([unalias(s) for s in ordered["final"]] == turn["pending"], "pending_changed")
    prior = {s["id"]: Pending.model_validate(unalias(s)) for s in ordered["prior"]}
    parts = [Pending.model_validate(unalias(s)) for s in ordered["final"]]
    aliases = {s["id"]: s["key"] for s in ordered["final"]}
    keys = [p.key for p in parts]
    revision = Revision.model_validate(cd["revision"])
    require(
        cd["revision"] == turn["ledger"]["latest"]
        and revision.order == keys
        and len(set(keys)) == len(parts)
        and len(aliases) == len(parts),
        "revision_changed",
    )
    require(len(cd["segments"]) == 1 and cd["segments"][0]["step_uids"] == keys, "unsupported_segment_layout")
    for p in [*parts, *prior.values()]:
        require(
            p.route == "robot_task"
            and p.origin
            and not (p.canonical or p.bindings or p.roles or p.grants or p.scene_digest),
            "unexpected_authority_or_route",
        )
    items = tuple(Item(**{**x, "after": tuple(x.get("after", ()))}) for x in raw["steps"])
    require(
        [x.id for x in items] == list(aliases) and raw["intent"] == revision.intent == turn["intent"],
        "decision_changed",
    )
    decision = Manifest(
        raw["intent"],
        items,
        {x["id"]: x["quote"] for x in raw.get("removed", ())},
        raw.get("quote", ""),
        raw.get("question"),
    )
    view = View(
        current=turn["user"],
        owner=owner,
        turn=revision.turn,
        stamp=cd["snapshot"],
        memory_json="{}",
        state=state,
        by_alias=prior,
        pointers={},
        expired={},
        candidates=frozenset(),
    )
    edits_by_uid = {aliases[i.id]: i.edit for i in items if i.edit}
    program = Program(view, decision, revision, parts, aliases, edits_by_uid)
    run = Run(snapshot=view, decision=decision, program=program)
    for p in parts:
        if not program.prior(p.key) or p.key in edits_by_uid:
            run.permissions[p.key] = entry._permissions(session, run, p)
    return Segment(parts=parts, index=1, run=run)


def language(turn):
    return "zh-CN" if re.search(r"[\u3400-\u9fff]", turn["user"]) else "en-US"


def requests_for(segment, turn):
    """Estimate first requests only. Repairs and early exits depend on actual U."""
    if any(p.origin.changes for p in segment.parts):
        return [(language(turn), p.instruction, None) for p in segment.parts]
    units = {f"u{i}": p.instruction for i, p in enumerate(segment.parts, 1)} if len(segment.parts) > 1 else None
    return [(language(turn), segment.step.instruction, units)]


def materialize(turn, segment, session):
    """Run the original deferred amend_step path and native operation/step validation."""
    evidence = {
        "index": turn["index"],
        "revision": turn["cd"]["revision"],
        "requests": session.pipeline.requests,
        "ordered": turn["ordered"],
        "decision": turn["cd"]["decision"],
    }
    with responding_in(language(turn)):
        try:
            typed = segment.begin(session)
            if typed is None:
                typed = session.pipeline.understand_turn(
                    segment.step.instruction,
                    scene=None,
                    step_kind="robot_task",
                    resolved_roles=segment.refs,
                    step_units=segment.step_units,
                )
            if typed.status != "accepted":
                raise ValueError("u_" + str(typed.status))
            segment.check_turn(typed)
            require(segment.ready and list(segment.units) == [p.key for p in segment.parts], "incomplete_units")
            require(
                typed.task_intent
                and typed.task_intent.operations
                and set(segment.lineage) == {op.operation_id for op in typed.task_intent.operations},
                "incomplete_lineage",
            )
            require(
                evidence["requests"]
                and all(
                    r["attempts"] and r["attempts"][-1]["status"] == "succeeded" and r["attempts"][-1].get("cache")
                    for r in evidence["requests"]
                ),
                "missing_u_receipt",
            )
            evidence.update(
                accepted=True,
                result=typed.model_dump(mode="json"),
                lineage=segment.lineage,
                units={uid: t.model_dump(mode="json") for uid, t in segment.units.items()},
            )
        except (QwenProviderError, ValueError) as exc:
            code = exc.code if isinstance(exc, QwenProviderError) else str(exc).splitlines()[0]
            evidence.update(accepted=False, reason=code, detail=str(exc)[:600])
    return evidence


# An evaluator-only bilingual vocabulary. Never import this into product U.
# Column one is a semantic class. All other columns are individual spellings.
# Descriptor specificity is fixed before comparing operations. No phrase, case,
# fixture asset, model ID, goal ID or occurrence position can select a class.
WORDS = """
香蕉 banana
锅 pot cooking_pot metal_pot saucepan pan
杯子 cup mug glass
毛巾 towel hand_towel
可乐 cola coke coca_cola cola_can coke_can 可乐罐
水瓶 water_bottle
勺子 spoon tablespoon 勺
布 cloth fabric 布料
西兰花 broccoli
盘子 plate dish 盘
卷心菜 cabbage 包菜
刷子 brush
铲子 spatula turner 锅铲
叉子 fork 叉
胡萝卜 carrot
砧板 cutting_board chopping_board 菜板
筷子 chopsticks chopstick
碗 bowl
抹布 rag cleaning_cloth dishcloth dish_cloth wipe
水槽 sink kitchen_sink 水池
球 ball
草莓 strawberry
饮料 beverage drink
饮料罐 beverage_can drink_can soda_can
抽屉 drawer
柜子 cabinet cupboard 柜 橱柜
微波炉 microwave microwave_oven
保鲜盒 food_container food_storage_container lunch_box lunchbox
苹果 apple
小猪 pig piglet toy_pig pig_toy 猪
玉米 corn corn_cob
土豆 potato 马铃薯
黄瓜 cucumber
兔子 rabbit bunny toy_rabbit rabbit_toy
玩偶 doll plush_toy stuffed_toy
鸭子 duck duckling toy_duck rubber_duck duck_toy
小熊 teddy_bear toy_bear bear bear_toy
巧克力 chocolate chocolate_bar
饭团 rice_ball onigiri
椒 pepper bell_pepper 辣椒 彩椒
鸡蛋 egg
积木 block toy_block building_block cube 块
零食袋 snack_bag snack_packet snack_pack snack_package
袋子 bag packet 袋
罐子 can tin jar 罐
绿菜 greens leafy_greens green_vegetable
橙子 orange
刀 knife small_knife 小刀
条形包装 bar bar_package packaged_bar
面包 bread bread_slice
海绵 sponge
梨 pear
魔方 rubiks_cube rubik_s_cube magic_cube
香肠 sausage
托盘 tray
瓶子 bottle condiment_bottle seasoning_bottle 瓶
筐 basket 篮子
十字 cross
"""
VOCAB = {word: line.split()[0] for line in WORDS.strip().splitlines() for word in line.split()}
# Only project subtypes onto an actually less specific descriptor, never the reverse.
PARENTS = {"饮料罐": {"饮料", "罐子"}, "可乐": {"饮料"}, "零食袋": {"袋子"}, "水瓶": {"瓶子"}}
ATTRS = {
    "red": "红",
    "green": "绿",
    "blue": "蓝",
    "yellow": "黄",
    "white": "白",
    "brown": "棕",
    "pink": "粉",
    "orange": "橙",
    "purple": "紫",
    "silver": "银",
    "highest": "上层",
    "middle": "中层",
    "lowest": "下层",
    "leftmost": "左",
    "rightmost": "右",
    "top": "上层",
    "upper": "上层",
    "bottom": "下层",
    "lower": "下层",
    "large": "大",
    "big": "大",
    "small": "小",
}
ATTRS.update({v: v for v in ATTRS.values()})
COLORS = set("红绿蓝黄白棕粉橙紫银")
MODIFIER = re.compile(
    r"^(?:metal|metallic|clear|transparent|light|dark|stainless|steel|handled|handle|wooden|plastic|toy|"
    + "|".join(re.escape(k) for k in ATTRS if k.isascii())
    + r")_"
    + r"|^(?:金属|透明|浅|深|木质|塑料|[红绿蓝黄白棕粉橙紫银]色?(?:柄)?|上层|中层|下层|左|右|大|小)(?:的)?"
)
SIMPLE = {
    "pick_and_place": "PickandPlace",
    "grasp": "Pick",
    "close": "Close",
    "open": "Open",
    "pour_water": "PourWater",
}
DIRECTIONS = {"left": "left_of", "right": "right_of", "front": "front_of", "back": "behind"}


def noun(text):
    """Parse complete typed role names only. An unknown noun cannot match by substring."""
    key = re.sub(r"[\s'_-]+", "_", text.strip().casefold())
    attrs = set()
    while key not in VOCAB:
        match = MODIFIER.match(key)
        if not match:
            return None, set()
        word = match[0].rstrip("_的柄色")
        if word in ATTRS:
            attrs.add(ATTRS[word])
        key = key[match.end() :]
    return VOCAB[key], attrs


def hierarchy(noun_id):
    return {noun_id, *PARENTS.get(noun_id, ())}


def descriptor(turn, eid):
    task = turn["task_intent"]
    entity = next((e for e in task["entities"] if e["entity_id"] == eid), None)
    require(
        entity
        and not any(
            entity.get(k)
            for k in (
                "dialogue_ref",
                "dialogue_ref_set",
                "scene_object_ids",
                "exclude_scene_object_ids",
            )
        ),
        "unresolved_instance_reference",
    )
    require(
        entity["count"] == 1
        and entity["quantity_mode"] == "single"
        and not entity["all_available"]
        and not entity["select_count_from_candidates"],
        "group_membership_needed",
    )
    base, attributes = noun(entity["semantic_name"])
    require(base, "unmapped_noun:" + entity["semantic_name"])
    # An alias may rule out an inconsistent observation. It may not supply
    # a missing name, colour, selector or scene-specific identity.
    for alias in entity["aliases"]:
        other, _ = noun(alias)
        require(not other or base in hierarchy(other) or other in hierarchy(base), "ambiguous_alias")
    if entity["color"]:
        attributes.add(ATTRS.get(color_name(entity["color"]), color_name(entity["color"])))
    for tag in entity["tags"]:
        if tag.casefold() in ATTRS:
            attributes.add(ATTRS[tag.casefold()])
    selectors = []
    for r in task["spatial_relations"]:
        if r["subject"] != eid:
            continue
        require(r["scope"] == "selection", "unmapped_relation_scope")
        key = r["relation"]
        anchor = r.get("reference")
        if anchor:
            ref_entity = next((e for e in task["entities"] if e["entity_id"] == anchor), None)
            anchor = {k: v for k, v in ref_entity.items() if k != "entity_id"} if ref_entity else anchor
        selectors.append([key, anchor])
        if key in ATTRS and not anchor:
            attributes.add(ATTRS[key])
    for incompatible in (COLORS, {"上层", "中层", "下层"}, {"左", "右"}, {"大", "小"}):
        require(len(incompatible & attributes) <= 1, "ambiguous_attribute")
    return {
        "noun": base,
        "attrs": sorted(attributes),
        "name": entity["semantic_name"],
        "color": entity["color"],
        "tags": sorted(entity["tags"]),
        "selectors": selectors,
        "implicit": eid in turn.get("implicit_quantities", ()),
        "count": entity["count"],
        "mode": entity["quantity_mode"],
        "category_only": entity["category_only"],
    }


def observe(typed):
    """Extract actual operations and bindings without any access to reference labels."""
    turn = typed["result"]
    require(
        not (turn.get("held_roles") or turn.get("focus_complements") or turn.get("role_exclusions")),
        "history_binding_needed",
    )
    rows = []
    for op in turn["task_intent"]["operations"]:
        action = SIMPLE.get(op["task_type"])
        require(action, "unsupported_operation:" + op["task_type"])
        require(
            not (op["reference"] or op["motion_scale"] or op["measurement"] or op["distance_m"]),
            "extra_operation_arguments",
        )
        transfer = action in {"PickandPlace", "PourWater"}
        source = op["source"] if transfer else op["target"]
        require(source and not (op["target"] if transfer else op["source"] or op["destination"]), "ambiguous_role")
        rec = {
            "uid": typed["lineage"][op["operation_id"]],
            "operation_id": op["operation_id"],
            "ids": {"source": source},
            "action": action,
            "source": descriptor(turn, source),
            "arm": op["arm"],
            "assignment_mode": op["assignment_mode"],
        }
        if transfer:
            destination = op["destination"]
            require(destination and destination != source, "invalid_destination")
            rec["destination"] = descriptor(turn, destination)
            rec["ids"]["destination"] = destination
        if action == "PickandPlace":
            location = op["placement_target"]
            require(
                location and location["reference"] == op["destination"] and not location["region"], "unknown_landing"
            )
            rel = location["relation"] or {"container_interior": "inside", "support_surface": "on"}.get(
                location["kind"]
            )
            require(rel, "unknown_relation")
            rec["relation"] = DIRECTIONS.get(rel, rel)
            expected_kind = {"inside": "container_interior", "on": "support_surface"}.get(
                rec["relation"], "relative_object"
            )
            require(location["kind"] == expected_kind, "unknown_landing_kind")
            if offset := location["offset"]:
                from robot_agent_brain.contracts.measured_length import MeasuredLength

                measurement = MeasuredLength.model_validate(offset["measurement"])
                mm = measurement.metres * 1000
                require(
                    abs(mm - round(mm)) < 1e-7 and measurement.operation_id == op["operation_id"],
                    "measurement_binding_invalid",
                )
                rec.update(distance_mm=round(mm), basis=offset["basis"], frame=offset["frame"])
        rows.append(rec)
    return rows


def project(rows, expected):
    """Render at the published label granularity, never fill a missing attribute.

    The union of descriptor types sets the requested *precision* per noun.
    Expected action, order, role and direction are unavailable to the renderer.
    """
    labels = {
        op[k]
        for branch in expected
        for op in branch.get("operations", ())
        for k in ("source", "destination")
        if k in op
    }
    require(labels, "control_or_clarification")
    vocabulary = {}
    for label in sorted(labels):
        base, attrs = noun(label)
        require(base, "fixture_binding_or_unmapped_label:" + label)
        vocabulary.setdefault(base, {})[label] = attrs

    def render(role):
        base, attrs = role["noun"], set(role["attrs"])
        choices = {base} if base in vocabulary else hierarchy(base) & vocabulary.keys()
        if not choices:
            require(not any(base in hierarchy(other) for other in vocabulary), "insufficient_type_specificity")
            return base
        require(len(choices) == 1, "ambiguous_subtype")
        options = vocabulary[next(iter(choices))]
        match = [s for s, need in options.items() if need <= attrs]
        if len(match) == 1:
            return match[0]
        if not match:
            # Report a clear contradictory colour or selector, never guess
            # a missing one and never call an uncertain label a conflict.
            needs = set().union(*options.values())
            for group in (COLORS, {"上层", "中层", "下层"}, {"左", "右"}, {"大", "小"}):
                if needs & group and attrs & group and not needs & attrs & group:
                    return next(iter(attrs & group)) + base
        raise ValueError("unverified_descriptor:" + base)

    operations = []
    for rec in rows:
        op = {key: rec[key] for key in ("action", "relation", "distance_mm") if key in rec}
        for role in ("source", "destination"):
            if role in rec:
                op[role] = render(rec[role])
        operations.append(op)
    return operations


def compare_observed(typed, expected):
    if not typed or not typed.get("accepted"):
        return {"state": "unavailable", "reason": typed.get("reason") if typed else "no_active_predecessor"}
    result = {}
    try:
        actual = result["observations"] = observe(typed)
        ops = result["operations"] = project(actual, expected)
        result["state"] = audit.operation_match(expected, ops)
        # A real U can also *invent* an opening when the initial state is
        # unknown. A coincidental agreement with the fixture cannot establish
        # that prerequisite. Only a separately sourced Open can be graded.
        expected_open = max(
            (sum(op["action"] == "Open" for op in branch.get("operations", ())) for branch in expected), default=0
        )
        observed_open = [x["uid"] for x in actual if x["action"] == "Open"]
        explicit = (
            {
                p["key"]
                for p in typed["ordered"]["final"]
                if action_language.isolated_skill_matches(p["origin"]["quote"], "open")
                and len(typed["units"][p["key"]]["task_intent"]["operations"]) == 1
            }
            if expected_open or observed_open
            else set()
        )
        if expected_open > len(explicit) or not set(observed_open) <= explicit:
            core = [
                {**b, "operations": [op for op in b["operations"] if op["action"] != "Open"]}
                for b in expected
                if b.get("operations")
            ]
            result.update(
                raw_comparison=result["state"],
                state="partial",
                reason="opening_requires_scene",
                observed_open=observed_open,
                explicit_open=sorted(explicit),
                without_open=audit.operation_match(core, [op for op in ops if op["action"] != "Open"]),
            )
        if any(op["action"] == "Close" for op in ops):
            placements = [x for x in actual if x["action"] == "PickandPlace" and x["relation"] == "inside"]
            if placements:
                targets = {x["ids"]["source"] for x in actual if x["action"] == "Close"}
                anchors = {x["ids"]["destination"] for x in placements}
                require(targets == anchors and len(targets) == 1, "close_target_not_shared")
    except ValueError as exc:
        result.update(state="partial", reason=str(exc))
    return result


def keyed(rows):
    """Keep typed role equality and operation ownership stable across renamed U IDs."""
    units = {}
    links = {}
    for rec in rows:
        uid = rec["uid"]
        ops = units.setdefault(uid, [])
        for role, eid in rec["ids"].items():
            links[(uid, len(ops), role)] = eid
        ops.append({k: v for k, v in rec.items() if k not in {"ids", "operation_id", "uid"}})
    return units, links


def preservation(row, turn, before, after):
    """Check the true per-UID delta; do not infer the old operation from its ordinal."""
    old, old_links = keyed(before["observations"])
    new, new_links = keyed(after["observations"])
    edits_by_id = {s["step_uid"]: s["changes"] for s in turn["cd"]["steps"] if s.get("changes")}
    result = {
        "before": list(old),
        "after": list(new),
        "edited": edits_by_id,
        "removed": [k for k in old if k not in new],
        "added": [k for k in new if k not in old],
    }
    risks = []
    family = row.get("family")
    if family == "D" and (edits_by_id or old.keys() != new.keys() or len(old) < 2 or list(old) == list(new)):
        risks.append("not_pure_uid_reorder")
    if family == "C":
        add, remove = result["added"], result["removed"]
        if not (
            (len(add) == 1 and list(old) + add == list(new) and [op["action"] for op in new[add[0]]] == ["Close"])
            or (
                len(remove) == 1
                and list(new) + remove == list(old)
                and [op["action"] for op in old[remove[0]]] == ["Close"]
            )
        ):
            risks.append("unproven_close_change")
    if family == "B" and (len(old) != 1 or list(old) != list(new) or len(edits_by_id) != 1):
        risks.append("unproven_placement_change")
    for uid in sorted(old.keys() & new.keys()):
        delta = edits_by_id.get(uid, {})
        ignore = set()
        if delta:
            if set(delta) == {"destination"} and set(delta["destination"]) <= {"relation", "distance", "basis"}:
                fields = delta["destination"]
                if "relation" in fields:
                    ignore.add("relation")
                if "distance" in fields:
                    ignore.update({"distance_mm", "basis", "frame"})
                if "basis" in fields:
                    ignore.add("basis")
            elif family in {"B", "C", "D"}:
                risks.append("other_edit_needs_review")
            else:
                # For additional dialogues, retain unedited roles and the
                # skill even if the target selector or quantity was changed.
                ignore.update(role for role in ("source", "destination") if role in delta)
                if "target" in delta:
                    ignore.add("source")

        def stripped(items, ignore=ignore):
            return [{k: v for k, v in op.items() if k not in ignore} for op in items]

        if stripped(old[uid]) != stripped(new[uid]):
            risks.append("retained_role_or_action_changed")
    # A stable repeated-role equality is stronger evidence than same nouns.
    shared = sorted(old_links.keys() & new_links.keys())
    if any((old_links[k] == old_links[j]) != (new_links[k] == new_links[j]) for k in shared for j in shared):
        risks.append("entity_sharing_changed")
    result["risks"] = sorted(set(risks))
    return result


def adjudicate(row, turn, proof):
    """Labels are consulted only after both independent typed receipts exist."""
    current = proof["current"] = compare_observed(proof["typed"], row["expected"])
    prior = proof["prior"] = compare_observed(proof.get("typed_before"), audit.annotation(row["prior_label"]))
    risks = []
    if current["state"] not in {"match", "conflict"}:
        risks.append(current.get("reason", current["state"]))
    if turn["intent"] == "update":
        if "observations" in current and "observations" in prior:
            delta = proof["delta"] = preservation(row, turn, prior, current)
            risks.extend(delta["risks"])
        else:
            risks.append("typed_predecessor_or_final_unavailable")
        if row.get("family") in {"B", "C", "D"} and prior["state"] != "match":
            risks.append("prior_" + prior.get("reason", prior["state"]))
    elif row.get("family") in {"B", "C", "D"}:
        risks.append("unproven_revision_lineage")
    # The original labels specify a scalar length but not its basis. Preserve
    # and inspect it independently so a change to explicit center spacing
    # cannot earn a positive distance grade merely by preserving millimetres.
    for obs in current.get("observations", []):
        if obs.get("frame", "table") != "table" or obs.get("basis", "reference_boundary") != "reference_boundary":
            risks.append("measurement_convention_needs_review")
    proof["risks"] = sorted(set(risks))
    # A definite difference in the complete final operations stands even
    # when a prior is unavailable. No partial or ambiguous projection counts.
    complete = current["state"] == "conflict" or (current["state"] == "match" and not risks)
    proof.update(
        complete=complete,
        confirmed=False,
        executed=False,
        operations=current.get("operations") if complete else None,
        grade=current["state"] if complete else "partial",
    )
    return proof


def select(row, args):
    return (not args.group or (row.get("family") or "other") in args.group) and (
        not args.turn or f"{row['case']}:{row['turn']}" in args.turn
    )


def inputs(folder, cases, rows, args):
    """Validate both transcripts and hash-pinned checkpoints before any U request."""
    scope = read(folder / "scope.json")
    lane = scope["lane"]
    require(lane in {"continuous", "fixed-history"} and scope["protocol"] == PROTOCOL, "Need V3.1 replay")
    transcripts, observed, _, _ = audit.candidate_turns(folder, cases, lane)
    prefix = Path(scope["prefix"]) if scope.get("prefix") else folder
    require((lane == "fixed-history") == bool(scope.get("prefix")), "Missing fixed history")
    checkpoints = {}

    def lookup(name, n, source):
        key = source, name, n
        if key not in checkpoints:
            memory, item = single.load_checkpoint(source, cases[name], n)
            path = single.checkpoint(source, name, n)
            calls = [c for c in audit.attempts(source, item) if c["stage"] == single.driver.STAGE]
            if activated(item):
                require(
                    calls and calls[-1]["status"] == "succeeded" and not any(c.get("issue") for c in calls),
                    f"CD diagnostic missing or changed: {name}:{n}",
                )
            checkpoints[key] = memory, item, {**ref(path), "root": str(source), "cd_calls": calls}
        return checkpoints[key]

    def prepare(name, n, source):
        _, item, identity = lookup(name, n, source)
        if n > 1:
            memory, previous, origin = lookup(name, n - 1, prefix)
            identity = {**identity, "state_from": {"path": origin["path"], "sha256": origin["sha256"]}}
            state = memory.manifest or ManifestState(owner=name)
            if item["intent"] == "update":
                require(
                    [unalias(s) for s in item["ordered"]["prior"]] == previous["pending"],
                    f"Prior state changed: {name}:{n}",
                )
        else:
            state = ManifestState(owner=name)
        session = SimpleNamespace(scene=None, pipeline=RobotU(None))
        segment = restore(session, name, item, state.model_copy(deep=True))
        return SimpleNamespace(turn=item, session=session, segment=segment, identity=identity)

    plans = []
    for row in rows:
        name, n = row["case"], row["turn"]
        if (name, n) not in observed or not select(row, args):
            continue
        _, current, _ = lookup(name, n, folder)
        _, previous, lineage = lookup(name, n - 1, prefix)
        require(
            current == transcripts[name][n] and previous == transcripts[name][n - 1],
            f"Checkpoint and transcript disagree: {name}:{n}",
        )
        if scope.get("prefix"):
            expected = scope["prefix_checkpoint_sha256"]
            require(
                lineage["sha256"] == (expected[name] if isinstance(expected, dict) else expected),
                "Prefix digest changed",
            )
        target = SimpleNamespace(
            row=row, turn=current, previous=previous, final=None, before=None, line=observed[name, n]["line"]
        )
        if activated(current):
            target.final = prepare(name, n, folder)
            if current["intent"] == "update" and activated(previous):
                target.before = prepare(name, n - 1, prefix)
        plans.append(target)
    return plans


def assess_target(target, provider):
    row, turn = target.row, target.turn
    proof = {
        "case": row["case"],
        "turn": row["turn"],
        "goal_id": turn["goal_id"],
        "source": "typed_u",
        "format": KIND,
        "projection": PROJECTION,
        "line": target.line,
    }
    for name, plan in (("typed_before", target.before), ("typed", target.final)):
        if plan is not None:
            plan.session.pipeline.provider = provider
            proof[name] = {**materialize(plan.turn, plan.segment, plan.session), "input": plan.identity}
    return adjudicate(row, turn, proof)


def save_lines(path, rows):
    path.write_text("".join(encode(x) + "\n" for x in rows), encoding="utf-8")


def evaluate(targets, folder, provider):
    rows, sidecar = [], []
    for i, target in enumerate(targets, 1):
        row = target.row
        rec = {"case": row["case"], "turn": row["turn"], "family": row.get("family"), "line": target.line}
        if not target.final:
            rec["grade"] = "inactive"
        elif provider is None:
            rec["grade"] = "eligible"
            rec["estimated_requests"] = [
                digest(req)
                for plan in (target.before, target.final)
                if plan
                for req in requests_for(plan.segment, plan.turn)
            ]
        else:
            proof = assess_target(target, provider)
            path = folder / "proofs" / f"{row['case']}-{row['turn']}.json"
            write(path, proof)
            pointer = {"case": row["case"], "turn": row["turn"], "source": "typed_u", **ref(path, folder)}
            rec.update(
                grade=proof["grade"],
                risks=proof["risks"],
                current=proof["current"]["state"],
                prior=proof["prior"]["state"],
                proof=pointer,
            )
            if proof["complete"]:
                check = audit.effect_grade(row, target.turn, pointer, folder)
                require(check["state"] == proof["grade"], "Frozen scorer rejected a completed proof")
                sidecar.append(pointer)
            print(
                f"{i}/{len(targets)} {row['case']}:{row['turn']} {proof['grade']} {dict(provider.client.stats)}",
                flush=True,
            )
        rows.append(rec)
    folder.mkdir(exist_ok=True, parents=True)
    save_lines(folder / "coverage.jsonl", rows)
    if provider:
        save_lines(folder / "effects.jsonl", sidecar)
    return rows


def verify(out, locked=None):
    """Read-only verification from summary through every original HTTP completion.

    Check partials too. A sidecar intentionally omits unconfirmed observations,
    so checking only its pointers would lose the provenance of blocked turns.
    """
    summary = read(out / "summary.json")

    def check(pointer, root=None):
        path = (root or Path()) / pointer["path"]
        require(path.is_file() and sha(path) == pointer["sha256"], f"Evidence changed: {path}")
        return path

    files = [check(p, out) for p in summary["files"]]
    require(out / "scope.json" in files, "Missing scope")
    meta = read(out / "scope.json")
    require(meta["format"] == KIND and meta["mode"] == summary["mode"], "Different audit format")
    for path, expected in meta["inputs"].items():
        check({"path": path, "sha256": expected})
    _, rows, _ = audit.frozen_rows(check(meta["frozen"]).parent)
    frozen = audit.indexed(rows)
    attempts, completions, coverage = Counter(), {}, {}
    for source in files:
        if source.name != "coverage.jsonl":
            continue
        sidecar = []
        for item in audit.lines(source):
            key = item["case"], item["turn"]
            require(key in frozen and key not in coverage, f"Invalid coverage key {key}")
            coverage[key] = item["grade"]
            if "proof" not in item:
                require(item["grade"] in {"inactive", "eligible"}, "Missing proof")
                continue
            pointer = item["proof"]
            proof = read(check(pointer, source.parent))
            require((proof["case"], proof["turn"]) == key and proof["grade"] == item["grade"], "Proof key changed")
            require(not proof["confirmed"] and not proof["executed"], "Unexpected authority")
            for name in ("typed_before", "typed"):
                if name not in proof:
                    continue
                part = proof[name]
                origin = part["input"]
                turn = read(check(origin))["turn"]
                if "state_from" in origin:
                    check(origin["state_from"])
                for call in origin["cd_calls"]:
                    check(call, Path(origin["root"]))
                require(
                    turn["index"] == part["index"]
                    and turn["ordered"] == part["ordered"]
                    and turn["cd"]["decision"] == part["decision"],
                    "Wrong source turn",
                )
                for request in part["requests"]:
                    for record in request["attempts"]:
                        diagnostic = read(check(record, out))
                        require(
                            record["stage"] == STAGE
                            and record["understanding_domain"] == "robot_task"
                            and diagnostic["call"] == {k: v for k, v in record.items() if k not in {"path", "sha256"}},
                            "U stage or attempt changed",
                        )
                        attempts["attempts"] += 1
                        if record.get("retry_index"):
                            attempts["repairs"] += 1
                        if record["status"] != "succeeded":
                            attempts["rejected_or_failed"] += 1
                        if "cache" not in record:
                            require(record["status"] != "succeeded", "Missing completion receipt")
                            require(locked is None, "Cannot lock a run containing a missing completion")
                            continue
                        receipt = record["cache"]
                        entry = read(check(receipt))
                        body = entry["input"]
                        wire, answer = digest(body), digest(entry["response"])
                        if locked is not None:
                            locked.append((wire, {k: receipt[k] for k in ("path", "sha256")}))
                        require(
                            wire == receipt["request_sha256"]
                            and answer == receipt["response_sha256"] == entry["response_sha256"]
                            and completions.setdefault(wire, answer) == answer,
                            "Inconsistent response for cached request",
                        )
                        require(
                            body["request"] == diagnostic["request"]
                            and body["model_sha256"] == meta["model_sha256"]
                            and body["request"]["model"] == meta["model"]
                            and body["wire"] == meta["wire"]
                            and body["url"] == meta["url"] + "/chat/completions"
                            and entry["request_id"] == receipt.get("cached_from", record["request_id"]),
                            "Wrong U request or model",
                        )
                        if record["status"] == "succeeded":
                            require(
                                entry["response"]["choices"][0]["message"]["content"] == diagnostic["response"],
                                "Raw U response changed",
                            )
                        attempts["cache_hits" if "cached_from" in receipt else "new_completions"] += 1
            require(proof["complete"] == (proof["grade"] in {"match", "conflict"}), "Partial export")
            if proof["complete"]:
                result = audit.effect_grade(frozen[key], turn, pointer, source.parent)
                require(result["state"] == proof["grade"], "Frozen effect grade changed")
                sidecar.append(pointer)
        if summary["mode"] != "dry-run":
            sidecar_path = source.parent / "effects.jsonl"
            require(
                sidecar_path in files and audit.lines(sidecar_path) == sidecar, "Incomplete or extra sidecar records"
            )
    require(
        len(coverage) == summary["selected"] and dict(Counter(coverage.values())) == summary["counts"],
        "Coverage totals changed",
    )
    return {"verified": len(coverage), "unique_completions": len(completions), **attempts}


def arguments(argv):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("run", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--frozen", type=Path, required=True)
    p.add_argument("--group", action="append", choices=["B", "C", "D", "other"])
    p.add_argument("--turn", action="append", metavar="CASE:N")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--url", type=loopback_url)
    p.add_argument("--cache-only", action="store_true")
    p.add_argument("--lock-from", type=Path, help="Require the same ordered HTTP request/response receipts as OUT")
    p.add_argument("--cache", type=Path)
    p.add_argument("--model")
    p.add_argument("--model-sha256", help="Pinned model file digest, also required for cache-only")
    p.add_argument("--timeout", type=float, default=180)
    args = p.parse_args(argv)
    args.locked = None
    if args.lock_from:
        if not args.cache_only or any(
            (args.dry_run, args.url, args.cache, args.model, args.model_sha256, args.group, args.turn)
        ):
            p.error("--lock-from requires --cache-only and takes all model, scope and cache settings from OUT")
        args.lock_from = args.lock_from.resolve()
        require(not args.out.resolve().is_relative_to(args.lock_from), "Keep the original effects read-only")
        args.locked = deque()
        verify(args.lock_from, args.locked)
        old = read(args.lock_from / "scope.json")
        require(
            old["mode"] != "dry-run"
            and old["run"] == str(args.run.resolve())
            and old["frozen"] == ref(args.frozen.resolve() / "manifest.json"),
            "Different replay or standard",
        )
        args.url, args.model, args.model_sha256 = loopback_url(old["url"]), old["model"], old["model_sha256"]
        args.cache, args.group, args.turn = Path(old["cache"]), old["group"], old["turn"]
    if args.url and not (args.model and re.fullmatch("[a-f0-9]{64}", args.model_sha256 or "")):
        p.error("--url requires --model and --model-sha256")
    if args.cache_only and not (args.url and args.cache):
        p.error("--cache-only needs --cache and original --url for exact cache keys, no HTTP will be sent")
    args.out, args.run, args.frozen = args.out.resolve(), args.run.resolve(), args.frozen.resolve()
    args.cache = args.cache.resolve() if args.cache else args.out / "cache"
    for root in (args.run, args.frozen):
        require(
            not args.out.is_relative_to(root) and not args.cache.is_relative_to(root), "Keep source evidence read-only"
        )
    return args


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == "--verify":
        require(len(argv) == 2, "--verify requires only the completed output directory")
        result = verify(Path(argv[1]).resolve())
        print(encode(result))
        return result
    args = arguments(argv)
    cases, rows, _ = audit.frozen_rows(args.frozen)
    require(not args.out.exists(), "Provide a fresh output directory")
    scope = read(args.run / "scope.json")
    parts = (
        [f"turn-{int(k):02d}" for k in scope["groups"]] if scope.get("kind") == "dialogue.fixed-history.v1" else [""]
    )
    checksums = {
        str(p): sha(p) for part in parts for p in (args.run / part / "scope.json", args.run / part / "prompts.jsonl")
    }
    plans = {part: inputs(args.run / part, cases, rows, args) for part in parts}
    chosen = [target.row for group in plans.values() for target in group]
    require(chosen and len(chosen) == len(audit.indexed(chosen)), "Missing or duplicate targets")
    if args.turn:
        require(set(args.turn) == {f"{r['case']}:{r['turn']}" for r in chosen}, "Requested target absent")
    mode = "cache-only" if args.cache_only else "local-u" if args.url else "dry-run"
    source = [
        Path(m.__file__).resolve()
        for m in (domain, edits, entry, action_language, fusion_domains, fusion_roles, qwen_http, single, audit)
    ]
    meta = {
        "format": KIND,
        "projection": PROJECTION,
        "mode": mode,
        "run": str(args.run),
        "lane": scope["lane"],
        "frozen": ref(args.frozen / "manifest.json"),
        "inputs": checksums,
        "url": args.url,
        "model": args.model,
        "model_sha256": args.model_sha256,
        "wire": fusion_roles.VERSION,
        "cache": str(args.cache),
        "locked_from": ref(args.lock_from / "summary.json") if args.lock_from else None,
        "runner": ref(Path(__file__).resolve()),
        "dependencies": {str(p): sha(p) for p in source},
        "group": args.group,
        "turn": args.turn,
        "limits": "Typed robot U only. Empty references. No scene, catalog, execution, planner, controller or binding.",
    }
    args.out.mkdir(parents=True)
    write(args.out / "scope.json", meta)
    coverage = []
    with httpx.Client(trust_env=False, follow_redirects=False) if mode == "local-u" else nullcontext() as client:
        provider = make_provider(args, client) if args.url else None
        for part, batch in plans.items():
            coverage.extend(evaluate(batch, args.out / part, provider))
    require(not args.locked, "Unused locked U requests")
    require(all(sha(Path(p)) == h for p, h in checksums.items()), "Source changed during verification")
    requests = [item for r in coverage for item in r.get("estimated_requests", ())]
    files = [args.out / part / name for part in parts for name in ("coverage.jsonl", "effects.jsonl")]
    summary = {
        "mode": mode,
        "selected": len(coverage),
        "counts": dict(Counter(r["grade"] for r in coverage)),
        "groups": {
            name: dict(Counter(r["grade"] for r in coverage if (r["family"] or "other") == name))
            for name in ("B", "C", "D", "other")
        },
        "requests": dict(provider.client.stats)
        if provider
        else {"estimated": len(requests), "distinct": len(set(requests))},
        "risks": dict(Counter(x for r in coverage for x in r.get("risks", ()))),
        "files": [ref(p, args.out) for p in [args.out / "scope.json", *files] if p.is_file()],
    }
    write(args.out / "summary.json", summary)
    print(encode(summary))
    return summary


if __name__ == "__main__":
    main()
