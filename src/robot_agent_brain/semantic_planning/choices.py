from __future__ import annotations

import json
from dataclasses import replace

from robot_agent_brain.contracts.turn import BrainTurn

from .util import digest
from .words import key, matches, vocabulary

NOTE = (
    "待办中的 catalog_choice 是尚未创建对象的可选款式。若这轮只回答款式，"
    "用 update 保留该 p 项及原位置，edit.target 仅填 name，值照抄用户明确选择的完整名称或 #编号。"
    "款式不同于已有物体的方位筛选。不可把未确定的款式当成已选。未选定、否定或条件不完整时先澄清。"
    "取消用 cancel，完整独立新任务用 new_task。"
)


def attach(row, hook):
    trace = getattr(hook, "trace", {}) or {}
    options = trace.get("unresolved_variants")
    if not options or row["commits"] or row["before"] != row["after"]:
        return
    result = row["result"]
    rev = result.get("metrics", {}).get("context_decomposition", {}).get("revision", {})
    if (
        result.get("outcome") != "clarification_required"
        or (result.get("error") or {}).get("code") != "asset_ambiguous"
        or len(rev.get("order", [])) != 1
        or rev.get("turn") != row["request"]
    ):
        return
    row["catalog_offer"] = {
        "key": rev["order"][0],
        "goal": rev["goal_id"],
        "revision": rev["revision"],
        "catalog": hook.engine.names.revision,
        "scene": digest(row["before"]),
        "variants": options,
        "role": "target",
        "label": trace["slots"]["target"]["name"],
    }


def target_of(canonical):
    if not canonical or canonical.get("turn_kind") != "scene_edit":
        raise ValueError("catalog_proposal_missing")
    turn = BrainTurn.model_validate(canonical)
    edit = turn.scene_edit
    if not edit or len(edit.operations) != 1 or edit.operations[0].operation != "add":
        raise ValueError("catalog_proposal_conflict")
    (target,) = [
        ent for ent in edit.entities if ent.entity_id == edit.operations[0].target
    ]
    if (
        target.count != 1
        or target.all_available
        or target.scene_object_ids
        or target.quantity_mode != "single"
    ):
        raise ValueError("catalog_proposal_scope")
    return turn, target


def menu_for(view, hook):
    if (
        view.fresh
        or view.blocked
        or len(view.pending) != 1
        or view.state.state != "waiting_user"
    ):
        return
    (p,) = view.pending
    if p.route != "scene_edit" or not p.origin or not p.canonical or p.depends_on:
        return
    old = hook.lookup(p.origin.turn) or {}
    offer = old.get("catalog_offer")
    if not offer:
        return
    # Tied to one session, goal revision, physical snapshot and catalog revision.
    if (
        old["session"] != view.owner
        or view.owner != hook.owner
        or old["request"] != p.origin.turn
        or offer["key"] != p.key
        or offer["goal"] != view.state.goal_id
        or offer["revision"] != view.state.revision
        or offer["catalog"] != hook.engine.names.revision
        or offer["scene"] != digest(hook.scene)
    ):
        raise ValueError("context_reference_stale")
    target_of(p.canonical)
    valid = hook.engine.names.options(offer["label"], creating=True)
    allowed = {
        (m.name, m.asset_key, m.metadata_ref)
        for m in valid
        if m.selectable_for_add and m.asset_type == "model"
    }
    if len(allowed) < 2 or allowed != {
        (v["name"], v["asset_key"], v["ref"]) for v in offer["variants"]
    }:
        raise ValueError("context_reference_stale")
    return offer


def labels(variants):
    result = {}
    duplicates = set()
    for v in variants:
        for tag in (v["name"], "#" + v["ref"].rsplit("/", 1)[-1]):
            normalized = key(tag)
            if (
                normalized in result
                and result[normalized]["asset_key"] != v["asset_key"]
            ):
                duplicates.add(normalized)
            result[normalized] = v
    return {k: v for k, v in result.items() if k not in duplicates}


def citations(mapping, quote):
    # A suffix separated by an underscore is still part of an external
    # asset key. Never use it as an independently offered option.
    for token in matches(vocabulary(mapping), quote):
        if token.start > 0 and quote[token.start - 1] in "_-#":
            continue
        if token.end < len(quote) and quote[token.end] in "_-":
            continue
        yield token.key, mapping[key(token.key)]


def select_choice(variants, delta, quote):
    if (
        not isinstance(delta, dict)
        or set(delta) != {"target"}
        or not isinstance(delta["target"], dict)
        or set(delta["target"]) != {"name"}
        or not isinstance(delta["target"]["name"], str)
    ):
        raise ValueError("catalog_choice_missing")
    name = key(delta["target"]["name"])
    mapping = labels(variants)
    if name not in mapping:
        raise ValueError("catalog_selection_not_offered")
    # Avoid accepting just the suffix of a compound name. No synonym or
    # positional guesses. Contradictory literal alternatives require a new answer.
    seen = {entry["asset_key"] for _, entry in citations(mapping, quote)}
    if seen != {mapping[name]["asset_key"]}:
        raise ValueError("catalog_choice_ambiguous")
    return mapping[name]


