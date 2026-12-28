"""Request-local argument projection for the V4.10 isolated sim_truth harness.

References describe the result a step can read, never an additional write.
The model chooses semantic roles once. The manifest, U and binder still validate
authority, current incarnation, selector compatibility and command cardinality.
"""
from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from dataclasses import replace
from unittest.mock import patch

import policy48
from evidence48 import ACTIVE
from geometry_r3 import CURRENT
from receipts49 import receipt
from roles_r3 import PREDICATES, SIDE
from robot_agent_brain.context_v3.manifest import entry
from robot_agent_brain.context_v3.manifest.membership import subset
from robot_agent_brain.context_v3.projection import _encoded, resolve

_COMPACT = policy48.compact_roles
_BUILD = entry.build


def latest_roles(view):
    """Recent turns are oldest first; a stale result cannot be a new role."""
    memory = view.memory
    turns = memory.get("recent", ())
    if (not turns or turns[-1].get("turns_ago") != 1 or view.candidates
            or view.state.blocked or view.state.unresolved):
        return {}
    memory["recent"] = [turns[-1]]
    return _COMPACT(replace(view, memory_json=_encoded(memory)))


def expand_created(view, session, lab):
    """Split a mixed receipt by unique kind only, never by ID order or recency."""
    if (view.fresh or view.pending or view.blocked or view.state.blocked
            or view.state.unresolved or view.candidates or view.owner != lab.sid):
        return view
    memory = view.memory
    recent = memory.get("recent", ())
    alias = memory.get("last_created_set")
    ptr = view.pointers.get(alias)
    if (not ptr or ptr.hand or len(set(ptr.kinds)) < 2
            or len(ptr.ids) != len(ptr.kinds) or len(set(ptr.ids)) != len(ptr.ids)
            or not recent or recent[-1].get("turns_ago") != 1
            or recent[-1].get("outcome") != "scene_updated"):
        return view
    event = receipt(lab)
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
            handle = f"r{len(pointers)+1}"
            if handle in pointers:
                return view
            pointers[handle] = single
            memory["references"][handle] = dict(
                count=1, scope="one", members={kind: 1}, last_mentioned_turns_ago=1,
            )
        members[kind] = handle
    if not members:
        return view
    memory["created_members"] = dict(group=alias, unique_by_kind=members)
    return replace(view, pointers=pointers, memory_json=_encoded(memory))


def build(session, *args, **kwargs):
    view = _BUILD(session, *args, **kwargs)
    ctx = ACTIVE.get()
    if not ctx or not ctx.enabled or session is not ctx.session:
        return view
    return expand_created(view, session, ctx.hook.lab)


_ENDPOINTS = """
refs 的键一律按使用结果的新动作填写。搬运中 source 指被移动物，destination 指放到其内、其上或相对其放置的物体。不要用 target 表示接收物。仅动作主体需要回指时，不给本句已明确的其他对象填引用。同一步两个不同角色不能填同一个引用。
"""
_MIXED = """
created_members.group 表示一整组，unique_by_kind 提供其中可单独引用的成员。若新动作分别使用这些成员，选 follow_up，按各自角色分别填写对应成员的引用。仅需要整个集合时才引用 group。独立描述其他物体时不要继承。
"""
_FOCUS = """
若本句在指示对象的相对位置另加新物体，指示对象是 reference，尚未创建的新物体不能引用历史。无另外限定的近指默认指向刚刚新增的实例，使用 follow_up 并填 refs.reference。即使新旧实例同类，仍要保留参照身份、方位和全部附加条件。明确独立的新增不借用旧引用。
"""
_PROPOSED = """
待执行计划中的集合可作为本轮动作的整体操作对象。若只沿用一组对象分配到不同位置，用 follow_up 并且只引用一次 source，在 instruction 按原顺序补齐各成员和各自位置。不要把集合再用作落点。未执行计划不能当作已持物，只有明确追加才保留旧步骤。
"""
_LOCAL = """
同句内先创建对象再用它作为落点时，后一步 refs.destination 引用前一步 nK.created_set。若新建的是被搬运对象则用 refs.source。前后步骤仅出现同名词不自动建立依赖。
"""


def enrich(contract, view, scope, catalog=None):
    prompt, payload, schema = contract(view, scope, catalog)
    ctx = ACTIVE.get()
    if not ctx or not ctx.enabled or view.blocked or view.state.blocked:
        return prompt, payload, schema
    memory = payload.get("memory", {})
    role_map = payload.get("available_roles", {})
    if memory.get("created_members"):
        prompt += _ENDPOINTS + _MIXED
    elif role_map and "result_roles" not in payload:
        # Only scope the hint; existing span evidence never grants an action.
        ledger = CURRENT.get()
        if (ledger and ledger.source == view.current and SIDE.search(ledger.gaps)
                and PREDICATES["add"].search(ledger.gaps)):
            prompt += _FOCUS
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


@contextmanager
def activate():
    """Install after policy49.activate(), within a single-threaded lab only."""
    from functools import partial
    with (
        patch.object(entry, "build", build),
        patch.object(policy48, "compact_roles", latest_roles),
        patch.object(policy48, "contract", partial(enrich, policy48.contract)),
    ):
        yield
