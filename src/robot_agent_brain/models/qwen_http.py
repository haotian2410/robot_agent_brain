from __future__ import annotations

import base64
import hashlib
import json
import re
import time
import uuid
from copy import deepcopy
from dataclasses import dataclass, replace
from urllib.parse import urlsplit, urlunsplit
from typing import Any

import httpx
from pydantic import ValidationError

from ..contracts.camera import CameraFrame
from ..contracts.task_intent import TaskIntent
from ..errors import BrainError
from ..perf_trace import timed, span
from .prompts import TASK_UNDERSTANDING_PROMPT, VISION_GROUNDING_PROMPT, SKILL_PLANNING_PROMPT, prompt_payload, build_asset_catalog_prompt
from .skill_planning import SkillPlanningRequest, SkillPlanLLMOutput
from .task_understanding import (TaskUnderstandingRequest, parse_qwen_turn,
                                  task_understanding_v3_wire_schema)
from .vision_grounding import VisionEntity, VisionGroundingOutput
from .failure_context import FailureContextRequest, FailureContextDecision, failure_context_wire_schema


class QwenProviderError(RuntimeError):
    def __init__(self, message, *, code="provider_error"):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class QwenStageRequest:
    """Immutable wire request shared by production calls and benchmarks."""

    stage: str
    prompt: str
    content: Any
    schema: dict[str, Any]
    response_format: str
    max_completion_tokens: int | None = None

    @property
    def system_prompt(self) -> str:
        """Explicit name used by benchmark/report consumers."""
        return self.prompt

    @property
    def user_content(self) -> Any:
        """Explicit name used by benchmark/report consumers."""
        return self.content

    def payload(self, model: str) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": model,
            "temperature": 0,
            "messages": [
                {"role": "system", "content": self.prompt},
                {"role": "user", "content": self.content},
            ],
        }
        if self.max_completion_tokens is not None:
            payload["max_completion_tokens"] = self.max_completion_tokens
        if self.response_format == "json_schema":
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": self.stage,
                    "strict": True,
                    "schema": self.schema,
                },
            }
        elif self.response_format == "json_object":
            payload["response_format"] = {"type": "json_object"}
        return payload


# Model-output failures the atomic planning round may quote back for one retry.
# Transport and timeout errors are deliberately absent.
ATOMIC_OUTPUT_CODES = frozenset({"skill_plan_output_invalid", "planner_unknown_skill", "model_output_not_json"})


def _color_mentions(text):
    from ..scene.colors import ALIASES, PALETTE, color_name
    labels = sorted(set((*ALIASES, *PALETTE)), key=len, reverse=True)
    pattern = re.compile("|".join(re.escape(label) for label in labels), re.IGNORECASE)
    return [(match.start(), match.end(), color_name(match.group())) for match in pattern.finditer(text)]


def _repair_live_color_update_selector(value, instruction, catalog):
    """Convert Qwen's unreferenced ``near`` noise into the explicit color selector."""
    if not isinstance(value, dict):
        return value
    edit = value.get("scene_edit")
    operations = edit.get("operations") if isinstance(edit, dict) else None
    entities = edit.get("entities") if isinstance(edit, dict) else None
    if value.get("status") != "accepted" or len(operations or []) != 1 or len(entities or []) != 1:
        return value
    operation, entity = operations[0], entities[0]
    if (not isinstance(operation, dict) or not isinstance(entity, dict)
            or operation.get("operation") != "update_properties" or set(operation.get("properties") or {}) != {"color"}
            or operation.get("target") != entity.get("entity_id")):
        return value
    markers = ("改成", "改为", "变成", "换成", "涂成", "染成", "to ", "into ")
    marker = next((instruction.find(word) for word in markers if instruction.find(word) >= 0), -1)
    if marker < 0:
        return value
    before = instruction[:marker]
    after = instruction[marker:]
    semantic = str(entity.get("semantic_name") or "").casefold()
    names = {label.casefold() for item in catalog.models if item.name.casefold() == semantic
             for label in (item.name, *item.aliases) if label}
    if not names:
        return value
    source_colors = []
    for _, end, color in _color_mentions(before):
        for name in names:
            noun = before.casefold().find(name)
            if noun >= end and before[end:noun].strip() in {"", "的"}:
                source_colors.append(color)
                break
    destination = next((color for _, _, color in _color_mentions(after)), None)
    output_colors = _color_mentions(str(operation.get("properties", {}).get("color", "")))
    if not source_colors or destination is None or not output_colors or destination != output_colors[0][2]:
        return value
    source_color = source_colors[0]
    relations = edit.get("relations") or []
    invalid = [rel for rel in relations if rel.get("subject") == entity.get("entity_id")
               and rel.get("relation") == "near" and not rel.get("reference")]
    if not invalid:
        return value
    updated_entity = {**entity, "color": source_color}
    return {**value, "scene_edit": {**edit,
            "entities": [updated_entity],
            "relations": [rel for rel in relations if rel not in invalid]}}


def _repair_live_color_add_clarification(value, instruction, catalog):
    """Use a unique listed model and instance color for an explicit color add."""
    if not isinstance(value, dict) or value.get("status") != "clarification_required":
        return value
    question = str(value.get("clarification_question") or "").casefold()
    catalog_mismatch = (("目录" in question or "资产" in question or "catalog" in question)
                        and ("没有" in question or "不存在" in question or "not available" in question
                             or "not found" in question))
    if not catalog_mismatch:
        return value
    if not any(word in instruction.casefold() for word in
               ("生成", "创建", "添加", "增加", "放置", "摆放", "create", "add ", "place ")):
        return value
    mentions = _color_mentions(instruction)
    if not mentions:
        return value
    folded = instruction.casefold()
    matches = []
    for item in catalog.models:
        if not item.selectable_for_add:
            continue
        description = " ".join((item.name, *item.aliases)).casefold()
        if ((item.category or "").casefold() in {"surface", "support_surface", "table"}
                or any(term in description for term in ("table", "desktop", "work table", "桌面", "桌子", "台面"))):
            continue
        positions = [folded.find(label.casefold()) for label in (item.name, *item.aliases)
                     if label and folded.find(label.casefold()) >= 0]
        if positions and any(end <= min(positions) for _, end, _ in mentions):
            matches.append(item)
    unique = {item.asset_key: item for item in matches}
    if len(unique) != 1:
        return value
    item = next(iter(unique.values()))
    name_positions = [folded.find(label.casefold()) for label in (item.name, *item.aliases)
                      if label and folded.find(label.casefold()) >= 0]
    if not name_positions:
        return value
    noun_position = min(name_positions)
    colors_before_noun = [color for _, end, color in mentions if end <= noun_position]
    if not colors_before_noun:
        return value
    for other in catalog.models:
        if other.asset_key == item.asset_key:
            continue
        mentioned = any(label and label.casefold() in folded for label in (other.name, *other.aliases))
        is_surface = ((other.category or "").casefold() in {"surface", "support_surface", "table"}
                      or "table" in other.name.casefold() or "desk" in other.name.casefold())
        if mentioned and not is_surface:
            return value
    if any(term in folded for term in ("里面", "内部", "附近", "旁边", "左侧", "右侧", "左边", "右边",
                                       "前面", "后面", "inside", "near", "beside", "left of", "right of")):
        return value
    if (re.search(r"(?:放在|摆在|置于|放到|摆到|置放于|在)\s*", folded)
            and not any(term in folded for term in ("桌", "台面", "table", "desktop", "work table"))):
        return value
    color = colors_before_noun[-1]
    entity_id = re.sub(r"\W+", "_", item.name.casefold()).strip("_") or "target"
    edit = {"scene_basis": "current",
            "entities": [{"entity_id": entity_id, "semantic_name": item.name,
                          "category": item.category or "object", "count": 1,
                          "quantity_mode": "single"}],
            "relations": [],
            "asset_choices": [{"entity_id": entity_id, "asset_key": item.asset_key}],
            "operations": [{"operation": "add", "target": entity_id, "relation": "on",
                            "reference": "table", "placement_hint": "any",
                            "placement_region": None, "properties": {"color": color}}]}
    return {**value, "status": "accepted", "turn_kind": "scene_edit",
            "clarification_question": None, "scene_edit": edit, "scene_query": None,
            "session_control": None, "robot_setup_request": None,
            "robot_asset_switch": None, "robot_asset": None, "gripper_asset": None,
            "camera_asset": None, "profile_id": None, "entities": [], "operations": [], "relations": []}


def _catalog_match(text, catalog):
    folded = text.casefold()
    found = {}
    for item in catalog.models:
        if any(label and label.casefold() in folded for label in (item.name, *item.aliases)):
            found[item.asset_key] = item
    return list(found.values())


def _parse_scene_quantity(token):
    if token.isdigit():
        return int(token)
    digits = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3,
              "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
    if token == "十":
        return 10
    if "十" in token:
        tens, _, ones = token.partition("十")
        return (digits.get(tens, 1) * 10) + digits.get(ones, 0)
    return digits.get(token)


