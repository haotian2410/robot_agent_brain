"""Short-lived semantic projection of one immutable, session-owned checkpoint."""

from __future__ import annotations

import json
from dataclasses import dataclass, replace

from ..contracts import Pending, Pointer
from ..projection import (
    _blocked,
    _encoded,
    _summary,
    hand_state,
    present,
    resolve,
    snapshot_stamp,
)
from .state import ManifestState, identity, read_ledger


@dataclass(frozen=True)
class View:
    current: str
    owner: str
    turn: str
    stamp: str
    memory_json: str
    state: ManifestState
    by_alias: dict[str, Pending]
    pointers: dict[str, Pointer]
    expired: dict[str, Pointer]
    candidates: frozenset[str]
    fresh: bool = False
    blocked: str | None = None
    # Private literal evidence, never serialized into C+D or a U request.
    # Evidence for checking a group revision or a fully inherited pair.
    member_terms: tuple[tuple[str, tuple[str, ...]], ...] = ()
    # A one-turn capability, never a persisted permission to execute.
    confirmable: str | None = None
    # Prior operand vocabulary is separate from current-utterance evidence.
    # Never use it to license a new name or a member withdrawal.
    prior_terms: tuple[tuple[str, tuple[str, ...]], ...] = ()
    # Vocabulary in the user's own utterance, never a grant to reuse a prior ID.
    current_terms: tuple[tuple[str, tuple[str, ...]], ...] = ()

    @property
    def memory(self):
        return json.loads(self.memory_json)

    @property
    def pending(self):
        return tuple(self.by_alias.values())


def fingerprint(session, owner, *, include_scene=True):
    state = session.conversation_memory.manifest
    return identity(
        snapshot_stamp(session, owner, include_scene=include_scene),
        state.model_dump_json() if state else "",
    )


def _describe(p):
    if not p.canonical:
        return {}
    from ...contracts.turn import BrainTurn
    from ...semantics.recovery_frame import StepFields
    from ..amendments import role_summary

    frame = StepFields(BrainTurn.model_validate(p.canonical))
    arguments = role_summary(p)
    from collections import Counter

    for role, ptr in p.roles.items():
        if role == p.unresolved or not ptr.kinds or role == "focus":
            continue
        if len(ptr.kinds) > 1 and role in {"target", "source", "members"}:
            # A group is one revision subject, even if U encoded it as
            # several distinct sources. No object IDs enter the wire view.
            slot = arguments.setdefault(role, {})
            slot.pop("names", None)
            slot["members"] = dict(Counter(ptr.kinds))
        if role in arguments and len(set(ptr.kinds)) == 1:
            # The bound type supersedes unselected catalog alternatives.
            # Keep restrictions separately from these display hints.
            arguments[role].pop("names", None)
            arguments[role]["name"] = ptr.kinds[0]
    actions = []
    for op in frame.operations:
        if frame.robot:
            actions.append(op.task_type.value)
            landing = op.placement_target
            if landing:
                slot = arguments.setdefault("destination", {})
                if landing.relation:
                    slot["relation"] = landing.relation
                if landing.offset and landing.offset.measurement:
                    slot["distance"] = landing.offset.measurement.phrase
        elif frame.edit:
            actions.append(op.operation)
            if op.operation == "translate":
                entry = arguments.setdefault("target", {})
                if op.direction:
                    entry["direction"] = str(op.direction)
                if op.distance_m is not None:
                    entry["metres"] = op.distance_m
    for role, g in p.origin.groups.items():
        if role not in arguments or g.mode in {"unspecified", "candidate"}:
            continue
        if g.mode == "all":
            arguments[role]["count"] = "all"
        elif g.requested_count is not None:
            arguments[role]["count"] = g.requested_count
    return {
        "domain": p.route,
        "arguments": arguments,
        **({"actions": actions} if actions else {}),
    }


def member_terms(catalog, text, pending):
    from ...semantics.noun_index import named_assets

    if not any(p.roles for p in pending) or not getattr(catalog, "models", None):
        return ()
    return tuple(
        (phrase, tuple(names)) for phrase, names in named_assets(text, catalog).items()
    )


