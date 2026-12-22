"""Negative execution fences, never an alternative router or argument parser.

C+D may complete a mention. It cannot confer authority to move, lower
a veto, invent a result handle, or re-issue a committed operation.
"""

from __future__ import annotations

import re

from ..models.fusion_roles import may_change_members
from ..semantics.action_language import (
    _NEGATIVE_SCOPE,
    evidence,
    motion_conflict,
    prohibited_actions,
)
from ..semantics.recovery_selection import bare_comparison
from ..session.dialogue_state import DialogueState
from ..session.fusion_memory import is_cancel
from .contracts import unbound_segment

# A bare change-of-argument marker is ambiguous by itself. It cannot grant a
# new action, but is compatible with an existing typed field change.
_MODIFIERS = frozenset({"换成", "改为", "改成", "改用", "换为", "change", "switch", "replace"})


def _cues(source):
    # A clause-initial connective has no left alternative. Recheck the
    # remainder so that real questions, alternatives and vetoes survive.
    if source.count("还是") == 1 and source.lstrip().startswith("还是"):
        return evidence(source.lstrip()[2:])
    return evidence(source)


def _authorized_cues(snapshot, change):
    source = snapshot.current
    cues = _cues(source)
    if change and change.field in {"landing_spacing", "landing_distance"} and set(cues) == {"L"}:
        # The layout detector also recognizes the common gap notation.
        # A measured gap on a bound directional pair is a field, not a layout.
        # All other layout evidence, questions, edits and negations stay intact.
        from ..contracts.measured_length import LENGTH

        if all(word.startswith("间距") for word in cues["L"]):
            return _cues(LENGTH.sub(" ", source))
    if change and change.field in {"order", "step_order"} and cues == {"Q": ["还是"]}:
        # "仍然" reading inside a complete permutation: the prefix is a
        # counted subject, not a first candidate action. Ambiguous pairs,
        # interrogative markers and any conflicting predicate still veto.
        from ..models.literal_evidence import ClauseLiterals

        left, _, right = source.partition("还是")
        if (
            not evidence(left)
            and ClauseLiterals(left).pools == [len(change.value)]
            and set(evidence(right)) == {"R"}
        ):
            return evidence(right)
    return cues


def _unsafe_reuse(source, *, operand=False, cues=None):
    cues = _cues(source) if cues is None else cues
    if is_cancel(source) or prohibited_actions(source) is None or {"Q", "L"} & set(cues):
        return True
    if "E" in cues:
        return not operand or any(v.casefold().strip() not in _MODIFIERS for v in cues["E"])
    return False


def _prior_motion(snapshot):
    if not snapshot.pending:
        return False
    prior = snapshot.pending[0]
    if prior.route is not None:
        return prior.route == "robot_task"
    # Clarification by C+D itself occurs before JEV. In that case there
    # is no route yet. A fragment may complete the request only if the
    # original utterance already authorized motion. JEV still has to
    # independently accept the completed clause as a robot task.
    return bool(
        snapshot.memory.get("pending_question")
        and not motion_conflict(prior.instruction, set(evidence(prior.instruction)))
    )


def _require_authority(step, snapshot, *, same_unbound_segment=False):
    # A grant is needed even if C+D has substituted the correct *name*.
    # Otherwise a stale "it" could pick a different same-name instance.
    text = step.source_text
    if step.references:
        # A live destination never vouches for the old source. A stale
        # pronoun cannot be unbound just because another role was granted.
        if (
            any(
                h in {"previous.focus", "previous.source", "previous.target", "previous.focus_set"}
                for h in snapshot.memory.get("unavailable_references", ())
            )
            and (DialogueState.PRONOUN_SINGULAR.search(text) or DialogueState.PRONOUN_PLURAL.search(text))
            and not any(r.role in {"source", "target", "members"} for r in step.references)
        ):
            raise ValueError("context_reference_stale")
        return
    if step.step == 1 and (
        DialogueState.PRONOUN_SINGULAR.search(text)
        or _IDENTITY_REFERENCE.search(text)
        and (snapshot.pointers or snapshot.expired)
        or DialogueState.PRONOUN_PLURAL.search(text)
        and not step.inherited_from
        or may_change_members(text)
        and snapshot.memory.get("unavailable_references")
    ):
        if step.inherited_from and snapshot.pending and snapshot.pending[0].roles:
            # A rephrased action does not inherit a canonical ID by name.
            raise ValueError("context_reference_stale")
        if same_unbound_segment:
            # A still-unbound proposal and its amendment share one U and
            # one grounding pass. There is no previous physical identity
            # to re-bind. Never use this after a partial commit or a switch.
            return
        if (
            step.instruction != text
            or snapshot.memory.get("unavailable_references")
            or snapshot.pointers
            and not step.inherited_from
        ):
            raise ValueError("context_reference_stale")