def _repair_live_scene_edit_quantity(value, instruction, catalog):
    """Preserve explicit modification counts and all-objects wording."""
    if (not isinstance(value, dict) or value.get("status") != "accepted"
            or value.get("turn_kind") != "scene_edit" or not isinstance(value.get("scene_edit"), dict)
            or catalog is None):
        return value
    edit = value["scene_edit"]
    operations = edit.get("operations") or []
    entities = [dict(entity) for entity in edit.get("entities") or [] if isinstance(entity, dict)]
    if not operations or not entities:
        return value
    folded = instruction.casefold()
    explicit_ids = re.search(r"(?:object_?id|instance_?id|(?<![a-z])ids?\s*(?:为|是|=|:|\d)|对象编号|实例编号)", folded)
    stripped_ids = False
    if not explicit_ids:
        for entity in entities:
            if entity.get("scene_object_ids"):
                entity["scene_object_ids"] = []
                stripped_ids = True
    # Explicit instance lists carry IDs, not an arbitrary quantity request.
    if re.search(r"(?:\bobject\s*_?id\b|\binstance\s*_?id\b|\bid\s*(?:为|是|=|:)|对象编号|实例编号)", folded):
        return value
    by_id = {entity.get("entity_id"): entity for entity in entities}
    changed = stripped_ids
    operations = [dict(operation) for operation in operations]
    compound = len(operations) > 1
    all_words = re.compile(r"(?:所有|全部|每个|\ball\b|\bevery\b)")
    count_pattern = re.compile(
        r"(\d+|[零〇一二两三四五六七八九十]+)\s*(?:个|只|件|颗|枚|支|台)?\s*$"
    )
    english_counts = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
                      "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
    for operation in operations:
        if not isinstance(operation, dict) or operation.get("operation") not in {
                "remove", "replace", "update_properties", "update", "scale", "orient"}:
            continue
        entity = by_id.get(operation.get("target"))
        if entity is None:
            continue
        if entity.get("quantity_mode") == "candidate_pool" and re.search(r"(?:中|among).*(?:那个|one)", folded) and any(
                relation.get("subject") == entity.get("entity_id")
                and relation.get("relation") in {
                    "leftmost", "rightmost", "frontmost", "backmost", "highest", "lowest",
                    "nearest", "farthest",
                }
                for relation in edit.get("relations") or [] if isinstance(relation, dict)):
            entity["select_count_from_candidates"] = False
            continue
        semantic = str(entity.get("semantic_name") or "").casefold()
        labels = {label.casefold() for item in catalog.models
                  if item.name.casefold() == semantic
                  or semantic in {alias.casefold() for alias in item.aliases}
                  for label in (item.name, *item.aliases) if label}
        scoped = folded
        if compound:
            # Never borrow a quantity from another action mentioning the same
            # noun. Only explicit, uniquely aligned remove clauses are repaired.
            verbs = {"remove": r"删除|移除|去除|删掉|remove|delete"}
            pattern = verbs.get(operation.get("operation"))
            if pattern is None:
                continue
            clauses = re.split(r"(?:然后|接着|随后|并且|并|再|，|,|；|;|\band\b)", folded)
            matches = [clause for clause in clauses if re.search(pattern, clause)
                       and any(label in clause for label in labels)]
            if len(matches) != 1:
                raise ValueError("scene_edit_quantity_scope_ambiguous")
            scoped = matches[0]
            if sum(op.get("target") == operation.get("target") for op in operations) > 1:
                if any(r.get("subject") == entity["entity_id"] or r.get("reference") == entity["entity_id"]
                       for r in edit.get("relations") or []):
                    raise ValueError("scene_edit_quantity_scope_ambiguous")
                original_id = entity["entity_id"]
                new_id = original_id + "_remove_scope"
                if new_id in by_id:
                    raise ValueError("scene_edit_quantity_scope_ambiguous")
                entity = {**entity, "entity_id": new_id}
                entities.append(entity)
                by_id[new_id] = entity
                operation["target"] = new_id
                changed = True
        mentions = [(match.start(), label) for label in labels
                    for match in re.finditer(re.escape(label), scoped)]
        if not mentions:
            continue
        # Use the closest noun mention to the operation's local wording.
        positions = sorted({position for position, _ in mentions})
        candidates = []
        for position in positions:
            nearby = scoped[max(0, position - 24):position]
            nearby = re.split(r"(?:,|，|;|；|然后|接着|再|\band\b|和)", nearby)[-1].strip()
            if all_words.search(nearby):
                if not re.search(r"(?:not|no|不是|并非)\s*(?:all|所有|全部)", nearby):
                    candidates.append((position, None, True))
                continue
            quantity = count_pattern.search(nearby)
            if quantity:
                count = _parse_scene_quantity(quantity.group(1))
                if count is not None:
                    candidates.append((position, count, False))
                    continue
            english = re.search(r"\b(one|two|three|four|five|six|seven|eight|nine|ten)(?:\s+of\s+(?:the\b\s*)?)?\s*$", nearby)
            if english:
                candidates.append((position, english_counts[english.group(1)], False))
        if not candidates:
            if entity.get("select_count_from_candidates"):
                entity["select_count_from_candidates"] = False
                changed = True
            if (entity.get("quantity_mode") == "all" and entity.get("count", 1) == 1
                    and not entity.get("all_available")):
                entity["quantity_mode"] = "single"
                changed = True
            continue
        # A single entity may be repeated in a compound instruction. Require
        # a consistent explicit quantity rather than guessing which clause wins.
        quantities = {(count, all_available) for _, count, all_available in candidates}
        if len(quantities) != 1:
            continue
        count, all_available = next(iter(quantities))
        entity["quantity_mode"] = "all"
        if all_available:
            entity["count"] = 1
            entity["all_available"] = True
            entity["select_count_from_candidates"] = False
        elif count == 1 and not re.search(r"任选|随便选|任意|\bany (?:one|single)\b", scoped):
            # A count of one identifies no particular instance. Preserve
            # normal grounding (including descriptive filters and ties).
            entity.update(count=1, quantity_mode="single", all_available=False,
                          select_count_from_candidates=False)
        else:
            entity["count"] = count
            entity["all_available"] = False
            entity["select_count_from_candidates"] = True
            if count > 1:
                selectors = {"最前面": "frontmost", "最前边": "frontmost", "最上面": "frontmost",
                             "最后面": "backmost", "最左边": "leftmost", "最右边": "rightmost"}
                prefix = folded[:positions[0]]
                kinds = {kind for label, kind in selectors.items() if label in prefix}
                if len(kinds) == 1:
                    relations = list(edit.get("relations") or [])
                    kind = next(iter(kinds))
                    if not any(r.get("subject") == entity.get("entity_id") and r.get("relation") == kind for r in relations):
                        relations.append({"scope": "selection", "subject": entity["entity_id"], "relation": kind})
                    edit = {**edit, "relations": relations}
        changed = True
    return {**value, "scene_edit": {**edit, "entities": entities, "operations": operations}} if changed else value


def _normalize_recovery_comparative_selection(value, instruction):
    """Turn short recovery phrases into an extremum selector.

    In a failed robot-task chain, ``左边的`` means the leftmost candidate,
    not the whole left half of the table.  The latter is a valid layout/region
    relation and must remain ``left``.  This narrow normalization only applies
    to an accepted robot task: an explicitly named noun selects that role;
    a standalone cue selects the unique source role. It never changes
    scene-edit placement semantics or another object's selection.
    """
    if not isinstance(value, dict) or value.get("status") != "accepted" \
            or value.get("turn_kind") != "robot_task":
        return value
    text = str(instruction or "").casefold()
    cues = (("左边的", "leftmost"), ("左边那个", "leftmost"), ("左面的", "leftmost"),
            ("右边的", "rightmost"), ("右边那个", "rightmost"), ("右面的", "rightmost"),
            ("前面的", "frontmost"), ("前面那个", "frontmost"), ("后面的", "backmost"),
            ("后面那个", "backmost"),
            ("the left ", "leftmost"), ("the right ", "rightmost"),
            ("the front ", "frontmost"), ("the back ", "backmost"))
    entities = value.get("entities") or []
    operations = value.get("operations") or []
    source_ids = {item.get("source") for item in operations if isinstance(item, dict) and item.get("source")}
    relations = [dict(item) for item in value.get("relations") or [] if isinstance(item, dict)]
    for cue, selected in cues:
        if cue not in text:
            continue
        # Bind the adjective to its noun, never blindly to the grasp source.
        suffixes = [text[m.end():].lstrip() for m in re.finditer(re.escape(cue), text)]
        matches = {e.get("entity_id") for e in entities if any(
            suffix.startswith(str(name).casefold()) for suffix in suffixes for name in
            [e.get("semantic_name"), e.get("entity_id"), *(e.get("aliases") or []), *(e.get("tags") or [])]
            if name)}
        if text.rstrip("。！？!? ") == cue and len(source_ids) == 1:
            matches = source_ids
        if len(matches) != 1:
            continue
        subject = next(iter(matches))
        matching = [r for r in relations if r.get("scope", "selection") == "selection" and r.get("subject") == subject]
        for relation in matching:
            if relation.get("relation") == selected.removesuffix("most") and relation.get("reference") in {None, "table", "桌子", "桌面"}:
                relation.update(relation=selected, reference=None)
        if not matching:
            relations.append({"scope":"selection", "subject":subject,"relation":selected,"reference":None})
    return {**value, "relations": relations}


def _repair_live_top_view_replace_clarification(value, instruction, catalog):
    """Interpret unqualified tabletop 'topmost' as frontmost in the top view."""
    if not isinstance(value, dict) or value.get("status") != "clarification_required":
        return value
    question = str(value.get("clarification_question") or "")
    if not ("最上面" in instruction or "最上方" in instruction) or not ("Y" in question and "Z" in question):
        return value
    if any(token in instruction for token in ("最高", "高度", "Z轴", "z轴")):
        return value
    match = re.search(r"(?:换成|替换成|替换为|更换为)\s*([\w一-龥 -]+)", instruction)
    if not match:
        return value
    source_text, replacement_text = instruction[:match.start()], match.group(1).strip(" ，,。.!！?？\t\n")
    source = _catalog_match(source_text, catalog)
    replacement = _catalog_match(replacement_text, catalog)
    replacement = [item for item in replacement if item.selectable_for_add]
    if len(source) != 1 or len(replacement) != 1:
        return value
    source_item, replacement_item = source[0], replacement[0]
    source_id = re.sub(r"\W+", "_", source_item.name.casefold()).strip("_") or "source"
    replacement_id = re.sub(r"\W+", "_", replacement_item.name.casefold()).strip("_") or "replacement"
    edit = {"scene_basis": "current",
            "entities": [{"entity_id": source_id, "semantic_name": source_item.name,
                          "category": source_item.category or "object", "count": 1,
                          "quantity_mode": "candidate_pool"},
                         {"entity_id": replacement_id, "semantic_name": replacement_item.name,
                          "category": replacement_item.category or "object", "count": 1,
                          "quantity_mode": "single"}],
            "relations": [{"scope": "selection", "subject": source_id,
                           "relation": "frontmost", "reference": None}],
            "asset_choices": [{"entity_id": replacement_id, "asset_key": replacement_item.asset_key}],
            "operations": [{"operation": "replace", "target": source_id,
                            "replacement_entity": replacement_id}]}
    return {**value, "status": "accepted", "turn_kind": "scene_edit",
            "clarification_question": None, "scene_edit": edit, "scene_query": None,
            "session_control": None, "robot_setup_request": None,
            "robot_asset_switch": None, "robot_asset": None, "gripper_asset": None,
            "camera_asset": None, "profile_id": None, "entities": [], "operations": [], "relations": []}


def _repair_live_posture_clarification(value, instruction, catalog):
    """Recover only a simple, explicit supported target-posture request."""
    if not isinstance(value, dict) or value.get("status") not in {"accepted", "clarification_required"}:
        return value
    match = re.fullmatch(r"\s*(?:把|将)?\s*(.+?)\s*(放平|放倒|平放|立起来|竖起来|竖放|立起)\s*[。！!]?\s*", instruction)
    if not match or catalog is None:
        return value
    subject, word = match.groups()
    items = _catalog_match(subject, catalog)
    if len(items) != 1 or subject.strip() not in {items[0].name, *items[0].aliases}:
        return value
    item = items[0]
    posture = "flat" if word in {"放平", "放倒", "平放"} else "upright"
    if value.get("status") == "accepted":
        edit = value.get("scene_edit")
        if value.get("turn_kind") != "scene_edit" or not isinstance(edit, dict):
            return value
        operations = edit.get("operations") or []
        entities = edit.get("entities") or []
        if len(operations) != 1 or len(entities) != 1:
            return value
        operation, entity = operations[0], entities[0]
        if (not isinstance(operation, dict) or not isinstance(entity, dict)
                or operation.get("operation") != "orient" or operation.get("posture") is not None
                or operation.get("target") != entity.get("entity_id")
                or entity.get("semantic_name") != item.name):
            return value
        return {**value, "scene_edit": {**edit, "operations": [{**operation, "posture": posture}]}}
    edit = {"scene_basis": "current", "entities": [{"entity_id": "target",
            "semantic_name": item.name, "category": item.category or "object"}],
            "relations": [], "asset_choices": [], "operations": [{"operation": "orient",
            "target": "target", "posture": posture}]}
    return {**value, "status": "accepted", "turn_kind": "scene_edit", "clarification_question": None,
            "scene_edit": edit, "scene_query": None, "session_control": None,
            "robot_setup_request": None, "robot_asset_switch": None,
            "entities": [], "operations": [], "relations": []}