def _proposal(session, state, aliases, payload, text=""):
    """Expose one fully bound proposal only to the planning-only entry."""
    from ...web.protocol import digest

    if (
        len(aliases) != 1
        or state.state != "planned_only"
        or state.unresolved
        or state.blocked
        or "pending_question" in payload
        or session.scene is None
    ):
        return None
    alias, p = next(iter(aliases.items()))
    if (
        p.route != "robot_task"
        or p.unresolved
        or not p.canonical
        or p.depends_on
        or p.origin.after
        or p.key in state.retired
        or p.scene_digest != digest(session.scene)
        or p.catalog_revision
        != getattr(session.pipeline.asset_catalog, "revision", None)
        or not p.bindings
        or not p.roles.get("focus")
        or any(len(ids) != 1 for ids in p.bindings.values())
        or any(len(ptr.ids) != 1 for ptr in p.roles.values())
    ):
        return None
    from ...contracts.turn import BrainTurn

    turn = BrainTurn.model_validate(p.canonical)
    task = turn.task_intent
    if not task or turn.status != "accepted" or len(task.operations) != 1:
        return None
    if {e.entity_id for e in task.entities} != p.bindings.keys():
        return None
    for role in ("source", "target", "destination", "reference"):
        key = getattr(task.operations[0], role)
        if key and (
            role not in p.roles or list(p.roles[role].ids) != p.bindings.get(key)
        ):
            return None
    # A new asset mentioned in this turn cannot be silently replaced by
    # the previously bound instance. Do not infer a role or pick a variant.
    if text and getattr(session.pipeline.asset_catalog, "models", None):
        from ...semantics.noun_index import named_assets

        kinds = {kind for ptr in p.roles.values() for kind in ptr.kinds}
        if any(
            kinds.isdisjoint(candidates)
            for candidates in named_assets(
                text, session.pipeline.asset_catalog
            ).values()
        ):
            return None
    return alias