def _verify_amendment(change):
    """Reject contradictory evidence. Never convert a sentence to a new action."""
    text = change.quote.strip()
    field = change.field.rsplit(".", 1)[-1]
    if field in {"order", "step_order"} and change.value == tuple(range(1, len(change.value) + 1)):
        raise ValueError("context_step_order_unchanged")
    positive = _NEGATIVE_SCOPE.sub("", text).strip("，。,!.?;； ")
    if positive != text.strip("，。,!.?;； "):
        if not positive:
            raise ValueError("context_action_ambiguous")
        if field in {"name", "color", "distance", "landing_distance"} and change.value not in positive:
            raise ValueError("context_change_evidence_missing")
        # A denied candidate is never positive evidence for a selection.
        if field not in {"name", "color", "distance", "landing_distance"} and not bare_comparison(positive):
            raise ValueError("context_action_ambiguous")
    if re.search(r"不[拿取选抓挑放删动做推拉移开关]|\bnot\b", text, re.IGNORECASE):
        raise ValueError("context_action_ambiguous")
    if field in {"selection", "member_first"}:
        from .selection_evidence import selection_attested

        comparison = bare_comparison(positive)
        if comparison and comparison[0] != change.value:
            raise ValueError("context_change_conflict")
        if not selection_attested(positive, change.value):
            raise ValueError("context_change_evidence_missing")


_IDENTITY_REFERENCE = re.compile(
    r"(?:刚才|上次|之前|刚刚|原先)(?:的|那)|(?:同一|原来那)[件个只把根支]"
    r"|\b(?:the same|that same|the previous|the earlier)\b",
    re.IGNORECASE,
)


def verify_operand_evidence(session, snapshot, step):
    """A completion may supply an omitted role, never erase a named operand.

    This fence never chooses a noun/role, nor does it feed inventory back
    into the model. Treat all registered senses of a word as alternatives.
    """
    from ..semantics.noun_index import named_assets

    text = step.source_text
    stale = [
        ptr for key, ptr in snapshot.expired.items() if ptr and key.startswith(("previous.", "pending_"))
    ]
    deictic = (
        DialogueState.PRONOUN_SINGULAR.search(text)
        or DialogueState.PRONOUN_PLURAL.search(text)
        or _IDENTITY_REFERENCE.search(text)
    )
    if text == step.instruction and not (stale and deictic):
        return
    catalog = getattr(session.pipeline, "asset_catalog", None)
    if not getattr(catalog, "models", None):
        return
    mentions = named_assets(text, catalog)
    completed = named_assets(step.instruction, catalog)
    allowed = {name for variants in completed.values() for name in variants}
    if any(not allowed.intersection(options) for options in mentions.values()):
        raise ValueError("context_operand_evidence_lost")
    if stale and deictic and any(allowed.intersection(ptr.kinds) for ptr in stale):
        # A fresh grant for another operand or an older, same-name object
        # cannot authorize the deleted referent.
        raise ValueError("context_reference_stale")