def _repair_live_explicit_instance_delete(value, instruction, scene_context, catalog):
    """Resolve an explicit scene-instance ID when Qwen asks what it means."""
    if not isinstance(value, dict) or value.get("status") != "clarification_required":
        return value
    text = instruction.casefold()
    if not re.search(r"\b(delete|remove)\b|删除|移除|删掉|去掉", text):
        return value
    if re.search(r"(?:不要|别|禁止)\s*(?:删除|移除|删掉|去掉)|\b(do not|don't)\s+(?:delete|remove)\b", text):
        return value
    id_list = r"((?:#?\d+)(?:\s*(?:[,，、和及]\s*|\s+)#?\d+)*)"
    patterns = (
        rf"(?:scene\s*object|object|instance)\s*_?\s*ids?\s*(?:are|为|是|=|:)?\s*{id_list}",
        rf"(?:对象\s*id|实例\s*id|对象编号|实例编号)\s*(?:为|是|=|:)?\s*{id_list}",
        rf"(?<![A-Za-z0-9_])id\s*(?:为|是|=|:)?\s*{id_list}",
    )
    id_groups = [match.group(1) for pattern in patterns for match in re.finditer(pattern, text)]
    ids = list(dict.fromkeys(int(value) for group in id_groups
                             for value in re.findall(r"\d+", group)))
    if not ids or not isinstance(scene_context, dict):
        return value
    objects = scene_context.get("objects")
    if not isinstance(objects, list):
        return value
    by_id = {item["object_id"]: item for item in objects if isinstance(item, dict)
             and type(item.get("object_id")) is int}
    if any(identifier not in by_id for identifier in ids):
        return value
    matches = [by_id[identifier] for identifier in ids]
    semantics = {str(item.get("semantic_name") or "").strip().casefold() for item in matches}
    categories = {str(item.get("category") or "").strip() for item in matches}
    if len(semantics) != 1 or not next(iter(semantics)) or len(categories) != 1 or not next(iter(categories)):
        return value
    semantic_name = str(matches[0]["semantic_name"]).strip()
    category = str(matches[0]["category"]).strip()
    semantic_folded = semantic_name.casefold()
    if catalog is not None:
        named_assets = _catalog_match(instruction, catalog)
        named = [item for item in named_assets
                 if item.name.casefold() == semantic_folded
                 or semantic_folded in {alias.casefold() for alias in item.aliases}]
        extras = [item for item in named_assets if item not in named
                  and (item.category or "").casefold() not in {"surface", "support_surface", "table"}]
        if len(named) > 1 or extras:
            return value
        object_names = {str(item.get("object_name") or "").casefold() for item in matches}
        if not named and semantic_folded not in text and not any(name and name in text for name in object_names):
            return value
    else:
        object_names = {str(item.get("object_name") or "").casefold() for item in matches}
        if semantic_folded not in text and not any(name and name in text for name in object_names):
            return value
    entity_id = re.sub(r"\W+", "_", semantic_name.casefold()).strip("_") or "target"
    edit = {
        "scene_basis": "current",
        "entities": [{"entity_id": entity_id, "semantic_name": semantic_name,
                      "category": category, "count": len(ids),
                      "quantity_mode": "all" if len(ids) > 1 else "single",
                      "scene_object_ids": ids}],
        "asset_choices": [], "relations": [],
        "operations": [{"operation": "remove", "target": entity_id}],
    }
    return {**value, "status": "accepted", "turn_kind": "scene_edit",
            "clarification_question": None, "scene_edit": edit, "scene_query": None,
            "session_control": None, "robot_setup_request": None,
            "robot_asset_switch": None, "entities": [], "operations": [], "relations": []}