def build(session, owner, text, turn, *, fresh=False, limit=5, planning_only=False):
    memory = session.conversation_memory
    state, pending = read_ledger(memory, owner)
    aliases = {} if fresh else {f"p{i}": p for i, p in enumerate(pending, 1)}
    pointers = {}
    invalid = {}
    handles = {}
    candidates = set()

    def grant(ptr, *, candidate=False):
        if not ptr or fresh:
            return None
        try:
            resolve(session, owner, ptr)
        except ValueError:
            invalid.setdefault("expired_" + str(len(invalid) + 1), ptr)
            return None
        for k, item in pointers.items():
            if ptr == item and candidate == (k in candidates):
                return k
            # A confirmed grip and the last action can refer to exactly the
            # same live instance. Keep the stronger, hand-bound grant. Never
            # merge a selection pool, a stale incarnation or a different hand.
            if (not candidate and k not in candidates and item.hand and not ptr.hand
                    and replace(item, hand=None) == ptr):
                return k
        alias = f"r{len(pointers) + 1}"
        pointers[alias] = ptr
        if candidate:
            candidates.add(alias)
        scope = (
            "candidates"
            if candidate
            else "held"
            if ptr.hand
            else "one"
            if len(ptr.ids) == 1
            else "set"
        )
        handles[alias] = {"scope": scope, **_summary(ptr)}
        return alias

    def roles(data, *, retired=frozenset()):
        return {
            k: v
            for k, p in data.items()
            if not retired.intersection(p.ids) and (v := grant(p))
        }

    payload = {"goal_state": "empty" if fresh else state.state}
    if aliases:
        visible = []
        local = {p.key: k for k, p in aliases.items()}
        for alias, p in aliases.items():
            assert p.origin is not None
            row = {"id": alias, "instruction": p.instruction}
            row.update(_describe(p))
            if p.unresolved:
                row["select"] = p.unresolved
            # A narrowing pool is internal authority for *this pending
            # role*, not a general reference. Publish the actual winner
            # when known, never the complete pool under a second alias.
            grants = roles(
                {
                    role: ptr
                    for role, ptr in {**p.grants, **p.roles}.items()
                    if not (
                        (group := p.origin.groups.get(role))
                        and group.candidate_ids
                        and set(ptr.ids) != set(group.selected_ids)
                    )
                }
            )
            for role, group in p.origin.groups.items():
                if group.candidate_ids and not group.selected_ids:
                    target = present(session, owner, group.candidate_ids)
                    key = grant(target, candidate=True)
                    if key:
                        grants[role] = key
            for role, producer in p.depends_on.items():
                grants[role] = (
                    local.get(producer, "unavailable")
                    + "."
                    + p.origin.result_roles.get(role, "focus")
                )
            if grants:
                row["roles"] = grants
            if p.origin.after:
                row["after"] = [local.get(uid, "unavailable") for uid in p.origin.after]
            # Wire labels are scoped to a single view. Never surface a stale
            # rN as a live selection after a reorder or an intervening turn.
            conditions = {
                key: value
                for key, value in p.conditions.items()
                if not key.endswith(".ref")
                and not (
                    key.endswith(".exclude")
                    and value.startswith("r")
                    and value[1:].isdigit()
                )
            }
            if conditions:
                row["conditions"] = conditions
            if state.undo.get(p.key):
                row["can_undo"] = list(
                    next(
                        (
                            x.changed[p.key]
                            for x in reversed(state.revisions)
                            if p.key in x.changed
                        ),
                        [],
                    )
                )
            visible.append(row)
        payload["pending"] = visible
    hands = {}
    for name, oid in hand_state(session).items():
        if oid in (None, "unknown"):
            hands[name] = "unknown" if oid is not None else "empty"
        else:
            ptr = present(session, owner, [oid])
            hands[name] = (grant(replace(ptr, hand=name)) if ptr else None) or "unknown"
    if not fresh:
        payload["confirmed_hands"] = hands
        recent = []
        # Never expose observed IDs, row data, full commands, raw replies or
        # the plan's predicted end state. Each result grant owns a precise role.
        seen_focus = False
        retired = set()
        for age, t in enumerate(reversed(memory.recent_turns[-5:]), 1):
            row = {"outcome": t.final_outcome, "executed": t.executed, "turns_ago": age}
            facts = []
            # A deleted group never regains its former scope. This also
            # covers imports from sessions predating monotonic scene IDs.
            for f in reversed(t.context_facts):
                if f.record and f.record.confirmed:
                    retired.update(f.record.removed_ids)
                if f.outcome not in {
                    "plan_ready",
                    "scene_updated",
                    "simulation_completed",
                    "answered",
                    "robot_configured",
                }:
                    continue
                desc = {"operations": f.operations}
                if f.record and f.record.confirmed and f.record.removed_ids:
                    # A removal is an event, never a grant to reuse its subject.
                    desc["removed_count"] = len(f.record.removed_ids)
                if (
                    f.record
                    and not f.record.confirmed
                    and (
                        f.record.step_uid in state.retired
                        or f.record.step_uid in {p.key for p in pending}
                    )
                ):
                    continue
                if f.roles:
                    desc["roles"] = roles(f.roles, retired=retired)
                    # Traversal is newest first, serialization oldest first.
                    # Mark the latest subject explicitly. Never fall through
                    # to an older referent if the last one has been retired.
                    if not seen_focus and "focus" in desc["roles"]:
                        payload["previous_focus"] = desc["roles"]["focus"]
                    for key in desc["roles"].values():
                        if key in handles:
                            handles[key].setdefault("last_mentioned_turns_ago", age)
                    if age == 1 and "created_set" in desc["roles"]:
                        payload.setdefault("last_created_set", desc["roles"]["created_set"])
                    seen_focus |= "focus" in f.roles
                    unavailable = sorted(f.roles.keys() - desc["roles"].keys())
                    if unavailable:
                        desc["unavailable"] = unavailable
                if f.record and f.record.proposed:
                    desc["proposed"] = True
                if f.record and f.record.confirmed and f.record.motion:
                    desc["committed_displacement"] = f.record.motion
                if f.record and f.record.confirmed and f.record.edits:
                    desc["committed_parameters"] = f.record.edits
                facts.append(desc)
            if facts:
                row["steps"] = list(reversed(facts))
            if facts or not payload.get("pending"):
                recent.append(row)
        if recent:
            payload["recent"] = list(reversed(recent))
        if (
            not seen_focus
            and not memory.manifest
            and session.dialogue.last_entity_ids
            and not session.dialogue.incomplete_focus_set
        ):
            key = (
                None
                if retired.intersection(session.dialogue.last_entity_ids)
                else grant(present(session, owner, session.dialogue.last_entity_ids))
            )
            if key:
                payload["previous_focus"] = key
        if state.unresolved:
            issue = state.unresolved
            payload["pending_question"] = {"input": issue.text, "reason": issue.reason}
            if issue.question:
                payload["pending_question"]["question"] = issue.question
            if aliases and issue.question and issue.waiting_for:
                key, role = issue.waiting_for
                if key in local:
                    payload["pending_question"]["missing"] = {
                        "id": local[key],
                        "role": role,
                    }
                if issue.basis and issue.candidate:
                    payload["tentative"] = [
                        {"id": i["id"], "edit": i["edit"]}
                        for i in issue.candidate.get("steps", ())
                        if "edit" in i
                    ]
        elif (
            memory.unresolved_chain
            and memory.unresolved_chain.latest_question
            and not any(p.unresolved for p in pending)
        ):
            # Avoid UI candidate numbers; expose only semantic argument names.
            payload["pending_question"] = {"select": "missing role", "goal": "pending"}
    if handles:
        payload["references"] = handles
    # read_ledger has already checked the session, pending step identities
    # and retired steps. Only this checked manifest replaces the V2 turn cap.
    blocked = state.blocked or _blocked(memory.unresolved_chain, limit, continuous=True)
    if blocked:
        payload["not_resumable"] = blocked
    catalog = getattr(session.pipeline, "asset_catalog", None)
    single = next(iter(aliases.values())) if len(aliases) == 1 else None
    terms = member_terms(catalog, text, aliases.values())
    current_terms = terms
    if pointers and not terms and getattr(catalog, "models", None):
        from ...semantics.noun_index import named_assets

        # A spurious history pair can also occur on a fully explicit task.
        # Preserve all literal evidence even without a pronoun.
        current_terms = tuple(
            (word, tuple(names)) for word, names in named_assets(text, catalog).items()
        )
    return View(
        text,
        owner,
        turn,
        fingerprint(session, owner),
        _encoded(payload),
        state,
        aliases,
        pointers,
        invalid,
        frozenset(candidates),
        fresh,
        blocked,
        terms,
        _proposal(session, state, aliases, payload, text)
        if planning_only and not blocked and not invalid and not candidates
        else None,
        member_terms(catalog, single.instruction, (single,))
        if single and {"source", "destination"} <= single.roles.keys()
        else (),
        current_terms,
    )
