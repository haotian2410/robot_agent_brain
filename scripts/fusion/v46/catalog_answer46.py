"""A pending add may ask for an OLS variant. Preserve its scope in the V3.1 ledger.

Only applies inside the single-user isolated harness. The existing C+D reader
still owns the meaning of the answer and authorizes a typed update. The lab
can realize only an exact member of the previously shown menu. No new noun
resolution, goal synthesis or permission to execute is granted here.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
import json
from unittest.mock import patch

from robot_agent_brain.context_v3.manifest import entry, reader
from robot_agent_brain.contracts.turn import BrainTurn
from paths46 import read, digest
from slots46 import key, matches, vocabulary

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
    row["catalog_offer"] = dict(
        key=rev["order"][0],
        goal=rev["goal_id"],
        revision=rev["revision"],
        catalog=hook.engine.names.revision,
        scene=digest(row["before"]),
        variants=options,
        role="target",
        label=trace["slots"]["target"]["name"],
    )


def target_of(canonical):
    if not canonical or canonical.get("turn_kind") != "scene_edit":
        raise ValueError("catalog_proposal_missing")
    turn = BrainTurn.model_validate(canonical)
    edit = turn.scene_edit
    if not edit or len(edit.operations) != 1 or edit.operations[0].operation != "add":
        raise ValueError("catalog_proposal_conflict")
    (target,) = [ent for ent in edit.entities if ent.entity_id == edit.operations[0].target]
    if (
        target.count != 1
        or target.all_available
        or target.scene_object_ids
        or target.quantity_mode != "single"
    ):
        raise ValueError("catalog_proposal_scope")
    return turn, target


def menu_for(lab, view, hook):
    if view.fresh or view.blocked or len(view.pending) != 1 or view.state.state != "waiting_user":
        return
    (p,) = view.pending
    if p.route != "scene_edit" or not p.origin or not p.canonical or p.depends_on:
        return
    event = lab.current.parent / "requests" / digest(p.origin.turn) / "receipt.json"
    if not event.exists():
        return
    old = read(event)
    offer = old.get("catalog_offer")
    if not offer:
        return
    # Tied to one session, goal revision, physical snapshot and catalog revision.
    if (
        old["session"] != view.owner
        or view.owner != lab.sid
        or old["request"] != p.origin.turn
        or offer["key"] != p.key
        or offer["goal"] != view.state.goal_id
        or offer["revision"] != view.state.revision
        or offer["catalog"] != hook.engine.names.revision
        or offer["scene"] != digest(lab.world.world())
        or old["published_revision"] != read(lab.current)["revision"]
    ):
        raise ValueError("context_reference_stale")
    target_of(p.canonical)
    valid = hook.engine.names.options(offer["label"], creating=True)
    allowed = {
        (m.name, m.asset_key, m.metadata_ref)
        for m in valid
        if m.selectable_for_add and m.asset_type == "model"
    }
    if len(allowed) < 2 or allowed != {(v["name"], v["asset_key"], v["ref"]) for v in offer["variants"]}:
        raise ValueError("context_reference_stale")
    return offer


def labels(variants):
    result = {}
    duplicates = set()
    for v in variants:
        for tag in (v["name"], "#" + v["ref"].rsplit("/", 1)[-1]):
            normalized = key(tag)
            if normalized in result and result[normalized]["asset_key"] != v["asset_key"]:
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
    if item.id != alias or set(item.edit) != {"target"} or set(item.edit["target"]) != {"name"}:
        return page
    variant = select_choice(offer["variants"], item.edit, item.quote)
    mapping = labels(offer["variants"])
    cited = [literal for literal, entry in citations(mapping, item.quote) if entry == variant]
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
        dict(entity_id=target.entity_id, asset_key=selected["asset_key"])
    ]
    checked = BrainTurn.model_validate(body)
    p.origin.changes.pop("target")
    p.unresolved = None
    p.canonical = checked.model_dump(mode="json")
    return checked


@contextmanager
def catalog_answers(lab, hook):
    build, read_decision, amend, prompt = entry.build, entry.read, entry.amend_step, reader._prompt
    decode = reader.decode
    context = {}

    def projection(*args, **kwargs):
        view = build(*args, **kwargs)
        offer = menu_for(lab, view, hook)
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
            view, memory_json=json.dumps(payload, ensure_ascii=False), by_alias={alias: pending}
        )
        context.update(snapshot=changed, offer=offer, alias=alias)
        return changed

    def instructions(view):
        original = prompt(view)
        return original + "\n" + NOTE if context.get("snapshot") is view else original

    def decode_label(raw, view, **kwargs):
        page = decode(raw, view, **kwargs)
        if context.get("snapshot") is not view:
            return page
        return exact_label(page, context["alias"], context["offer"])

    def decide(provider, view):
        decision = read_decision(provider, view)
        if context.get("snapshot") is view and decision.intent == "update":
            for item in decision.steps:
                if item.id == context["alias"]:
                    if len(decision.steps) != 1 or decision.removed:
                        raise ValueError("catalog_choice_scope")
                    context["chosen"] = select_choice(context["offer"]["variants"], item.edit, item.quote)
        return decision

    def revise(session, p, state, *, base=None):
        offer = context.get("offer")
        if not offer or p.key != offer["key"]:
            return amend(session, p, state, base=base)
        selected = context.get("chosen")
        if (
            not selected
            or base is not None
            or p.unresolved != "target"
            or selected != select_choice(offer["variants"], p.origin.changes, context["snapshot"].current)
        ):
            raise ValueError("catalog_choice_unverified")
        result = materialize(p, selected)
        hook.trace["catalog_selection"] = selected
        return result

    with (
        patch.object(entry, "build", projection),
        patch.object(reader, "_prompt", instructions),
        patch.object(reader, "decode", decode_label),
        patch.object(entry, "read", decide),
        patch.object(entry, "amend_step", revise),
    ):
        yield
