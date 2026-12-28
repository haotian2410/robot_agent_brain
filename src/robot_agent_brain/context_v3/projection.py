"""Immutable, allow-listed memory projection. Neither requests nor replies are transcripts."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from dataclasses import replace

from ..asset_name_normalization import asset_name_for_object
from ..scene.component_access import SceneIndex
from ..session.fusion_memory import incomplete
from ..web.protocol import digest
from .contracts import Pending, Pointer, Snapshot, unbound_segment


def _encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def present(session, owner, ids):
    """Resolve a complete set or nothing. Never truncate a deleted group."""
    scene = session.scene
    ids = tuple(dict.fromkeys(ids))
    if scene is None or not ids:
        return None
    by_id = {o.object_id_in_scene: o for o in scene.objects}
    if any(i not in by_id for i in ids):
        return None
    index = SceneIndex(scene)
    assets = getattr(session.pipeline, "assets", None)
    aliases = getattr(session.pipeline, "aliases", None)
    kinds = tuple(asset_name_for_object(by_id[i], index, assets, aliases) for i in ids)
    if not all(kinds):
        return None
    identity = tuple((index.metadata_type(i), index.metadata_ref(i)) for i in ids)
    return Pointer(ids, kinds, scene.scene_id, owner, identity)


def resolve(session, owner, pointer):
    if (
        pointer is None
        or pointer.owner != owner
        or present(session, owner, pointer.ids) != replace(pointer, hand=None)
        or (pointer.hand is not None and pointer.ids != (hand_state(session).get(pointer.hand),))
    ):
        raise ValueError("context_reference_stale")
    return pointer.ids


def _summary(pointer):
    return {"count": len(pointer.ids), "members": dict(Counter(pointer.kinds))}


def hand_state(session):
    if session.arm_states:
        return {
            str(side): state.holding_object if state.state_known else "unknown"
            for side, state in session.arm_states.arms.items()
        }
    return {
        str(side): oid for side, oid in (session.holding_by_arm or {"single": session.holding_object}).items()
    }


def snapshot_stamp(session, session_id, *, include_scene=True):
    """Compare immutable application facts again after the lease has been granted."""
    memory = session.conversation_memory
    current = memory.unresolved_chain
    data = [
        session_id,
        digest(session.scene) if include_scene and session.scene is not None else None,
        getattr(getattr(session.pipeline, "asset_catalog", None), "revision", None),
        memory.goals.model_dump(mode="json"),
        [p.model_dump(mode="json") for p in memory.pending_context],
        current.model_dump(mode="json") if current else None,
        hand_state(session),
        session.dialogue.model_dump(mode="json"),
        [
            r.model_dump(mode="json", include={"turn_id", "context_facts", "finalization_revision"})
            for r in memory.recent_turns[-5:]
        ],
    ]
    return hashlib.sha256(_encoded(data).encode()).hexdigest()


def _pending_view(memory):
    """Prefer current typed steps. Do not reconstruct work from historical text."""
    if memory.pending_context:
        return list(memory.pending_context)
    chain = memory.unresolved_chain
    if chain:
        return [
            Pending(key=it.step_id, instruction=it.instruction, route=it.route_hint)
            for it in incomplete(chain)
            if not it.confirmed_effects
        ]
    if memory.goals.has_proposal:
        saved = memory.goals.reorderable or memory.goals.bound_choice
        if saved:
            # A pre-V3 proposal may have several source clauses but is one
            # bound, unexecuted control segment. Never revive its suffix as
            # additional commands on an order change.
            return [
                Pending(
                    key="p1",
                    instruction=saved.turn.instruction,
                    route="robot_task",
                    clauses=list(memory.goals.remaining),
                    canonical=saved.turn.model_dump(mode="json"),
                    bindings={k: [i] for k, i in saved.bindings.items()},
                    scene_digest=saved.scene_digest,
                    catalog_revision=saved.turn.asset_catalog_revision,
                )
            ]
        return [Pending(key=f"p{i}", instruction=s) for i, s in enumerate(memory.goals.remaining, 1)]
    return []


def _blocked(chain, limit, *, continuous=False):
    if not chain:
        return None
    if any(row.confirmed_effects for row in incomplete(chain)):
        return "execution_partial_requires_new_task"
    if chain.state.value == "exhausted":
        return None if continuous else "conversation_recovery_exhausted"
    if chain.state.value not in {"waiting_user", "resolving"}:
        return "conversation_recovery_blocked"
    if not continuous and len(chain.failed_user_turn_ids) >= limit:
        return "conversation_recovery_exhausted"
    return None


def build(session, owner, text, *, fresh=False, limit=5):
    from .amendments import offer, role_summary

    memory = session.conversation_memory
    goals = memory.goals
    chain = memory.unresolved_chain
    blocked = _blocked(chain, limit)
    pending = () if fresh else tuple(_pending_view(memory))
    status = (
        "empty"
        if fresh
        else "waiting_user"
        if chain or goals.pending_questions
        else "planned_only"
        if goals.has_proposal
        else goals.lifecycle
    )
    projected = {}
    invalid = {}

    def grant(name, pointer):
        # Remember a newer invalid reference. Never fall through to an
        # older object with a similar name when the newest one was deleted.
        if name in invalid or name in projected or fresh:
            return
        try:
            resolve(session, owner, pointer)
        except ValueError:
            invalid[name] = pointer
            return
        # A selected instance often occurs as source, focus and pending
        # operand at once. Its grant is a capability, not a log entry.
        # Names for older turns stay in the history, but prompt and grammar
        # offer just one handle for the *same* ordered identity and hand.
        if any(
            value == pointer or value.hand and replace(value, hand=None) == pointer
            for value in projected.values()
        ):
            return
        projected[name] = pointer

    holding = {}
    hands = hand_state(session)
    for side, oid in hands.items():
        if oid in (None, "unknown"):
            holding[side] = "empty" if oid is None else "unknown"
            continue
        p = present(session, owner, [oid])
        if not p:
            holding[side] = "unknown"
            continue
        holding[side] = p.kinds[0]
        grant("confirmed.held" if len(hands) == 1 else f"confirmed.held_{side}", replace(p, hand=side))

    history = []
    older = list(memory.recent_turns[-5:]) if not fresh else []
    for t in older:
        row = {"instruction": t.effective_instruction or t.raw_user_text, "outcome": t.final_outcome}
        if t.context_facts:
            row["steps"] = [
                {
                    "operations": f.operations,
                    "outcome": f.outcome,
                    "roles": {k: _summary(p) for k, p in f.roles.items()},
                }
                for f in t.context_facts
            ]
        history.append(row)
    visited = set()
    for n, t in enumerate(reversed(older), 1):
        for f in reversed(t.context_facts):
            if f.outcome not in {"plan_ready", "scene_updated", "answered", "simulation_completed"}:
                continue
            for role in ("source", "destination", "focus", "reference", "created_set", "target"):
                p = f.roles.get(role)
                if p is None:
                    continue
                key = "focus_set" if role == "focus" and len(p.ids) > 1 else role
                if role in visited and any(grant_value.ids == p.ids for grant_value in projected.values()):
                    continue
                label = "previous" if role not in visited else f"turn_{n}"
                visited.add(role)
                grant(f"{label}.{key}", p)
    # The dialogue store is also the compatibility path for a pre-v3 session.
    active_ids = session.dialogue.last_entity_ids
    if not fresh and "focus" not in visited and active_ids and not session.dialogue.incomplete_focus_set:
        grant(
            "previous.focus_set" if len(active_ids) > 1 else "previous.focus",
            present(session, owner, active_ids),
        )
    for i, pending_item in enumerate(pending, 1):
        for role, pointer in pending_item.roles.items():
            grant(f"pending_{i}.{role}", pointer)

    completed = (
        [s.instruction for s in chain.step_ledger if s.completed_outcome] if chain and not fresh else []
    )
    if not completed and not fresh:
        # A committed turn has no active failure chain. Read only factual
        # outcomes for its current goal, never planned commands as effects.
        rows = (
            t
            for t in reversed(older)
            if t.context_facts
            and t.final_outcome in {"answered", "scene_updated", "simulation_completed", "robot_configured"}
        )
        latest = next(rows, None)
        if latest and not pending and status == "completed":
            completed = [
                f.instruction
                for f in latest.context_facts
                if f.outcome in {"scene_updated", "simulation_completed", "robot_configured", "answered"}
            ]
    state = {
        "task_status": status,
        "current_goal": "" if fresh else goals.current_goal,
        "remaining_steps": [clause for p in pending for clause in p.clauses or [p.instruction]],
        "completed_steps": completed,
        "recent_tasks": history,
        "references": {name: _summary(pointer) for name, pointer in projected.items()},
        "confirmed_conditions": {
            f"p{i}.{k}": v for i, p in enumerate(pending, 1) for k, v in p.conditions.items()
        },
        "pending_question": None
        if fresh
        else (
            chain.latest_question
            if chain
            else goals.pending_questions[-1]["question"]
            if goals.pending_questions
            else None
        ),
        "unresolved_slots": [p.unresolved for p in pending if p.unresolved],
        "holding": holding,
    }
    if invalid:
        state["unavailable_references"] = sorted(invalid)
    if pending and (roles := role_summary(pending[0])):
        state["pending_roles"] = roles
        if pending[0].unresolved in roles:
            # A grounding question displayed in the UI contains internal
            # candidate numbers. A semantic slot is sufficient here.
            state["pending_question"] = {"select": pending[0].unresolved}
    for i, item in enumerate(pending, 1):
        if item.prohibitions:
            state["confirmed_conditions"][f"p{i}.withdrawn_actions"] = list(item.prohibitions)
    width = unbound_segment(pending)
    if width > 1:
        state["revise_segment_length"] = width
    if not fresh and goals.changes:
        for key, change in goals.changes.items():
            if (
                "value" in change
                and key not in state["confirmed_conditions"]
                and f"p1.{key}" not in state["confirmed_conditions"]
            ):
                state["confirmed_conditions"][key] = change["value"]
    if blocked:
        state["not_resumable"] = blocked
    patches = {} if fresh or blocked else offer(session, pending, text)
    return Snapshot(
        text,
        _encoded(state),
        snapshot_stamp(session, owner),
        projected,
        patches,
        pending,
        blocked,
        fresh,
        expired=invalid,
    )
