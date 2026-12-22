"""Capabilities for changing one field of an already checked semantic operation.

The model owns the choice of slot. No extraction from old natural language,
no comparison of two independently inferred task descriptions.
"""

from __future__ import annotations

from ..contracts.measured_length import (
    LENGTH,
    MeasuredLength,
    PlacementOffset,
    quoted_length,
)
from ..contracts.spatial import (
    DIRECTIONAL_LANDINGS,
    EXTREME_SPATIAL_RELATIONS,
    SpatialRelation,
)
from ..contracts.task_intent import QuantityMode
from ..contracts.turn import BrainTurn
from ..semantics.recovery_frame import StepFields, _put_filter
from ..web.protocol import digest

_RANK = sorted(EXTREME_SPATIAL_RELATIONS)
_REGION = ("table_left", "table_right", "table_front", "table_back")
_TEXT = {"type": "string", "minLength": 1}


def _menu(values):
    return {"type": "string", "enum": list(values)}


def withdrawal(pending, text):
    """A negative amendment can only narrow an unexecuted sequence.

    A single operation, a question and a mixed segment are not eligible.
    For an already typed proposal, the veto must match the final operation.
    For unbound clauses, the retained segment is checked again after U.
    """
    from ..semantics.action_language import (
        _NEGATIVE_SCOPE,
        evidence,
        isolated_skill_matches,
        prohibited_actions,
    )
    from ..session.fusion_memory import is_cancel
    from .contracts import unbound_segment

    if not pending or set(evidence(text)) - {"R"}:
        return None
    # A one-field revision cannot also carry a new affirmative goal or
    # a cancellation of the entire task. Ignore the denied predicate when
    # looking for these conflicts; it is not authority for a second action.
    remainder = _NEGATIVE_SCOPE.sub(" ", text).strip(" 。！？!?，,;；.")
    denied = prohibited_actions(text, prior_action=True)
    if not denied or len(denied) != 1:
        return None
    (skill,) = denied
    # Retaining the opposite state is compatible with the veto. Only an
    # unqualified state qualifier is accepted here, never a second object.
    import re

    qualifier = {
        "close": r"保持(?:打开|开启)(?:状态)?|\b(?:leave|keep) (?:it )?open\b",
        "open": r"保持(?:关闭|关着)(?:状态)?|\b(?:leave|keep) (?:it )?(?:closed|shut)\b",
    }.get(skill)
    if qualifier:
        remainder = re.sub(
            f"(?:^|[，,；;])\\s*(?:{qualifier})$", "", remainder, flags=re.IGNORECASE
        ).strip()
    if evidence(remainder) or is_cancel(remainder):
        return None
    if len(pending) > 1:
        return (
            skill
            if (
                unbound_segment(pending) == len(pending)
                and isolated_skill_matches(pending[-1].instruction, skill)
            )
            else None
        )
    (p,) = pending
    if p.route != "robot_task" or not p.canonical or len(p.clauses) < 2:
        return None
    intent = BrainTurn.model_validate(p.canonical).task_intent
    if (
        intent
        and len(intent.operations) == len(p.clauses)
        and intent.operations[-1].task_type.value == skill
        and all(op.task_type.value != skill for op in intent.operations[:-1])
    ):
        return skill
    return None


def _frame(turn):
    frame = StepFields(turn)
    if frame.robot:
        roles = ("source", "destination", "reference", "target")
    elif frame.layout:
        roles = ("member",)
    else:
        roles = ("target", "reference")
    slots = {}
    for role in roles:
        ids = frame.subjects_for(role)
        if len(ids) != 1:
            continue
        entity = next((e for e in frame.entities if e.entity_id in ids), None)
        if entity is not None and hasattr(entity, "scene_object_ids") and entity.semantic_name != "table":
            slots[role] = entity
    return frame, slots


def _landing(frame):
    """Only a directional, single-operation transfer has one editable landing.

    Ranking an object, translating it and setting its final separation are
    different constraints. A receptacle interior has no directional offset.
    """
    if not frame.robot or len(frame.operations) != 1:
        return None
    dest = frame.operations[0].placement_target
    if dest and dest.kind == "relative_object" and dest.reference and dest.relation in DIRECTIONAL_LANDINGS:
        return dest
    return None


def role_summary(item):
    """Give C+D the argument names of the unfinished operation, never its IDs.

    A user may identify a different argument from the one previously asked
    about. The tool schema alone lists field paths, not which noun each owns.
    """
    if not item.canonical:
        return {}
    frame, slots = _frame(BrainTurn.model_validate(item.canonical))
    result = {}
    for role, entity in slots.items():
        name = entity.semantic_name
        alternatives = list(dict.fromkeys(getattr(entity, "aliases", [])))
        if not name and not alternatives:
            name = getattr(entity, "category", "")
        selection = [
            x.relation for x in frame.relations if x.subject == entity.entity_id and x.scope == "selection"
        ]
        facts = {
            "name": name,
            "names": alternatives,
            "color": getattr(entity, "color", None),
            "selection": selection,
        }
        result[role] = {k: v for k, v in facts.items() if v}
    return result