class QwenHTTPProvider:
    """OpenAI-compatible Qwen adapter with strict Brain contracts."""

    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str = "",
        timeout: float = 120.0,
        structured_output: bool = True,
        *,
        client: httpx.Client | None = None,
        transport: httpx.BaseTransport | None = None,
        planner_max_completion_tokens: int = 1024,
        skill_planning_response_format: str = "json_schema",
        understanding_wire_format: str = "compact_v1",
        asset_catalog=None,
        live_catalog: bool | None = None,
        atomic_skill_prompt_path: str | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.timeout = timeout
        self.structured_output = structured_output
        self.planner_max_completion_tokens = planner_max_completion_tokens
        self.skill_planning_response_format = skill_planning_response_format
        if understanding_wire_format not in {"full", "compact_v1"}:
            raise ValueError("unknown_understanding_wire_format")
        self.understanding_wire_format = understanding_wire_format
        if client is not None and transport is not None:
            raise ValueError("supply either client or transport")
        self.client, self.transport = client, transport
        # A transport/client supplied by a test or replay harness is an
        # explicit compatibility boundary: it does not represent the live
        # Qwen endpoint used by the release service.  Live HTTP (the default,
        # with neither injected object) receives and must satisfy the
        # request-scoped OLS v3.1 catalog.  Callers that wrap a real endpoint
        # with a custom client can opt in explicitly with ``live_catalog``.
        self.live_catalog = (client is None and transport is None) if live_catalog is None else bool(live_catalog)
        self.calls: list[dict[str, Any]] = []
        self.turn_id: str | None = None
        self.last_raw_values: dict[str, Any] = {}
        self.last_raw_text: dict[str, str] = {}
        self.asset_catalog_prompt = ""
        self.asset_catalog_sha256 = None
        self.asset_catalog_snapshot = None
        self.atomic_skill_prompt_path = atomic_skill_prompt_path
        from .prompts import build_atomic_skill_prompt, build_dual_atomic_skill_prompt
        with span("planning.skill_prompt.load", component="brain.planning",
                  source="models/qwen_http.py:QwenHTTPProvider.__init__") as timing:
            self.atomic_skill_prompt, self.atomic_skill_source_sha256 = build_atomic_skill_prompt(
                atomic_skill_prompt_path
            )
            self.dual_atomic_skill_prompt, self.dual_atomic_skill_source_sha256 = build_dual_atomic_skill_prompt(
                atomic_skill_prompt_path)
            if timing is not None:
                timing.annotate(skill_prompt_source="control_skill_md" if self.atomic_skill_source_sha256 else "bundled_fallback",
                                skill_md_sha256=self.atomic_skill_source_sha256,
                                skill_prompt_chars=len(self.atomic_skill_prompt),
                                skill_prompt_bytes=len(self.atomic_skill_prompt.encode("utf-8")))
        if asset_catalog is not None:
            self.set_asset_catalog(asset_catalog)

    def set_asset_catalog(self, assets, aliases=None, registered_profiles=None) -> None:
        from .prompts import _snapshot_for_assets
        self.asset_catalog_snapshot = _snapshot_for_assets(
            assets, aliases=aliases, registered_profiles=registered_profiles)
        self.asset_catalog_prompt, self.asset_catalog_sha256 = build_asset_catalog_prompt(
            self.asset_catalog_snapshot, aliases=aliases, snapshot=self.asset_catalog_snapshot,
            registered_profiles=registered_profiles, compact=self.understanding_wire_format == "compact_v1")

    def begin_turn(self, request_id: str) -> None:
        """Scope the raw model evidence to one turn.

        ``_call`` only replaces the stage it actually runs, so a provider
        shared by every session would otherwise carry an earlier turn's answer
        into this turn's ``debug/raw_model_response.txt``.  ``turn_id`` makes a
        stale dump falsifiable instead of merely unlikely.
        """
        self.turn_id = request_id
        self.last_raw_values.clear()
        self.last_raw_text.clear()

    def _redact(self, text):
        return text.replace(self.api_key, "[REDACTED]") if self.api_key else text

    def build_understanding_request(self, request: TaskUnderstandingRequest) -> QwenStageRequest:
        """Build the canonical task-understanding wire request."""
        from .understanding_wire import compact_prompt, compact_schema
        if request.asset_catalog is not None and (
                self.asset_catalog_snapshot is None or
                request.asset_catalog.revision != self.asset_catalog_snapshot.revision):
            self.set_asset_catalog(request.asset_catalog)
        compact = self.understanding_wire_format == "compact_v1"
        from ..semantics.layout_selection import selection_evidence
        evidence = selection_evidence(request.instruction, request.asset_catalog)
        make_schema = compact_schema if compact else task_understanding_v3_wire_schema
        schema = make_schema(layout_evidence=evidence)
        payload = self._understanding_payload(request)
        if request.asset_catalog is not None:
            from .request_schema import constrain_landing_basis, reference_schema
            schema = reference_schema(schema, request.instruction, compact=compact,
                                      focus=request.scene_context.get("focus"), markers=request.scene_context.get("focus_markers"))
            constrain_landing_basis(schema, request.instruction, compact=compact)
            if compact:
                from .request_schema import constrain_qualitative_scale
                constrain_qualitative_scale(schema, request.instruction)
            if evidence:
                payload["layout_member_evidence"] = evidence
            if request.layout_operation_hint == "rearrange":
                from .request_schema import constrain_tabletop_anchors
                constrain_tabletop_anchors(schema, request.scene_context, request.instruction, compact=compact)
            if request.layout_operation_hint:
                definition = schema["$defs"]["ArrangementSpec"]
                op_key, member_key = ("op", "mb") if compact else ("operation", "members")
                definition["properties"][op_key] = {"type": "string", "const": request.layout_operation_hint}
                if request.layout_operation_hint == "rearrange" and (not request.scene_context.get("arrangements")
                        or "[dialogue_" in request.instruction):
                    definition["properties"][member_key]["minItems"] = 1
                    definition["required"] = list(dict.fromkeys([*definition.get("required", []), member_key]))
            # A bare plural focus binds the whole previously selected set.
            # Explicit spatial qualifiers still belong to the current clause.
            from ..semantics.layout_membership import whole_focus_layout
            if request.layout_order_only or whole_focus_layout(request):
                relation_key = "ls" if compact else "selection_relations"
                schema["$defs"]["ArrangementSpec"]["properties"][relation_key] = {"type": "array", "const": [], "maxItems": 0}
            counts = request.scene_context.get("focused_member_counts") or {}
            if whole_focus_layout(request) and counts:
                # Use the actual selected instances, including mixed asset types.
                items = {"mode": "counts", "assets": [{"alias": name, "count": count} for name,count in counts.items()],
                         "requested_count": sum(counts.values()), "count_mode": "exact"}
                if compact:
                    from .understanding_wire import FIELDS
                    items = {FIELDS[k]: ([{FIELDS[a]: b for a,b in member.items()} for member in val]
                                          if k == "assets" else val) for k,val in items.items()}
                schema["$defs"]["ArrangementSpec"]["properties"]["it" if compact else "items"] = {"const": items}
            if request.layout_order_hint and compact:
                for branch in schema["$defs"]["ArrangementPattern"].get("anyOf", []):
                    if branch.get("properties", {}).get("ki", {}).get("const") in {"line", "alternating"}:
                        branch["properties"]["ax"] = {"type": "string", "const": request.layout_order_hint}
                        branch["required"] = list(dict.fromkeys([*branch.get("required", []), "ax"]))
        prompt = compact_prompt(TASK_UNDERSTANDING_PROMPT) if compact else TASK_UNDERSTANDING_PROMPT
        if request.scene_context.get("focused_member_counts"):
            payload["group_binding"] = {"members_by_semantic_name": request.scene_context["focused_member_counts"],
                "rule": "对整组共同编辑时，每种语义名分别建立实体，并各自引用对应的完整焦点子集。同一位移适用于每个目标，不要将多个资产名拼接成一个名称。"}
        prompt += self.asset_catalog_prompt
        if request.scene_context.get("task_recipes"):
            from .prompts import cooperative_understanding_rules
            from .request_schema import cooperative_operation_schema
            schema = cooperative_operation_schema(schema, compact=compact)
            prompt += cooperative_understanding_rules(compact)
        if request.asset_catalog is not None:
            from .request_schema import require_robot_targets
            require_robot_targets(schema, compact=compact, instruction=request.instruction)
        return QwenStageRequest(
            stage="task_understanding", prompt=prompt,
            content=prompt_payload(payload),
            schema=schema,
            response_format="json_schema" if self.structured_output else "text",
        )

    def build_vision_request(self, frame: CameraFrame,
                             entities: list[VisionEntity]) -> QwenStageRequest:
        """Build the canonical image-plus-entity grounding request."""
        if frame.rgb is None:
            raise QwenProviderError("vision_grounding: RGB frame is missing")
        content = [
            {"type": "text", "text": prompt_payload({
                "entities": [item.model_dump(mode="json") for item in entities]
            })},
            {"type": "image_url", "image_url": {
                "url": f"data:image/png;base64,{base64.b64encode(frame.rgb).decode('ascii')}"
            }},
        ]
        return QwenStageRequest(
            stage="vision_grounding",
            prompt=VISION_GROUNDING_PROMPT,
            content=content,
            schema=VisionGroundingOutput.model_json_schema(),
            response_format="json_schema" if self.structured_output else "text",
        )

    @timed("planning.context_pack", component="brain.models")
    def build_atomic_planning_request(self, context) -> QwenStageRequest:
        """Build the control atomic-skill request used by the live planner."""
        from ..contracts.commands_atomic import AtomicCommandDraft
        budget = min(self.planner_max_completion_tokens,
                     256 + 512 * max(len(context.operations), 1))
        prompt = self.atomic_skill_prompt
        if len(context.operations) > 1:
            prompt += ("\n本请求是一个连续机器人操作段：按 operations 顺序生成一份完整 commands，"
                       "所有操作共用控制端的运行时状态。保留跨操作持物关系，不在子任务边界"
                       "额外初始化或回 home；用户明确要求或技能规范确有要求的动作仍须保留。"
                       "command_id 在整份文档中唯一，不省略任何操作。")
        return QwenStageRequest(
            stage="skill_planning",
            prompt=prompt,
            content=prompt_payload(context.model_dump(mode="json", exclude_none=True)),
            schema=AtomicCommandDraft.model_json_schema(),
            response_format=(self.skill_planning_response_format
                             if self.structured_output else "text"),
            max_completion_tokens=budget,
        )

    def _call(self, stage: str, prompt: str, content, schema: dict[str, Any], parse=None, *,
              max_completion_tokens=None, response_format: str | None = None,
              retry_index=0, retry_reason=None):
        request = QwenStageRequest(
            stage=stage,
            prompt=prompt,
            content=content,
            schema=schema,
            response_format=response_format or ("json_schema" if self.structured_output else "text"),
            max_completion_tokens=max_completion_tokens,
        )
        return self._call_request(request, parse, retry_index=retry_index, retry_reason=retry_reason)

    @timed("qwen.call", component="brain.models")
    def _call_request(self, request: QwenStageRequest, parse=None, *, retry_index=0, retry_reason=None):
        """Execute one already-built request and retain historical diagnostics."""
        from ..response_language import language
        if request.stage in {"task_understanding", "composite_understanding", "task_decomposition", "failure_context"}:
            request = replace(request, prompt=request.prompt +
                "\nWrite user-facing questions in " + language() + ". Keep protocol keys and enum values unchanged.")
        stage = request.stage
        prompt = request.prompt
        schema = request.schema
        format_kind = request.response_format
        with span("planning.prompt_pack", component="brain.models", source="models/qwen_http.py:QwenStageRequest.payload", stage=stage):
            payload = request.payload(self.model)
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        request_id = uuid.uuid4().hex
        headers["X-Request-ID"] = request_id
        url = urlsplit(self.base_url)
        summary_url = urlunsplit((url.scheme, url.netloc.rsplit("@", 1)[-1], url.path, "", ""))
        record = {"stage":stage, "status":"failed", "request_id":request_id,
                  "model":self.model, "base_url":summary_url, "finish_reason":None, "usage":None}
        # Keep the real model-input identity in evidence without persisting the
        # full prompt or JSON schema.  This lets a C7 run prove which prompt
        # and contract were used while keeping local asset names/paths out of
        # the diagnostic record.
        record["prompt_bytes"] = len(prompt.encode("utf-8"))
        record["user_content_bytes"] = len(json.dumps(request.content, ensure_ascii=False).encode("utf-8")) if not isinstance(request.content, str) else len(request.content.encode("utf-8"))
        record["prompt_sha256"] = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
        record["schema_sha256"] = hashlib.sha256(
            json.dumps(schema, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        # ``schema_sha256`` identifies the contract the answer was parsed against;
        # ``response_format`` records whether that contract was also sent to the
        # endpoint.  The atomic planning round validates locally without pinning
        # a server-side grammar.
        record["response_format"] = format_kind
        if retry_index:
            record.update(retry_index=retry_index, retry_reason=retry_reason)
        if stage == "task_understanding":
            record["wire_format"] = self.understanding_wire_format
        if stage == "task_understanding" and self.asset_catalog_sha256:
            record["asset_catalog_sha256"] = self.asset_catalog_sha256
            if self.asset_catalog_snapshot is not None:
                record["catalog_revision"] = self.asset_catalog_snapshot.revision
        if stage == "skill_planning" and self.atomic_skill_source_sha256:
            record["skill_md_sha256"] = self.atomic_skill_source_sha256
            record["skill_md_path"] = self.atomic_skill_prompt_path
        started = time.monotonic()
        self.last_raw_text.pop(stage, None)
        self.last_raw_values.pop(stage, None)
        if stage == "task_understanding":
            # A failed retry must not retain the previous response's expansion.
            self.last_raw_text.pop("task_understanding_canonical", None)
            self.last_raw_values.pop("task_understanding_canonical", None)
        response = None
        http_timing = None
        try:
            with span("qwen.http_wait", component="qwen", source="models/qwen_http.py:QwenHTTPProvider._call_request",
                      stage=stage, http_request_id=request_id, requests=1, wait_kind="http",
                      prompt_chars=len(prompt), response_format=format_kind,
                      retry_index=retry_index, retry_reason=retry_reason,
                      prompt_tokens=None, completion_tokens=None, total_tokens=None) as http_timing:
                if http_timing is not None:
                    http_timing.annotate(request_body_bytes=len(json.dumps(payload, ensure_ascii=False).encode("utf-8")),
                                         prompt_bytes=len(prompt.encode("utf-8")))
                if self.client is not None:
                    response = self.client.post(f"{self.base_url}/chat/completions", headers=headers, json=payload, timeout=self.timeout)
                else:
                    with httpx.Client(transport=self.transport) as client:
                        response = client.post(f"{self.base_url}/chat/completions", headers=headers, json=payload, timeout=self.timeout)
            record["http_status"] = response.status_code
            record["response_request_id"] = response.headers.get("x-request-id")
            self.last_raw_text[stage] = self._redact(response.text)
            response.raise_for_status()
            body = response.json()
            if not isinstance(body, dict):
                raise QwenProviderError("response body must be an object")
            usage = body.get("usage")
            # Only timings returned on this HTTP response are attributable.
            record["completion_id"] = body.get("id")
            if isinstance(body.get("timings"), dict):
                record["server_timings"] = {k: v for k, v in body["timings"].items()
                                             if isinstance(v, (int, float)) and not isinstance(v, bool)}
            if isinstance(usage, dict):
                record["usage"] = {k:v for k,v in usage.items() if k in {"prompt_tokens", "completion_tokens", "total_tokens"} and isinstance(v, int)}
                record.update(record["usage"])
            choice = body["choices"][0]
            record["finish_reason"] = choice.get("finish_reason")
            raw = choice["message"]["content"]
            if not isinstance(raw, str):
                raise QwenProviderError(f"{stage}: response content is not text")
            self.last_raw_text[stage] = self._redact(raw)
            if record["finish_reason"] == "length":
                raise QwenProviderError("model_output_truncated")
            with span("qwen.json_parse", component="brain.models", source="models/qwen_http.py:_extract_json", stage=stage):
                value = _extract_json(raw)
            self.last_raw_values[stage] = deepcopy(value)
            with span("qwen.semantic_validate", component="brain.models", source="models/qwen_http.py:QwenHTTPProvider._call_request", stage=stage):
                result = parse(value) if parse else value
            record["status"] = "succeeded"
            return result
        except BrainError as exc:
            # The model response reached the endpoint and parsed as JSON, but
            # the Brain rejected its semantic contract. Preserve the precise
            # stage/code instead of wrapping it as a provider transport error.
            # A provider call itself completed with an unusable model output;
            # keep the call record in the historical ``failed`` bucket while
            # exposing the precise semantic code separately.
            record["status"] = "failed"
            record["error"] = self._redact(f"{type(exc).__name__}: {exc}")
            record["error_code"] = exc.issue.code
            # Keep the provider boundary exception stable for callers while
            # preserving the semantic/protocol code for AgentApplication and
            # the task result.  Transport failures remain provider_error;
            # model JSON that parses but violates a contract is not silently
            # relabeled as a network/provider failure.
            raise QwenProviderError(f"{stage}: {record['error']}", code=exc.issue.code) from exc
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError, QwenProviderError) as exc:
            record["error"] = self._redact(f"{type(exc).__name__}: {exc}")
            text = str(exc)
            semantic_prefixes = (
                "task_semantic_invalid", "scene_edit_", "scene_replace_", "query_",
                "dialogue_", "motion_distance_evidence_missing", "motion_clause_binding_ambiguous",
            )
            # A VLM response can be valid JSON but still violate the strict
            # detection contract (for example, a reversed bbox).  This is a
            # model-output schema problem, not transport failure, and must be
            # distinguishable in the task report/UI.
            if isinstance(exc, QwenProviderError) and exc.code != "provider_error":
                code = exc.code
            elif stage == "vision_grounding" and isinstance(exc, ValidationError):
                code = "vision_output_schema_invalid"
            else:
                code = "semantic_protocol_error" if text.startswith(semantic_prefixes) else "provider_error"
            if text in {"motion_distance_evidence_missing", "motion_clause_binding_ambiguous",
                        "placement_offset_evidence_missing", "placement_offset_basis_mismatch",
                        "placement_offset_reference_conflict", "measurement_binding_mismatch"}:
                code = text
            if code == "semantic_protocol_error":
                record["status"] = "rejected"
            if stage == "layout_planning" and isinstance(exc, ValidationError):
                code = "provider_output_schema_invalid"
            if stage == "skill_planning" and isinstance(exc, ValidationError):
                invalid_skill = any(e["loc"][-1:] in (("skill",), ("skill_name",)) and e["type"] == "enum"
                                    for e in exc.errors())
                code = "planner_unknown_skill" if invalid_skill else "skill_plan_output_invalid"
            record["error_code"] = code
            raise QwenProviderError(f"{stage}: {record['error']}", code=code) from exc
        finally:
            record["elapsed_seconds"] = time.monotonic() - started
            self.calls.append(record)
            # Reuse the provider's existing usage record; never estimate tokens
            # from characters or put raw responses/exception text in PerfTrace.
            if http_timing is not None:
                if response is not None:
                    http_timing.annotate(response_chars=len(response.text))
                http_timing.annotate(**{key: record[key] for key in (
                    "prompt_tokens", "completion_tokens", "total_tokens", "finish_reason",
                    "http_status", "skill_md_sha256", "status") if key in record})

    def understand(self, request: TaskUnderstandingRequest) -> TaskIntent:
        """Legacy TaskIntent adapter backed by the same v3 wire contract.

        ``understand_turn`` is the canonical route-aware API.  This method is
        retained for providers implementing the older TaskUnderstandingProvider
        protocol, but it must not reintroduce the historical v2 prompt/schema
        pair.  Non-robot routes are deliberately rejected because this method
        cannot represent their payloads as TaskIntent.
        """
        turn = self.understand_turn(request)
        if turn.task_intent is None:
            raise QwenProviderError("task_semantic_invalid: task understanding did not return robot_task",
                                    code="semantic_protocol_error")
        return turn.task_intent

    @timed("qwen.task_understanding", component="brain.models")
    def understand_composite(self, request: TaskUnderstandingRequest):
        from jsonschema import Draft202012Validator
        from jsonschema.exceptions import ValidationError as SchemaValidationError
        from .composite_understanding import composite_wire_schema, COMPOSITE_ENVELOPE_RULES
        from ..contracts.composite_turn import CompositeTask
        if request.asset_catalog is None and self.asset_catalog_snapshot is not None:
            request = request.model_copy(update={"asset_catalog": self.asset_catalog_snapshot})
        base = self.build_understanding_request(request)
        schema = composite_wire_schema(base.schema)

        def parse(value):
            try:
                Draft202012Validator(schema).validate(value)
            except SchemaValidationError as exc:
                path = ".".join(str(part) for part in exc.absolute_path) or "$"
                raise QwenProviderError(f"composite_understanding: {path}: {exc.message}",
                                        code="provider_output_schema_invalid") from exc
            phases, canonical = [], []
            for phase in value["phases"]:
                payload = phase["payload"]
                if self.understanding_wire_format == "compact_v1":
                    from .understanding_wire import decode
                    payload = decode(payload)
                from .request_schema import validate_reference_authority
                payload = validate_reference_authority(payload, phase["instruction"],
                    focus=request.scene_context.get("focus"), markers=request.scene_context.get("focus_markers"))
                turn = parse_qwen_turn(payload, phase["instruction"])
                from ..semantics.layout_membership import ordering_evidence, preserve_ordering
                axis, order_only = ordering_evidence(phase["instruction"])
                turn = preserve_ordering(turn, request.model_copy(update={"layout_order_hint": axis,
                                                                          "layout_order_only": order_only}))
                from ..semantics.attribute_evidence import preserve_edit_colors
                turn, color_evidence = preserve_edit_colors(turn, request.model_copy(
                    update={"instruction": phase["instruction"]}))
                if color_evidence:
                    self.last_raw_text["composite_color_evidence"] = json.dumps(color_evidence, ensure_ascii=False)
                if request.asset_catalog is not None:
                    self._validate_live_asset_choices(payload, request.model_copy(
                        update={"instruction": phase["instruction"]}))
                phases.append(turn.model_copy(update={"asset_catalog_revision":
                    request.asset_catalog.revision if request.asset_catalog is not None else None}))
                canonical.append(payload)
            result = CompositeTask(instruction=request.instruction, phases=phases)
            self.last_raw_values["composite_understanding_canonical"] = deepcopy(canonical)
            self.last_raw_text["composite_understanding_canonical"] = json.dumps(canonical, ensure_ascii=False)
            return result

        return self._call_request(replace(base, stage="composite_understanding",
            prompt=base.prompt + COMPOSITE_ENVELOPE_RULES, schema=schema), parse)

    def understand_turn(self, request: TaskUnderstandingRequest):
        if request.asset_catalog is None and self.asset_catalog_snapshot is not None:
            # Direct callers use the same immutable snapshot for prompt,
            # revision and validation, just like BrainPipeline callers.
            request = request.model_copy(update={"asset_catalog": self.asset_catalog_snapshot})
        if request.asset_catalog is not None and (
                self.asset_catalog_snapshot is None
                or request.asset_catalog.revision != self.asset_catalog_snapshot.revision):
            # A direct caller may provide a fresh per-turn snapshot without
            # going through BrainPipeline. Keep the prompt and structured body
            # on exactly the same catalog revision.
            self.set_asset_catalog(request.asset_catalog)
        def parse(value):
            if request.asset_catalog is not None and self.understanding_wire_format == "compact_v1":
                from jsonschema import Draft202012Validator, ValidationError as SchemaValidationError
                try:
                    Draft202012Validator(stage_request.schema).validate(value)
                except SchemaValidationError as exc:
                    raise QwenProviderError(str(exc), code="provider_output_schema_invalid") from exc
            if self.understanding_wire_format == "compact_v1":
                from .understanding_wire import decode
                try:
                    value = decode(value)
                except (ValueError, KeyError, TypeError) as exc:
                    raise QwenProviderError(str(exc), code="provider_output_schema_invalid") from exc
                except Exception as exc:
                    from jsonschema import ValidationError as SchemaValidationError
                    if not isinstance(exc, SchemaValidationError):
                        raise
                    raise QwenProviderError(str(exc), code="provider_output_schema_invalid") from exc
                self.last_raw_values["task_understanding_canonical"] = deepcopy(value)
                self.last_raw_text["task_understanding_canonical"] = json.dumps(value, ensure_ascii=False)
            # Old replay fixtures may opt into the narrow formatting adapter,
            # but live v3.1 requests must be interpreted exactly as emitted.
            # In particular, do not rewrite cup/mug or invent replacement
            # entities after the catalog has been supplied.
            if request.asset_catalog is None:
                value = _repair_explicit_replace(value, request.instruction)
                value = _repair_explicit_selector_clarification(value, request.instruction)
            else:
                value = _repair_live_posture_clarification(value, request.instruction, request.asset_catalog)
                value = _repair_live_replace_entity(value, request.instruction, request.asset_catalog)
                value = _repair_live_scene_edit_quantity(value, request.instruction,
                                                         request.asset_catalog)
                value = _repair_live_top_view_replace_clarification(
                    value, request.instruction, request.asset_catalog)
                value = _repair_live_color_update_selector(value, request.instruction,
                                                           request.asset_catalog)
                value = _repair_live_color_add_clarification(value, request.instruction,
                                                             request.asset_catalog)
                value = _repair_live_explicit_instance_delete(
                    value, request.instruction, request.scene_context, request.asset_catalog)
                value = _normalize_recovery_comparative_selection(value, request.instruction)
                value = _repair_drawer_push_synonym(value, request.instruction)
            if request.asset_catalog is not None or request.scene_context.get("focus"):
                from .request_schema import validate_reference_authority
                value = validate_reference_authority(value, request.instruction,
                    markers=request.scene_context.get("focus_markers"), focus=request.scene_context.get("focus"))
            turn = parse_qwen_turn(value, request.instruction)
            from ..semantics.layout_membership import preserve_ordering
            turn = preserve_ordering(turn, request)
            from ..semantics.attribute_evidence import preserve_edit_colors
            turn, color_evidence = preserve_edit_colors(turn, request)
            if color_evidence:
                self.last_raw_text["task_understanding_color_evidence"] = json.dumps(color_evidence, ensure_ascii=False)
            else:
                self.last_raw_text.pop("task_understanding_color_evidence", None)
            if request.asset_catalog is not None:
                self._validate_live_asset_choices(value, request)
            return turn
        stage_request = self.build_understanding_request(request)
        try:
            return self._call_request(stage_request, parse)
        except QwenProviderError as exc:
            previous = self.last_raw_values.get("task_understanding", {})
            compact = self.understanding_wire_format == "compact_v1"
            operations = previous.get("o" if compact else "operations", []) if isinstance(previous, dict) else []
            from ..contracts.task_intent import TaskType
            issue = getattr(exc.__cause__, "issue", None)
            detail = [str(exc), *[err.get("msg", "") for err in
                       ((issue.details or {}).get("errors", []) if issue else []) if isinstance(err, dict)]]
            measurement_errors = " ".join(detail)
            if request.asset_catalog is not None and any(key in measurement_errors for key in (
                    "placement_offset_evidence_missing", "measurement_binding_mismatch",
                    "measurement_source_mismatch", "measurement_normalization_mismatch", "placement_offset_basis_mismatch")):
                self.last_raw_values["measurement_rejected"] = deepcopy(previous)
                source = json.loads(stage_request.content)
                source.update(previous_output=previous, validation_error=measurement_errors)
                from .understanding_wire import FIELDS
                key = lambda name: FIELDS[name] if compact else name
                offset_path = f"{key('offset')}.{key('measurement')}"
                correction = (
                    "Return the complete corrected response. Bind each explicit length to its clause and operation. "
                    f"Use {key('placement_target')}.{offset_path} for robot placement or "
                    f"{key('placement_goal')}.{offset_path} for an edit. Set the offset's {key('basis')} "
                    "to center_to_center for a distance between centers, edge_to_edge for a gap between edges, "
                    "or reference_boundary for the default distance from the reference boundary."
                )
                return self._call_request(replace(stage_request, prompt=stage_request.prompt+"\n"+correction,
                    content=prompt_payload(source)), parse, retry_index=1, retry_reason="measurement_binding_invalid")
            cooperative = {kind.value for kind in TaskType if kind.dual_recipe}
            if (request.scene_context.get("task_recipes") and exc.code == "semantic_protocol_error"
                    and any(isinstance(op, dict) and op.get("op" if compact else "operation") in cooperative
                            for op in operations)):
                # Preserve the rejected U output for diagnostics. Ask U again
                # with its semantic error; Python must never invent entities.
                self.last_raw_values["cooperative_understanding_rejected"] = previous
                cause = getattr(exc.__cause__, "issue", None)
                reason = cause.details if cause and cause.details else str(exc)
                correction = ("上次协作任务的对象或目标无效。请重新输出完整 JSON。一个完整协作目标"
                              "只对应一项配方。每个对象引用必须在同一回答的实体数组声明。"
                              "“各自放回原位”由控制端绑定，省略具体放回点。")
                content = json.loads(stage_request.content)
                content.update(previous_output=previous, validation_error=str(reason))
                return self._call_request(replace(stage_request, prompt=stage_request.prompt + "\n" + correction,
                                                  content=prompt_payload(content)), parse,
                                          retry_index=1, retry_reason="cooperative_semantic_invalid")
            # A live v3.1 response must explicitly choose an OLS asset for
            # every add/replace operation.  Qwen occasionally emits an
            # otherwise valid edit while omitting that array.  Give it one
            # bounded, schema-identical repair turn; never infer an asset in
            # Python because doing so would make a stale catalog authoritative.
            if request.asset_catalog is None or exc.code != "asset_choice_missing":
                raise
            repair_prompt = stage_request.prompt + (
                "\n\n上一轮输出缺少 asset_choices。请重新输出完整的 task_understanding.v3.1 JSON："
                "scene_edit 中每一个 operation=add 或 operation=replace 都必须有一个"
                "asset_choices 项，entity_id 必须与实体一致，asset_key 必须来自本次 OLS 资产目录。"
                "不要省略其他必填字段，不要解释文字，只返回 JSON。"
            )
            if self.understanding_wire_format == "compact_v1":
                repair_prompt = stage_request.prompt + (
                    "\n上一轮缺少资产选择。只返回同一 u.compact.v1 JSON；"
                    "se.ch 必须为每个 add/replace 实体提供 id 和 ak，ak 必须来自目录。"
                    "保留全部必要操作信息，不输出旧协议字段。"
                )
            return self._call_request(replace(stage_request, prompt=repair_prompt), parse,
                                      retry_index=1, retry_reason="asset_choice_missing")
    @timed("recovery.qwen", component="brain.models")
    def recover_failure(self, request: FailureContextRequest) -> FailureContextDecision:
        """Run the isolated failure-context.v1 round.

        It intentionally has a separate stage and prompt; normal task
        understanding history is never appended to this request and the
        result is still subject to ``RecoveryGuard`` before reattachment.
        """
        from importlib.resources import files
        template = files("robot_agent_brain.models.prompt_templates").joinpath("failure_context_v1.txt")
        prompt = template.read_text(encoding="utf-8")
        content = json.dumps(request.model_dump(mode="json"), ensure_ascii=False, sort_keys=True)
        return self._call("failure_context", prompt, content, failure_context_wire_schema(),
                          FailureContextDecision.model_validate,
                          max_completion_tokens=min(self.planner_max_completion_tokens, 1024),
                          response_format="json_schema" if self.structured_output else "json_object")

    def _understanding_payload(self, request: TaskUnderstandingRequest) -> dict[str, Any]:
        """Serialize the complete first-stage request, not just user text."""
        catalog = request.asset_catalog or self.asset_catalog_snapshot
        value = request.model_dump(mode="json", exclude_none=True, exclude={"asset_catalog"})
        if catalog is not None:
            value["catalog_revision"] = catalog.revision
        return value

    @staticmethod
    def _validate_live_asset_choices(value: dict[str, Any], request: TaskUnderstandingRequest) -> None:
        """Validate model-selected OLS keys against the exact turn snapshot."""
        # A request carrying a catalog is a live v3.1 turn.  Do not silently
        # accept the old v3 envelope here: doing so would bypass asset-choice
        # validation and let the legacy resolver reinterpret names (for
        # example cup -> mug) after Qwen has answered.  Replay/fake callers
        # without a request-scoped catalog remain on the compatibility path.
        if not isinstance(value, dict):
            raise QwenProviderError("task_understanding response must be an object",
                                    code="provider_output_schema_invalid")
        protocol = value.get("protocol_version")
        if protocol != "task_understanding.v3.1":
            # A request carrying a catalog is a live call.  Missing, old, and
            # unknown protocol markers are all rejected before any edit can
            # reach the scene pipeline.  Historical replay callers do not
            # carry a request-scoped catalog and remain on the explicit
            # compatibility path in ``understand_turn``.
            raise QwenProviderError(
                "live task_understanding requires protocol_version=task_understanding.v3.1",
                code="provider_output_schema_invalid")
        if value.get("turn_kind") != "scene_edit" or value.get("status", "accepted") != "accepted":
            return
        payload = value.get("scene_edit")
        if not isinstance(payload, dict):
            return
        choices = payload.get("asset_choices") or []
        if not isinstance(choices, list):
            raise QwenProviderError("scene_edit.asset_choices must be an array", code="provider_output_schema_invalid")
        by_entity = {}
        entities = {
            item.get("entity_id"): item for item in (payload.get("entities") or [])
            if isinstance(item, dict) and isinstance(item.get("entity_id"), str)
        }
        for index, item in enumerate(choices):
            if not isinstance(item, dict) or not isinstance(item.get("entity_id"), str) or not isinstance(item.get("asset_key"), str):
                raise QwenProviderError(f"scene_edit.asset_choices[{index}] is invalid", code="provider_output_schema_invalid")
            entity_id, key = item["entity_id"], item["asset_key"]
            if entity_id in by_entity:
                raise QwenProviderError(f"duplicate asset choice: {entity_id}", code="provider_output_schema_invalid")
            catalog_item = request.asset_catalog.model_by_key(key)
            if catalog_item is None:
                raise QwenProviderError(f"asset_key_not_in_catalog:{key}", code="asset_catalog_key_invalid")
            if not catalog_item.selectable_for_add:
                raise QwenProviderError(f"asset_not_selectable_for_scene_edit:{key}", code="asset_catalog_key_invalid")
            entity = entities.get(entity_id)
            if entity is None:
                raise QwenProviderError(f"asset_choice_unknown_entity:{entity_id}", code="provider_output_schema_invalid")
            semantic_name = entity.get("semantic_name")
            entity_tags = entity.get("tags") or []
            if isinstance(semantic_name, str) and semantic_name.strip():
                # Legacy path: semantic_name must match catalog name
                if semantic_name.casefold() != catalog_item.name.casefold():
                    raise QwenProviderError(
                        f"asset_choice_name_mismatch:{entity_id}:{semantic_name}!={catalog_item.name}",
                        code="asset_catalog_key_invalid")
            elif entity_tags:
                # Tag-based path: verify at least one tag overlaps with catalog item tags
                catalog_tags = {t.strip().casefold() for t in catalog_item.tags}
                entity_tag_set = {t.strip().casefold() for t in entity_tags}
                if not catalog_tags & entity_tag_set:
                    raise QwenProviderError(
                        f"asset_choice_tag_mismatch:{entity_id}:tags={entity_tags}!={catalog_item.tags}",
                        code="asset_catalog_key_invalid")
            by_entity[entity_id] = key
        required = []
        for op in payload.get("operations") or []:
            if not isinstance(op, dict):
                continue
            if op.get("operation") == "add":
                required.append(op.get("target"))
            elif op.get("operation") == "replace":
                required.append(op.get("replacement_entity"))
        missing = [item for item in required if item and item not in by_entity]
        if missing:
            raise QwenProviderError("missing asset choice for: " + ",".join(missing), code="asset_choice_missing")
        allowed = {item for item in required if item}
        extra = sorted(set(by_entity) - allowed)
        if extra:
            raise QwenProviderError("asset choice has no add/replace operation: " + ",".join(extra),
                                    code="provider_output_schema_invalid")

    @timed("qwen.task_decomposition", component="brain.models")
    def decompose(self, request):
        """Collect a source-verified complete plan before returning any steps."""
        from .prompts import TASK_DECOMPOSITION_PROMPT
        from ..contracts.decomposition import TaskDecomposition
        from .task_decomposition import (DecompositionClarification, parse_decomposition,
                                         source_complete, source_spans, task_decomposition_wire_schema)

        text = request.instruction
        accepted, confirmed = [], []
        cursor, limit, repair = 0, None, None
        budget = self.planner_max_completion_tokens
        self.last_decomposition_pages = []
        while True:
            page = request.model_dump(mode="json", exclude_none=True)
            if cursor or limit:
                page.update(confirmed_steps=confirmed, covered_to=cursor, remaining=text[cursor:],
                            page_limit=limit)
            if repair:
                page["correction"] = repair
            def parse(value):
                if isinstance(value, dict) and set(value) == {"question"}:
                    question = value["question"]
                    if isinstance(question, str) and question.strip():
                        return question.strip(), []
                    raise ValueError("decomposition_question_empty")
                plan = parse_decomposition(value)
                if limit and len(plan.steps) > limit:
                    raise ValueError("decomposition_page_limit_exceeded")
                from .task_decomposition import nominal_fragment
                spans = source_spans(text, plan.steps, cursor)
                if any(nominal_fragment(step.instruction, self.asset_catalog_snapshot)
                       for i, step in enumerate(plan.steps) if i or cursor):
                    raise ValueError("coordinated noun has no action: keep it with its governing verb in one original clause")
                return plan, spans

            attempt = {"covered_from": cursor, "page_limit": limit}
            self.last_decomposition_pages.append(attempt)
            try:
                plan, spans = self._call("task_decomposition", TASK_DECOMPOSITION_PROMPT,
                    prompt_payload(page), task_decomposition_wire_schema(limit), parse,
                    max_completion_tokens=budget, retry_index=int(repair is not None),
                    retry_reason=repair)
            except QwenProviderError as exc:
                cause = exc.__cause__
                if "model_output_truncated" in str(exc) and limit != 1:
                    limit = max(1, limit // 2 if limit else budget // 90)
                    repair = "输出被截断。只返回本页允许数量以内的完整步骤，从 remaining 起点开始。"
                    continue
                if repair is None and (isinstance(cause, ValueError) or exc.code == "model_output_not_json"):
                    repair = str(exc)
                    continue
                if "model_output_truncated" in str(exc):
                    code = "decomposition_output_truncated"
                elif isinstance(cause, ValueError):
                    code = "decomposition_source_or_schema_invalid"
                else:
                    code = exc.code
                raise QwenProviderError(f"{code}: {exc}", code=code) from exc
            finally:
                attempt.update(call=dict(self.calls[-1]) if self.calls else {},
                               response=self.last_raw_text.get("task_decomposition"))
            if isinstance(plan, str):
                # An isolated anaphoric clause can go through normal semantic
                # grounding. U still clarifies if the actual binding is ambiguous.
                if (not cursor and request.scene_context.get("reference_context")
                        and not re.search(r"[,，;；。](?=.)|然后|并(?:把|将|且)|再把|接着|随后|同时|(?:却|但|且)(?:要|必须)|\b(?:then|but|and)\b", text.strip(), re.I)):
                    return None
                raise DecompositionClarification(plan)
            for step, (start, end) in zip(plan.steps, spans):
                accepted.append(step)
                confirmed.append({"step": len(accepted), "start": start, "end": end,
                                  **step.model_dump(mode="json")})
            cursor = spans[-1][1]
            attempt.update(covered_to=cursor, steps=confirmed[-len(spans):])
            if source_complete(text, cursor):
                return TaskDecomposition(steps=accepted)
            repair = None

    def plan(self, request: SkillPlanningRequest) -> SkillPlanLLMOutput:
        content = {**request.context.model_dump(mode="json", exclude_none=True), "skills": request.skill_catalog}
        budget = min(self.planner_max_completion_tokens, 384 + 128 * max(len(request.context.operations), 1))
        try:
            return self._call("skill_planning", SKILL_PLANNING_PROMPT, prompt_payload(content),
                              SkillPlanLLMOutput.model_json_schema(), SkillPlanLLMOutput.model_validate,
                              max_completion_tokens=budget)
        except QwenProviderError as exc:
            # Qwen/llama-server may finish a valid structured plan exactly at the small
            # operation-derived budget (512 for one pick-and-place).  A bounded retry prevents
            # an otherwise valid task from becoming a provider failure while preserving strict
            # JSON/schema validation and the original failed call in diagnostics.
            if "model_output_truncated" not in str(exc) or budget >= self.planner_max_completion_tokens:
                raise
            retry_budget = min(self.planner_max_completion_tokens, max(budget * 2, 1024))
            return self._call("skill_planning", SKILL_PLANNING_PROMPT, prompt_payload(content),
                              SkillPlanLLMOutput.model_json_schema(), SkillPlanLLMOutput.model_validate,
                              max_completion_tokens=retry_budget)

    @timed("qwen.skill_planning", component="brain.models")
    def plan_atomic(self, context, validate=None):
        """Ask for the control atomic-skill command list.

        The control specification is prose, so this round sends no server-side
        grammar.  ``validate`` is the Python-side guard that replaces it; a
        violation costs exactly one repair turn that quotes the violation back,
        because silently completing an illegal graph would make the control
        specification a suggestion.
        """
        from ..contracts.commands_atomic import AtomicCommandDraft

        def parse(value):
            draft = AtomicCommandDraft.model_validate(value)
            if validate is not None:
                validate(draft)
            return draft

        stage_request = self.build_atomic_planning_request(context)
        prompt, tokens = stage_request.prompt, stage_request.max_completion_tokens
        retry_reason = None
        for attempt in range(2):
            try:
                return self._call_request(
                    replace(stage_request, prompt=prompt, max_completion_tokens=tokens),
                    parse,
                    retry_index=attempt, retry_reason=retry_reason,
                )
            except QwenProviderError as exc:
                truncated = "model_output_truncated" in str(exc)
                retry_reason = "model_output_truncated" if truncated else exc.code
                if attempt or not (truncated or exc.code in ATOMIC_OUTPUT_CODES
                                   or exc.code.startswith("atomic_plan_")):
                    raise
                if truncated:
                    retry = min(self.planner_max_completion_tokens, max(tokens * 2, 1024))
                    if retry <= tokens:
                        raise
                    tokens = retry
                else:
                    prompt = stage_request.prompt + (
                        "\n\n上一轮输出不被接受：" + str(exc) +
                        "\n请严格按规范重新输出一份完整文档，只返回 {\"commands\":[...]} JSON，"
                        "不要解释文字：命令必须来自 approach/pick/lift_up/retreat/move_to/put/pull/push，"
                        "参数只用规范表格里列出的名字，target 只用给定场景 ID 或 home/end_effector"
                        "（lift_up/pull/push 不写 target），put 的 relation 只在任务要求侧向落点时写，"
                        "不要写 distance_m（由 Brain 回填），"
                        "pick 与 put 前后必须分别是同一 target 的 approach 与 retreat。")

    def plan_layout(self, request):
        from .layout_planning import LayoutPlanningRequest, LayoutPatternDraft
        from .prompts import LAYOUT_PLANNING_PROMPT
        request = LayoutPlanningRequest.model_validate(request)
        return self._call("layout_planning", LAYOUT_PLANNING_PROMPT,
                          prompt_payload(request.model_dump(mode="json")),
                          LayoutPatternDraft.model_json_schema(), LayoutPatternDraft.model_validate,
                          max_completion_tokens=self.planner_max_completion_tokens)

    def plan_layout_centers(self, request):
        from .layout_planning import LayoutCenterDraft
        from .prompts import LAYOUT_CENTERS_PROMPT
        schema = LayoutCenterDraft.model_json_schema()
        schema["required"] = ["composition", "centers"]
        # Homogeneous arrays avoid tuple/prefixItems grammar backend differences.
        schema["properties"]["centers"] = {
            "type": "array", "minItems": request.requested_count, "maxItems": request.requested_count,
            "items": {"type": "array", "minItems": 2, "maxItems": 2,
                      "items": {"type": "number", "minimum": 0, "maximum": 1}}}
        if request.correction and (available := request.correction.get("available_centers")):
            # Enumerate coordinate pairs, never an ordered shape. Each slot
            # remains a separate model choice and is subsequently validated.
            schema["properties"]["centers"]["items"] = {"enum": available}
        payload = request.model_dump(mode="json", exclude_none=True)
        self.last_raw_values.pop("layout_planning", None)
        self.last_raw_text.pop("layout_planning", None)
        try:
            return self._call("layout_planning", LAYOUT_CENTERS_PROMPT, prompt_payload(payload),
                              schema, LayoutCenterDraft.model_validate,
                              max_completion_tokens=self.planner_max_completion_tokens)
        finally:
            self.last_raw_values.setdefault("layout_center_attempts", []).append(
                {"input": payload, "output": self.last_raw_values.get("layout_planning")})
            self.last_raw_text["layout_center_attempts"] = json.dumps(
                self.last_raw_values["layout_center_attempts"], ensure_ascii=False)

    def assign_arms(self, request):
        from .arm_assignment import ArmAssignmentRequest
        from ..planning.arm_assignment import ArmAssignmentOutput, validate_assignment_output
        from .prompts import ARM_ASSIGNMENT_PROMPT
        request = ArmAssignmentRequest.model_validate(request)
        distances = request.pour_image_distances()
        content = [{"type": "text", "text": prompt_payload({**request.model_dump(mode="json"),
            **({"pour_role_comparison": distances} if distances else {}),
            "image_evidence": request.frame.model_dump(mode="json", exclude={"rgb", "depth", "segmentation"})})},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," +
                base64.b64encode(request.frame.rgb).decode("ascii")}}]
        def parse(value):
            output = ArmAssignmentOutput.model_validate(value)
            if output.status == "assigned":
                validate_assignment_output(output, operation_ids=[op.operation_id for op in request.operations],
                    locked_arms={op.operation_id: op.locked_arm for op in request.operations if op.locked_arm},
                    both_required=request.both_required,
                    ordered_operations=[op.operation_id for op in request.operations])
            return output
        return self._call("arm_assignment", ARM_ASSIGNMENT_PROMPT, content,
                          ArmAssignmentOutput.model_json_schema(), parse,
                          max_completion_tokens=self.planner_max_completion_tokens)

    def select_dual_recipes(self, *, instruction, operation, bindings, primary_arm, eligible_recipes):
        from ..planning.cooperative_tasks import RecipeSelection
        prompt = ("根据已绑定的用户目标和能力选择可用任务配方，保持目标完整与先后关系。"
                  "只返回 recipes 名称序列。配方的展开、分臂依赖和现场可达性由程序处理。")
        payload = {"instruction": instruction, "operation": operation.model_dump(mode="json", exclude_none=True),
                   "bindings": bindings, "primary_arm": primary_arm, "eligible_recipes": eligible_recipes}
        schema = RecipeSelection.model_json_schema()
        schema["properties"]["recipes"]["items"]["enum"] = eligible_recipes
        return self._call("dual_operation_planning", prompt, prompt_payload(payload), schema,
                          RecipeSelection.model_validate, max_completion_tokens=128)

    def plan_dual_operations(self, request):
        from .dual_operation_planning import DualOperationPlanningRequest
        from ..contracts.dual_skill_draft import DualSkillDraft
        from .prompts import ATOMIC_MULTI_ARM_RULES_PROMPT
        request = DualOperationPlanningRequest.model_validate(request)
        def parse(value):
            draft = DualSkillDraft.model_validate(value)
            draft.steps_for(operation.operation_id for operation in request.operations)
            return draft
        return self._call("dual_operation_planning", self.dual_atomic_skill_prompt,
                          prompt_payload(request.model_dump(mode="json")),
                          DualSkillDraft.model_json_schema(), parse,
                          max_completion_tokens=self.planner_max_completion_tokens)

    def plan_dual(self, request):
        raise ValueError("unsupported_protocol_version: staged_dual_v3_retired")

    def detect(self, frame: CameraFrame, entities: list[VisionEntity]) -> VisionGroundingOutput:
        return self._call_request(
            self.build_vision_request(frame, entities),
            VisionGroundingOutput.model_validate,
        )


