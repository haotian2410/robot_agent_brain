from __future__ import annotations

from collections import Counter
from dataclasses import replace

from robot_agent_brain.context_v3.manifest.membership import subset
from robot_agent_brain.context_v3.projection import _encoded, resolve
from robot_agent_brain.models.fusion_roles import may_change_members
from robot_agent_brain.models.request_schema import EXCLUSION_CUE

from .edit_fields import PREDICATES, SIDE
from .evidence import ACTIVE
from .geometry import CURRENT


def latest_roles(view):
    """Recent turns are oldest first; a stale result cannot be a new role."""
    memory = view.memory
    turns = memory.get("recent", ())
    if (
        not turns
        or turns[-1].get("turns_ago") != 1
        or view.candidates
        or view.state.blocked
        or view.state.unresolved
    ):
        return {}
    memory["recent"] = [turns[-1]]
    from .revision import compact_roles

    return compact_roles(replace(view, memory_json=_encoded(memory)))


def expand_created(view, session, frame):
    """Split a mixed receipt by unique kind only, never by ID order or recency."""
    if (
        view.fresh
        or view.pending
        or view.blocked
        or view.state.blocked
        or view.state.unresolved
        or view.candidates
        or view.owner != frame.owner
    ):
        return view
    memory = view.memory
    recent = memory.get("recent", ())
    alias = memory.get("last_created_set")
    ptr = view.pointers.get(alias)
    if (
        not ptr
        or ptr.hand
        or len(set(ptr.kinds)) < 2
        or len(ptr.ids) != len(ptr.kinds)
        or len(set(ptr.ids)) != len(ptr.ids)
        or not recent
        or recent[-1].get("turns_ago") != 1
        or recent[-1].get("outcome") != "scene_updated"
    ):
        return view
    event = frame.last_edit
    if not event:
        return view
    prior, current = [
        {o["object_id_in_scene"] for o in event[k]["objects"]}
        for k in ("before", "after")
    ]
    if not set(ptr.ids) <= current - prior:
        return view
    resolve(session, view.owner, ptr)
    counts = Counter(ptr.kinds)
    members = {}
    pointers = dict(view.pointers)
    for oid, kind in zip(ptr.ids, ptr.kinds, strict=True):
        if counts[kind] != 1:
            continue
        single = subset(ptr, [oid])
        handle = next((k for k, p in pointers.items() if p == single), None)
        if handle is None:
            handle = f"r{len(pointers) + 1}"
            if handle in pointers:
                return view
            pointers[handle] = single
            memory["references"][handle] = {
                "count": 1,
                "scope": "one",
                "members": {kind: 1},
                "last_mentioned_turns_ago": 1,
            }
        members[kind] = handle
    if not members:
        return view
    memory["created_members"] = {"group": alias, "unique_by_kind": members}
    return replace(view, pointers=pointers, memory_json=_encoded(memory))


_ENDPOINTS = """
refs 的键一律按使用结果的新动作填写。搬运中 source 指被移动物，destination 指放到其内、其上或相对其放置的物体。不要用 target 表示接收物。仅动作主体需要回指时，不给本句已明确的其他对象填引用。同一步两个不同角色不能填同一个引用。
"""
_MIXED = """
created_members.group 表示一整组，unique_by_kind 提供其中可单独引用的成员。若新动作分别使用这些成员，选 follow_up，按各自角色分别填写对应成员的引用。仅需要整个集合时才引用 group。独立描述其他物体时不要继承。
"""
_FOCUS = """
若本句在指示对象的相对位置另加新物体，指示对象是 reference，尚未创建的新物体不能引用历史。无另外限定的近指默认指向{focus}，使用 follow_up 并填 refs.reference。即使新旧实例同类，仍要保留参照身份、方位和全部附加条件。明确独立的新增不借用旧引用。
同一步内同一个历史引用只可用于一个角色。没有集合不填 members，没有排除条件不填 exclude。
"""
_PROPOSED = """
待执行计划中的集合可作为本轮动作的整体操作对象。若只沿用一组对象分配到不同位置，用 follow_up 并且只引用一次 source，在 instruction 按原顺序补齐各成员和各自位置。不要把集合再用作落点。未执行计划不能当作已持物，只有明确追加才保留旧步骤。
"""
_LOCAL = """
同句内先创建对象再用它作为落点时，后一步 refs.destination 引用前一步 nK.created_set。若新建的是被搬运对象则用 refs.source。前后步骤仅出现同名词不自动建立依赖。
"""