def exact_label(page, alias, offer):
    """Preserve a literal menu token in the change, before ordinary evidence checks.

    A decoder can return the catalog spelling after the user cited its
    code. Only take an equivalent citation if it already points to that
    very entry. Never infer the new asset from unrelated text.
    """
    if page.intent != "update" or len(page.steps) != 1 or page.removed:
        return page
    (item,) = page.steps
    if (
        item.id != alias
        or set(item.edit) != {"target"}
        or set(item.edit["target"]) != {"name"}
    ):
        return page
    variant = select_choice(offer["variants"], item.edit, item.quote)
    mapping = labels(offer["variants"])
    cited = [
        literal for literal, entry in citations(mapping, item.quote) if entry == variant
    ]
    if len(cited) != 1:
        raise ValueError("catalog_choice_ambiguous")
    return replace(page, steps=(replace(item, edit={"target": {"name": cited[0]}}),))


def materialize(p, selected):
    turn, target = target_of(p.canonical)
    # Keep the add, count, all authorized modifiers and the reference role.
    # Bind solely the unresolved asset. Both references must agree.
    target.semantic_name = selected["name"]
    target.aliases = []
    target.tags = []
    target.category_only = False
    body = turn.model_dump(mode="json")
    body["scene_edit"]["asset_choices"] = [
        {"entity_id": target.entity_id, "asset_key": selected["asset_key"]}
    ]
    checked = BrainTurn.model_validate(body)
    p.origin.changes.pop("target")
    p.unresolved = None
    p.canonical = checked.model_dump(mode="json")
    return checked


def project(view, hook):
    context = hook.choice
    offer = menu_for(view, hook)
    if not offer:
        return view
    hook.trace["pending_catalog_choice"] = offer["key"]
    (alias,) = view.by_alias
    payload = view.memory
    (item,) = payload["pending"]
    usable = labels(offer["variants"])
    item["catalog_choice"] = [
        {
            **({"name": v["name"]} if key(v["name"]) in usable else {}),
            "code": "#" + v["ref"].rsplit("/", 1)[-1],
        }
        for v in offer["variants"]
    ]
    item["select"] = "target"
    fields = item.get("arguments", {}).get("target")
    if isinstance(fields, dict):
        fields["name"] = offer["label"]
    pending = view.by_alias[alias].model_copy(deep=True)
    pending.unresolved = "target"
    changed = replace(
        view,
        memory_json=json.dumps(payload, ensure_ascii=False),
        by_alias={alias: pending},
    )
    context.update(snapshot=changed, offer=offer, alias=alias)
    return changed


def verify_decision(decision, hook):
    context = hook.choice
    if context and decision.intent == "update":
        for item in decision.steps:
            if item.id == context["alias"]:
                if len(decision.steps) != 1 or decision.removed:
                    raise ValueError("catalog_choice_scope")
                context["chosen"] = select_choice(
                    context["offer"]["variants"], item.edit, item.quote
                )


def revise(hook, session, p, state):
    context = hook.choice
    from ..context_v3.manifest.edits import amend_step

    offer = context.get("offer")
    if not offer or p.key != offer["key"]:
        return amend_step(session, p, state)
    selected = context.get("chosen")
    if (
        not selected
        or p.unresolved != "target"
        or selected
        != select_choice(
            offer["variants"], p.origin.changes, context["snapshot"].current
        )
    ):
        raise ValueError("catalog_choice_unverified")
    result = materialize(p, selected)
    hook.trace["catalog_selection"] = selected
    return result


from ..errors import BrainError


def unresolved_variants(hook):
    tr = hook.trace
    slots = tr.get("slots") or {}
    if (
        tr.get("lane") != "full"
        or tr.get("reason") != "no_default_asset"
        or slots.get("operation") != "add"
    ):
        return []
    # Only the fully parsed target role is reused here. Never extract a new
    # mention from another version of the user's text.
    candidates = hook.engine.names.options(slots["target"]["name"], creating=True)
    options = [
        x for x in candidates if x.asset_type == "model" and x.selectable_for_add
    ]
    if len(options) < 2:
        return []
    defaults = hook.engine.binder.editor.default_scene_edit_assets
    selected = [x for x in options if defaults.get(x.name) == x.metadata_ref]
    if len(selected) == 1:
        return []
    return [
        {"name": m.name, "asset_key": m.asset_key, "ref": m.metadata_ref}
        for m in sorted(options, key=lambda x: x.asset_key)
    ]


def require_variant(hook, intent):
    variants = unresolved_variants(hook)
    if variants:
        tr = hook.trace
        tr["unresolved_variants"] = variants
        label = tr["slots"]["target"]["name"]
        # The legacy feedback renderer interprets the first colon as
        # an error-code separator. Keep protocol keys out of its prose.
        options = ", ".join(
            f"{x['name']} (#{x['ref'].rsplit('/', 1)[-1]})" for x in variants
        )
        question = (
            f'Which version of "{label}" should I add? Please choose from {options}.'
            if label.isascii()
            else f"要新增哪一款“{label}”？请从 {options} 中选择。"
        )
        raise BrainError("asset_ambiguous", "scene_edit", question, candidates=variants)