def _repair_drawer_push_synonym(value: dict[str, Any], instruction: str) -> dict[str, Any]:
    """Normalize unambiguous Chinese drawer-closing wording.

    Qwen occasionally treats ``推回/推入抽屉`` as an underspecified scene
    question even though the control contract addresses the single drawer
    scene object and chooses its internal layer. This narrow repair is only
    for an explicit drawer push-back phrase; it never invents a handle, layer,
    pose, or asset and therefore remains fail-closed for other objects.
    """
    if not isinstance(value, dict) or value.get("status") != "clarification_required":
        return value
    text = str(instruction or "").strip().casefold()
    drawer_terms = ("抽屉", "抽屜", "drawer")
    push_back_terms = ("推回", "推入", "推回去", "推上", "关上", "關上", "push back", "push in")
    if not any(term in text for term in drawer_terms) or not any(term in text for term in push_back_terms):
        return value
    repaired = dict(value)
    repaired.update({
        "status": "accepted",
        "turn_kind": "robot_task",
        "clarification_question": None,
        "scene_edit": None,
        "scene_query": None,
        "session_control": None,
        "robot_setup_request": None,
        "robot_asset_switch": None,
        "robot_asset": None,
        "gripper_asset": None,
        "camera_asset": None,
        "profile_id": None,
        "entities": [{"entity_id": "drawer", "semantic_name": "drawer",
                      "category": "furniture", "tags": ["抽屉"]}],
        "operations": [{"operation": "close", "target": "drawer"}],
        "relations": [],
    })
    return repaired