def _group_extent(text):
    """A plural amendment needs its own authority. A number is a hard limit."""
    from ..models.fusion_roles import has_group_reference, may_change_members
    from ..models.literal_evidence import ClauseLiterals
    from ..models.request_schema import EXCLUSION_CUE

    if not has_group_reference(text) or may_change_members(text) or EXCLUSION_CUE.search(text):
        return False, None
    literals = ClauseLiterals(text)
    if not literals.quantities:
        import re

        if re.search(r"\bboth\b|俩", text, re.IGNORECASE):
            return True, 2
        return True, None
    count = literals.single_count
    return bool(count and count > 1), count


def offer(session, pending, text):
    """Structural options only. Do not label a user turn by matching its words."""
    goals = session.conversation_memory.goals
    options = {}
    measures = [m.group() for m in LENGTH.finditer(text)]
    if not pending:
        if goals.placement and goals.lifecycle == "completed" and len(measures) == 1:
            options["spacing"] = _menu(["edge_to_edge", "center_to_center", "reference_boundary"])
        return options
    veto = withdrawal(pending, text)
    if veto:
        return {"withdraw_last": _menu([veto])}
    # A complement needs a negative grant, not a positive ordinal or
    # "all". Let C+D express it as a full step, with an exclude reference.
    from ..models.fusion_roles import may_change_members

    if may_change_members(text):
        return options
    # A slot edit would silently retain the *entire* previous action. If
    # the user supplied an affirmative motion verb, require a step with
    # its own action and destination, even if it includes a selector.
    # C+D still owns the intent and JEV owns the resulting route.
    from ..semantics.action_language import evidence

    states_action = "R" in evidence(text)
    if goals.reorderable and len(goals.remaining) == len(goals.reorderable.turn.task_intent.operations):
        count = len(goals.remaining)
        options["order"] = {
            "type": "array",
            "minItems": count,
            "maxItems": count,
            "uniqueItems": True,
            "items": {"type": "integer", "minimum": 1, "maximum": count},
        }
    else:
        # A language-only pending list has no executable skills yet. Permit
        # reordering independent clauses but never reverse a symbolic edge.
        from .contracts import unbound_segment

        count = unbound_segment(pending)
        if count > 1 and not any(p.depends_on for p in pending[:count]):
            options["step_order"] = {
                "type": "array",
                "minItems": count,
                "maxItems": count,
                "uniqueItems": True,
                "items": {"type": "integer", "minimum": 1, "maximum": count},
            }
    if goals.shared_transfer:
        options["member_first"] = _menu(_RANK)
    if (
        goals.bound_choice
        and goals.lifecycle == "planned"
        and not goals.pending_questions
        and not states_action
    ):
        options["unchanged"] = _menu(["confirmed"])
    p = pending[0]
    if not p.canonical:
        return options
    previous = BrainTurn.model_validate(p.canonical)
    frame, slots = _frame(previous)
    if len(frame.operations) > 1 or states_action:
        return options
    if frame.edit and any(op.operation in {"add", "replace"} for op in frame.operations):
        return options
    collective, _ = _group_extent(text)
    for role, ent in slots.items():
        if ent.semantic_name == "held_item":
            continue
        options[f"{role}.selection"] = _menu(
            [*_RANK, *_REGION] + (["all"] if collective and role in {"source", "target", "member"} else [])
        )
        options[f"{role}.color"] = _TEXT
        if frame.robot and role in {"source", "destination", "target"}:
            options[f"{role}.name"] = _TEXT
    landing = _landing(frame)
    if landing and not measures and not p.unresolved and p.bindings:
        options["landing_relation"] = _menu(v for v in DIRECTIONAL_LANDINGS if v != landing.relation)
    if len(measures) == 1 and len(frame.operations) == 1:
        op = frame.operations[0]
        if getattr(op, "distance_m", None) is not None or getattr(op, "measurement", None):
            options["distance"] = _menu(measures)
        target = getattr(op, "placement_target", None)
        if getattr(target, "offset", None) or getattr(op, "placement_offset", None):
            options["landing_distance"] = _menu(measures)
        elif landing and not p.unresolved and p.bindings:
            # Only one quoted length exists. C+D supplies the missing semantics,
            # never a freely generated scalar or a different source/anchor.
            options["landing_spacing"] = _menu(
                ("product_default", "edge_to_edge", "reference_boundary", "center_to_center")
            )
    return options


def _entity_by_quote(session, entity, phrase):
    from ..asset_name_normalization import canonical_name, matched_term
    from ..semantics.noun_index import reference_vocabulary

    pipeline = session.pipeline
    labels, words = reference_vocabulary(pipeline.asset_catalog, session.scene, pipeline.assets)
    candidates = words.get(matched_term(phrase, words), set())
    name = canonical_name(phrase, pipeline.aliases)
    if not candidates and name in labels:
        candidates = {name}
    if not candidates:
        raise ValueError("context_change_object_unresolved")
    # A display name or a user tag may denote multiple catalogue variants.
    # Let the same instance selector as fresh U pick the one present in the
    # actual scene, and ask if more than one matched. No catalogue tie-break.
    if len(candidates) > 1:
        from ..semantics.noun_index import variant_fields

        return variant_fields(entity, phrase, candidates)
    return {"semantic_name": next(iter(candidates)), "aliases": [], "tags": []}