def validate_scope(snapshot, decision, current, pending):
    if decision.intent in {"continue", "revise", "append"} and snapshot.blocked:
        raise ValueError(snapshot.blocked)
    if decision.change and decision.change.field == "withdraw_last":
        from .amendments import withdrawal

        if (
            decision.intent != "revise"
            or current
            or not pending
            or decision.change.value != withdrawal(snapshot.pending, snapshot.current)
            or not all(decision.change.value in p.prohibitions for p in pending)
        ):
            raise ValueError("context_negation_dropped")
        return
    if decision.change:
        _verify_amendment(decision.change)
    if is_cancel(snapshot.current):
        raise ValueError("context_action_ambiguous")
    # A read's authority ends at its answer, even when C+D labelled
    # the utterance as a revision of a previously mixed sequence.
    cues = _authorized_cues(snapshot, decision.change) if pending else {}
    if any(p.route != "scene_query" for p in pending) and (
        current
        and all(p.route == "scene_query" for p in current)
        or decision.change
        and pending[0].route == "scene_query"
        or set(cues) == {"Q"}
    ):
        raise ValueError("context_action_ambiguous")
    if any(p.route == "robot_task" for p in pending):
        # A retained action bypasses JEV. This fence also covers a retained
        # suffix and a proposed append, not just the first repaired step.
        if _unsafe_reuse(snapshot.current, operand=bool(decision.change), cues=cues):
            raise ValueError("context_motion_not_authorized")
        if decision.intent == "append" and current and all(p.route != "robot_task" for p in current):
            raise ValueError("context_motion_not_authorized")
    if (
        decision.change
        and pending
        and (is_cancel(snapshot.current) or "Q" in cues and pending[0].route != "scene_query")
    ):
        raise ValueError("context_action_ambiguous")

    def normalized(text):
        return text.casefold().strip().rstrip("。！？，；,.!?;").strip()

    completed = {normalized(s) for s in snapshot.memory.get("completed_steps", ())}
    unbound = (
        decision.intent in {"continue", "revise", "append"}
        and snapshot.pending
        and not completed
        and not snapshot.pointers
        and not snapshot.expired
        and unbound_segment(snapshot.pending) == len(snapshot.pending)
        and not any(item.prohibitions for item in snapshot.pending)
        and all(p.route == "robot_task" for p in current)
    )
    for step, p in zip(decision.steps, current, strict=True):
        _require_authority(step, snapshot, same_unbound_segment=bool(unbound))
        if (
            completed
            and normalized(step.instruction) in completed
            and normalized(step.instruction) != normalized(step.source_text)
            and decision.intent in {"continue", "revise", "append", "follow_up"}
        ):
            raise ValueError("context_completed_replay")
        # Prior success, cancellation or a restatement request conveys no
        # residual write authority. Guard *both* edit branches, even if the
        # resolver guessed an action that JEV would classify correctly.
        if (
            decision.intent == "follow_up"
            and p.route in {"scene_edit", "scene_layout"}
            and not {"E", "L"}.intersection(_cues(step.source_text))
        ):
            raise ValueError("context_write_not_authorized")
        if step.source_text == step.instruction:
            continue
        if decision.intent == "new_task":
            # decode_page has already checked the lossless action slice;
            # JEV validated that exact imperative including all qualifiers.
            continue
        cues = set(_cues(step.source_text))
        if decision.intent == "follow_up" and p.route == "scene_edit":
            # A revised distance is not evidence for an additional move
            # after the first one has already been committed.
            from ..models.literal_evidence import ClauseLiterals

            actions = evidence(step.source_text)
            if ClauseLiterals(step.source_text).lengths and all(
                w.casefold().strip() in _MODIFIERS for w in actions.get("E", ())
            ):
                recent = snapshot.memory.get("recent_tasks", [])
                last = next(
                    (
                        s
                        for row in reversed(recent)
                        for s in reversed(row.get("steps", []))
                        if s.get("outcome") == "scene_updated"
                    ),
                    None,
                )
                if last and "translate" in last["operations"]:
                    raise ValueError("context_committed_distance_unclear")
        if p.route == "robot_task":
            # A bare operand can inherit the pending action. A completed
            # non-motion task cannot turn into motion through ellipsis.
            inherited = decision.intent in {"continue", "revise", "append"} and _prior_motion(snapshot)
            if "R" in cues:
                if motion_conflict(step.source_text, cues):
                    raise ValueError("context_motion_not_authorized")
            elif not inherited or _unsafe_reuse(step.source_text, operand=True):
                raise ValueError("context_motion_not_authorized")
        if p.route != "scene_query" and cues == {"Q"}:
            raise ValueError("context_action_ambiguous")

    from .edit_authority import check_completion

    check_completion(snapshot, decision, current, pending)