def _task_intent_from_v3(value: dict[str, Any], instruction: str) -> TaskIntent:
    """Convert the canonical route-aware response for legacy callers."""
    turn = parse_qwen_turn(value, instruction)
    if turn.task_intent is None:
        raise ValueError("task_semantic_invalid: task understanding did not return robot_task")
    return turn.task_intent


def _repair_explicit_replace(value: dict[str, Any], instruction: str) -> dict[str, Any]:
    """Fill a narrowly recoverable replace role omitted by Qwen.

    The user phrase is authoritative here: ``替换成/替换为/换成 X`` names the
    replacement explicitly.  This is performed only at the live Qwen adapter
    boundary; direct/replay ``parse_qwen_turn`` remains strict and reports a
    missing ``replacement_entity``.  We never invent a model from an implicit
    ``replace`` operation or overwrite a non-empty model value.
    """
    if not isinstance(value, dict) or value.get("status", "accepted") != "accepted":
        return value
    if value.get("turn_kind") != "scene_edit" or not isinstance(value.get("scene_edit"), dict):
        return value
    scene_edit = value["scene_edit"]
    operations = scene_edit.get("operations")
    if not isinstance(operations, list):
        return value
    replace_ops = [item for item in operations
                   if isinstance(item, dict) and item.get("operation") == "replace"]
    # Do not broadcast one phrase to multiple replacement operations.  A
    # multi-object instruction may name different replacements, and guessing
    # that they all use the same target would turn a recoverable schema error
    # into a wrong scene edit.  Such payloads remain strict failures until the
    # model emits each replacement role explicitly.
    if len(replace_ops) != 1 or any(item.get("replacement_entity") for item in replace_ops):
        return value
    match = re.search(r"(?:替换成|替换为|换成|更换为|replace(?:d)?\s+(?:with|by))\s*([\w一-龥 -]+)", instruction, re.IGNORECASE)
    if not match:
        match = re.search(r"用\s*([\w一-龥]+)\s*替换", instruction)
    if not match:
        return value
    raw_name = match.group(1).strip(" ，,。.!！?？\t\n")
    raw_name = re.sub(r"^(一个|两个|三个|几个|这个|那个)\s*", "", raw_name)
    if not raw_name:
        return value
    # Legacy replay compatibility only: without a live catalog, retain the
    # small historical vocabulary used by recorded fixtures.  Live turns never
    # enter this adapter path; their exact asset_key must come from OLS.
    semantic_name = {
        "苹果": "apple", "香蕉": "banana", "篮子": "basket", "托盘": "tray",
        "apple": "apple", "banana": "banana", "basket": "basket", "tray": "tray",
    }.get(raw_name.casefold(), raw_name)
    entities = list(scene_edit.get("entities") or [])
    replacement_id = None
    for entity in entities:
        if isinstance(entity, dict) and (entity.get("entity_id") == semantic_name or
                                         str(entity.get("semantic_name", "")).casefold() == raw_name.casefold()):
            replacement_id = entity.get("entity_id")
            break
    if replacement_id is None:
        replacement_id = semantic_name.replace(" ", "_")
        category = "fruit" if semantic_name in {"apple", "banana"} else (
            "container" if semantic_name in {"basket", "tray"} else "object")
        entities.append({"entity_id": replacement_id, "semantic_name": semantic_name,
                         "category": category, "count": 1, "quantity_mode": "single"})
    scene_edit = {**scene_edit, "entities": entities,
                  "operations": [({**item, "replacement_entity": replacement_id}
                                   if isinstance(item, dict) and item.get("operation") == "replace" and not item.get("replacement_entity")
                                   else item) for item in operations]}
    return {**value, "scene_edit": scene_edit}