def _measure(turn, op, field, phrase, raw, *, new_basis=None):
    value, unit = quoted_length(phrase)
    measure = MeasuredLength(
        operation_id=op.operation_id or "op-1",
        clause=raw,
        field=field,
        phrase=phrase,
        value=float(value),
        unit=unit,
    )
    if field == "placement_offset":
        offset = op.placement_target.offset if turn.task_intent else op.placement_offset
        from ..semantics.motion_evidence import explicit_distance_basis

        basis = explicit_distance_basis(raw)
        if offset is None:
            if not new_basis or not _landing(StepFields(turn)) or (basis and new_basis != basis):
                raise ValueError("context_change_conflict")
            explicit = {} if new_basis == "product_default" else {"basis": new_basis}
            op.placement_target.offset = PlacementOffset(measurement=measure, **explicit)
        else:
            offset.measurement = measure
            if basis:
                offset.basis, offset.basis_source = basis, "explicit"
    else:
        op.distance_m, op.measurement = measure.metres, measure


def amend(session, pending, decision, text):
    """Return a new checked turn and only the still-authorized prior bindings."""
    change = decision.change
    key, value = change.field, change.value
    if (
        not pending.canonical
        or not session.scene
        or (
            pending.scene_digest != digest(session.scene)
            or not pending.catalog_revision
            or pending.catalog_revision != getattr(session.pipeline.asset_catalog, "revision", None)
        )
    ):
        raise ValueError("failure_context_candidate_snapshot_changed")
    turn = BrainTurn.model_validate(pending.canonical)
    frame, slots = _frame(turn)
    bindings = dict(pending.bindings)
    if key in {"landing_distance", "landing_relation", "landing_spacing"}:
        from ..semantics.noun_index import named_assets

        lexicon = session.pipeline.asset_catalog
        # A one-field change may not swallow a new source or destination.
        names = {e.semantic_name for e in frame.entities}
        if any(not names.intersection(options) for options in named_assets(text, lexicon).values()):
            raise ValueError("context_operand_evidence_lost")
    if key == "landing_relation":
        from .selection_evidence import direction_attested

        target = _landing(frame)
        if (
            not target
            or pending.unresolved
            or not pending.bindings
            or value not in DIRECTIONAL_LANDINGS
            or not direction_attested(text, value)
        ):
            raise ValueError("context_change_conflict")
        target.relation = value
    elif key == "landing_spacing":
        (phrase,) = [m.group() for m in LENGTH.finditer(text)]
        _measure(turn, frame.operations[0], "placement_offset", phrase, text, new_basis=value)
    elif key in {"distance", "landing_distance"}:
        (op,) = frame.operations
        _measure(turn, op, "distance_m" if key == "distance" else "placement_offset", value, text)
    else:
        role, field = key.split(".")
        entity = slots[role]
        bindings.pop(entity.entity_id, None)
        entity.dialogue_ref = entity.dialogue_ref_set = False
        entity.scene_object_ids = []
        if field == "selection":
            if value == "all":
                eligible, count = _group_extent(change.quote)
                if not eligible or role not in {"source", "target", "member"}:
                    raise ValueError("context_selection_invalid")
                entity.quantity_mode, entity.all_available = QuantityMode.ALL, count is None
                entity.count, entity.select_count_from_candidates = count or 1, False
            else:
                region = value in _REGION
                if value not in _RANK and not region:
                    raise ValueError("context_selection_invalid")
                predicate = SpatialRelation(
                    subject=entity.entity_id,
                    relation=value.removeprefix("table_"),
                    reference="table" if region else None,
                )
                if not _put_filter(frame, predicate, replace=decision.intent == "revise"):
                    raise ValueError("context_change_conflict")
        elif field in {"color", "name"} and isinstance(value, str) and value and value in change.quote:
            if field == "color":
                from ..scene.colors import PALETTE, color_name

                color = color_name(value)
                if color not in PALETTE:
                    raise ValueError("context_change_color_unresolved")
                entity.color = color
            else:
                fields = _entity_by_quote(session, entity, value)
                entity.semantic_name, entity.aliases, entity.tags = (
                    fields["semantic_name"],
                    fields["aliases"],
                    fields["tags"],
                )
                entity.category_only = False
                entity.category = next(
                    (
                        r.category
                        for r in session.pipeline.asset_catalog.models
                        if r.name == entity.semantic_name and r.category
                    ),
                    "object",
                )
        else:
            raise ValueError("context_change_evidence_missing")
    # Retain the original action and its evidence. Current amendments are
    # materialized structurally, never used to drive another U call.
    turn.instruction = pending.instruction
    if turn.task_intent:
        turn.task_intent.instruction = turn.instruction
    return BrainTurn.model_validate(turn.model_dump(mode="json")), bindings