def _relative_grants(schema, view):
    """Narrow only n1. A later step can refer to a newly created group.

    Use the same evidence for subtraction as the independent-step protocol.
    Never strip a grant from model output or choose the referent here.
    """
    unavailable = set()
    if not any(len(ptr.ids) > 1 for ptr in view.pointers.values()):
        unavailable.add("members")
    if not (may_change_members(view.current) or EXCLUSION_CUE.search(view.current)):
        unavailable.add("exclude")
    if not unavailable:
        return
    for option in schema["anyOf"]:
        fields = option["properties"]
        if "follow_up" not in fields["intent"]["enum"]:
            continue
        for step in fields["steps"]["items"]["anyOf"]:
            props = step["properties"]
            if props["id"].get("enum") != ["n1"] or "refs" not in props:
                continue
            refs = props["refs"]
            if "anyOf" in refs:  # single historical handle
                refs["anyOf"] = [
                    slot
                    for slot in refs["anyOf"]
                    if unavailable.isdisjoint(slot["properties"])
                ]
            else:
                for key in unavailable:
                    refs["properties"].pop(key, None)


def enrich(contract, view, scope, catalog=None):
    prompt, payload, schema = contract(view, scope, catalog)
    ctx = ACTIVE.get()
    if not ctx or not ctx.enabled or view.blocked or view.state.blocked:
        return prompt, payload, schema
    if ctx.details.get("pending_edit") or ctx.details.get("withdrawable"):
        prompt += """
本轮完整说明新动作、目标和所需参数时选 new_task，引用本轮完整原文，包括替代语气。即使取代唯一未执行的旧请求，也不要用 removed 加新增步骤模拟换任务。仅本轮依赖旧动作或旧条件时才修订或补充。独立命令的名词不需要数量词才能成立，候选的存在性和唯一性由后续现场绑定核对，勿仅因未指定数量而反问。
"""
    memory = payload.get("memory", {})
    role_map = payload.get("available_roles", {})
    previous = memory.get("previous_focus")
    created = memory.get("last_created_set")
    if memory.get("created_members"):
        prompt += _ENDPOINTS + _MIXED
    elif (
        role_map
        or (
            memory.get("goal_state") == "completed"
            and previous in view.pointers
            and (not created or created == previous)
        )
    ) and "result_roles" not in payload:
        # Only scope the hint; existing span evidence never grants an action.
        ledger = CURRENT.get()
        if (
            ledger
            and ledger.source == view.current
            and SIDE.search(ledger.gaps)
            and PREDICATES["add"].search(ledger.gaps)
        ):
            focus = (
                "刚刚新增的实例"
                if role_map or created
                else "上轮已确认的主体 previous_focus"
            )
            prompt += _FOCUS.format(focus=focus)
            _relative_grants(schema, view)
    elif memory.get("goal_state") == "planned_only" and any(
        row.get("scope") == "set" for row in memory.get("references", {}).values()
    ):
        prompt += _ENDPOINTS + _PROPOSED
    elif not view.pending and not view.pointers and (ledger := CURRENT.get()):
        # Re-use the existing mention spans. Repetition offers a role guide,
        # never a decision about whether there are multiple steps.
        names = [m.key for m in ledger.nouns]
        if len(set(names)) < len(names):
            prompt += _ENDPOINTS + _LOCAL
    return prompt, payload, schema