def _repair_live_replace_entity(value: dict[str, Any], instruction: str, catalog=None) -> dict[str, Any]:
    """Fill a missing ``replacement_entity`` for live turns when the entity already exists.

    Live turns must not invent new entities, but Qwen occasionally omits the
    ``replacement_entity`` field even when the replacement entity is already
    declared in ``scene_edit.entities``. This narrow repair only fills in the
    field by matching the instruction's replacement name to an existing entity.
    """
    if not isinstance(value, dict) or value.get("status", "accepted") != "accepted":
        return value
    if value.get("turn_kind") != "scene_edit" or not isinstance(value.get("scene_edit"), dict):
        return value
    scene_edit = value["scene_edit"]
    operations = scene_edit.get("operations")
    if not isinstance(operations, list):
        return value
    replace_ops = [item for item in operations
                   if isinstance(item, dict) and item.get("operation") == "replace"]
    if len(replace_ops) != 1 or any(item.get("replacement_entity") for item in replace_ops):
        return value
    entities = list(scene_edit.get("entities") or [])
    if not entities:
        return value
    match = re.search(r"(?:替换成|替换为|换成|更换为|replace(?:d)?\s+(?:with|by))\s*([\w一-龥 -]+)", instruction, re.IGNORECASE)
    if not match:
        match = re.search(r"用\s*([\w一-龥]+)\s*替换", instruction)
    if not match:
        return value
    raw_name = match.group(1).strip(" ，,。.!！?？\t\n")
    raw_name = re.sub(r"^(一个|两个|三个|几个|这个|那个)\s*", "", raw_name)
    if not raw_name:
        return value
    catalog_matches = _catalog_match(raw_name, catalog) if catalog is not None else []
    if len(catalog_matches) > 1:
        return value
    semantic_name = catalog_matches[0].name if catalog_matches else {
        "苹果": "apple", "香蕉": "banana", "篮子": "basket", "托盘": "tray",
        "棒球": "baseball", "钢笔": "pen", "马克笔": "marker", "马克杯": "mug", "杯子": "mug",
        "魔方": "rubiks_cube", "rubiks cube": "rubiks_cube",
    }.get(raw_name.casefold(), raw_name)
    for entity in entities:
        if isinstance(entity, dict):
            entity_id = entity.get("entity_id", "")
            entity_semantic = str(entity.get("semantic_name", "")).casefold()
            if (entity_id == semantic_name or entity_id == raw_name or
                entity_semantic == semantic_name.casefold() or entity_semantic == raw_name.casefold()):
                replacement_id = entity.get("entity_id")
                choices = list(scene_edit.get("asset_choices") or [])
                if catalog_matches:
                    existing = {choice.get("entity_id") for choice in choices if isinstance(choice, dict)}
                    if replacement_id not in existing:
                        choices.append({"entity_id": replacement_id,
                                        "asset_key": catalog_matches[0].asset_key})
                required_entities = {
                    item.get("target") for item in operations
                    if isinstance(item, dict) and item.get("operation") == "add"
                } | {
                    item.get("replacement_entity") or replacement_id for item in operations
                    if isinstance(item, dict) and item.get("operation") == "replace"
                }
                choices = [choice for choice in choices if isinstance(choice, dict)
                           and choice.get("entity_id") in required_entities]
                scene_edit = {**scene_edit, "asset_choices": choices,
                              "operations": [({**item, "replacement_entity": replacement_id}
                                               if isinstance(item, dict) and item.get("operation") == "replace" and not item.get("replacement_entity")
                                               else item) for item in operations]}
                return {**value, "scene_edit": scene_edit}
    return value


def _repair_explicit_selector_clarification(value: dict[str, Any], instruction: str) -> dict[str, Any]:
    """Recover one explicit selector edit that Qwen incorrectly clarifies.

    This is intentionally narrower than a general semantic parser.  When the
    user names the subject, reference, extremum and a concrete colour in the
    same sentence, there is enough evidence to build the v3 scene-edit wire
    payload without asking the model to invent a scene object or a position.
    Other clarification responses remain untouched.
    """
    if not isinstance(value, dict) or value.get("status") != "clarification_required":
        return value
    text = instruction.strip()
    match = re.search(
        r"(?:离|距|距离)\s*([\w一-龥]+)\s*(最近|最远)\s*的\s*([\w一-龥]+)\s*"
        r"(?:改成|改为|变成)\s*([#\w一-龥-]+)", text,
    )
    if not match:
        return value
    reference_raw, relation_raw, subject_raw, color_raw = (part.strip() for part in match.groups())
    colors = {
        "蓝": "blue", "蓝色": "blue", "红": "red", "红色": "red",
        "绿": "green", "绿色": "green", "黄": "yellow", "黄色": "yellow",
        "白": "white", "白色": "white", "黑": "black", "黑色": "black",
    }
    legacy_aliases = {"苹果": "apple", "香蕉": "banana", "篮子": "basket", "托盘": "tray",
                      "apple": "apple", "banana": "banana", "basket": "basket", "tray": "tray"}
    reference = legacy_aliases.get(reference_raw.casefold(), reference_raw)
    subject = legacy_aliases.get(subject_raw.casefold(), subject_raw)
    color = colors.get(color_raw.casefold(), color_raw)
    if reference is None or subject is None or not color:
        return value
    entities = [
        {"entity_id": subject, "semantic_name": subject, "category": "fruit" if subject in {"apple", "banana"} else "object"},
        {"entity_id": reference, "semantic_name": reference, "category": "container" if reference in {"basket", "tray"} else "object"},
    ]
    scene_edit = {
        "scene_basis": "current",
        "entities": entities,
        "relations": [{"scope": "selection", "subject": subject,
                       "relation": "nearest" if relation_raw == "最近" else "farthest",
                       "reference": reference}],
        "operations": [{"operation": "update_properties", "target": subject,
                        "properties": {"color": color}}],
    }
    return {
        "protocol_version": "task_understanding.v3", "status": "accepted",
        "turn_kind": "scene_edit", "scene_edit": scene_edit,
        "scene_query": None, "session_control": None,
        "robot_setup_request": None, "entities": [], "operations": [], "relations": [],
    }


def _extract_json(content: str) -> dict[str, Any]:
    text = content.strip()
    if text.startswith("```"):
        if not text.endswith("```"):
            raise QwenProviderError("unterminated JSON fence", code="model_output_not_json")
        text = text[3:].strip()
        if text.startswith("json"):
            text = text[4:].lstrip()
        text = text[:-3].rstrip()
    decoder = json.JSONDecoder()
    try:
        value, end = decoder.raw_decode(text)
    except json.JSONDecodeError as exc:
        raise QwenProviderError(f"model output is not JSON: {exc.msg}", code="model_output_not_json") from exc
    if not isinstance(value, dict) or text[end:].strip():
        raise QwenProviderError("model output must be exactly one JSON object", code="model_output_not_json")
    return value
