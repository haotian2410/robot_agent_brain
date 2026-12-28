"""Apply role-specific changes to a typed step, never to an execution segment."""

from __future__ import annotations

from copy import deepcopy

from ...contracts.spatial import EXTREME_SPATIAL_RELATIONS, SpatialRelation
from ...contracts.task_intent import PlacementTarget, QuantityMode
from ...contracts.turn import BrainTurn
from ...scene.colors import PALETTE, color_name
from ...semantics.recovery_frame import StepFields
from ..amendments import _entity_by_quote, _measure
from ..binding import _roles
from .protocol import FIELDS


def _entity(frame, role):
    ids = _roles(frame, role)
    chosen = [e for e in frame.entities if e.entity_id in ids]
    if len(chosen) != 1:
        raise ValueError("context_role_not_unique:" + role)
    ent = chosen[0]
    if frame.edit and any(
        op.operation == "add" and op.target == ent.entity_id for op in frame.operations
    ):
        raise ValueError("context_change_conflict")
    return ent


def _operator(frame, role, key):
    ops = [op for op in frame.operations if getattr(op, role, None)]
    if len(ops) != 1:
        raise ValueError("context_role_not_unique:" + role + "." + key)
    return ops[0]


def _color(value):
    color = color_name(value)
    if color not in PALETTE:
        raise ValueError("context_change_color_unresolved")
    return color


def _change_name(session, entity, role, delta, grants):
    if "name" in delta:
        fields = _entity_by_quote(session, entity, delta["name"])
    else:
        ptr = grants.get(role)
        if not ptr:
            return  # A local dependency is bound once the producer is available.
        if len(set(ptr.kinds)) != 1:
            raise ValueError("context_role_not_unique:" + role)
        fields = {"semantic_name": ptr.kinds[0], "aliases": [], "tags": []}
    # Multiple OLS variants are represented as an empty canonical name
    # plus a set of admissible aliases. Two such roles can be disjoint.
    if (
        not entity.category_only
        and entity.semantic_name == fields["semantic_name"]
        and entity.semantic_name
        and not fields["aliases"]
    ):
        return
    entity.semantic_name = fields["semantic_name"]
    entity.aliases = fields["aliases"]
    entity.tags = fields["tags"]
    entity.category_only = False
    names = {entity.semantic_name} if entity.semantic_name else set(entity.aliases)
    categories = {
        r.category
        for r in session.pipeline.asset_catalog.models
        if r.name in names and r.category
    }
    entity.category = next(iter(categories)) if len(categories) == 1 else "object"


def _selection(frame, entity, selector):
    # The edited selector owns its comparison, not independent appearance,
    # support or containment filters. A comparison anchor must be unambiguous.
    subject = entity.entity_id
    old = [
        r
        for r in frame.relations
        if r.scope == "selection"
        and r.subject == subject
        and (
            r.relation in EXTREME_SPATIAL_RELATIONS
            or r.relation in {"nearest", "farthest"}
            or r.reference == "table"
            and r.relation in {"left", "right", "front", "back"}
        )
    ]
    if len(old) > 1:
        raise ValueError("context_selection_ambiguous")
    frame.relations[:] = [r for r in frame.relations if r not in old]
    if selector in {"all", "clear"}:
        return
    ref = "table" if selector.startswith("table_") else None
    if selector in {"nearest", "farthest"}:
        anchors = {
            op.destination_entity
            for op in frame.operations
            if frame.robot and op.source == subject
        }
        if old and old[0].relation in {"nearest", "farthest"}:
            ref = old[0].reference
        elif len(anchors) == 1:
            ref = next(iter(anchors))
        if not ref:
            raise ValueError("context_change_reference_required")
    frame.relations.append(
        SpatialRelation(
            subject=subject, reference=ref, relation=selector.removeprefix("table_")
        )
    )


def _quantity(turn, entity, count):
    entity.count = 1 if count == "all" else count
    entity.all_available = count == "all"
    entity.select_count_from_candidates = False
    entity.quantity_mode = QuantityMode.ALL if count != 1 else QuantityMode.SINGLE
    if entity.entity_id in turn.implicit_quantities:
        turn.implicit_quantities.remove(entity.entity_id)


def _clear_choice(p, role, entity):
    p.bindings.pop(entity.entity_id, None)
    old = p.roles.pop(role, None)
    if old and p.roles.get("focus") == old:
        p.roles.pop("focus", None)
    if p.unresolved in {role, entity.entity_id}:
        p.unresolved = None
    if group := p.origin.groups.get(role):
        group.selected_ids = []
    entity.scene_object_ids = []
    # A revised selector invalidates its frame-local evidence as well as scene IDs.
    if hasattr(entity, "view_index"):
        entity.view_index = None
    entity.dialogue_ref = entity.dialogue_ref_set = False


def _amend_role(session, turn, p, role, delta):
    from .membership import withdraw

    if withdraw(session, p, turn, role, delta):
        return
    frame = StepFields(turn)
    kinds = {FIELDS[key].kind for key in delta}
    identity = kinds.intersection(
        {"ref", "name", "selector", "count", "filter", "exclude"}
    )
    if identity:
        ent = _entity(frame, role)
        previous_set = p.roles.get(role)
        if (
            previous_set
            and len(previous_set.ids) > 1
            and not ({"name", "ref"} & delta.keys())
            and role not in p.grants
        ):
            p.grants[role] = previous_set
        _clear_choice(p, role, ent)
        if "name" in delta or "ref" in delta:
            _change_name(session, ent, role, delta, p.grants)
            turn.selection_pools.pop(ent.entity_id, None)
            p.origin.groups.pop(role, None)
        if "color" in delta:
            ent.color = _color(delta["color"])
        if "exclude" in delta and "exclude" not in p.grants:
            value = delta["exclude"]
            terms = turn.role_exclusions.setdefault(ent.entity_id, [])
            if value not in terms:
                terms.append(value)
        selector = delta.get("selection")
        count = delta.get("count")
        if selector is None and isinstance(count, int) and count > 1:
            # Replacing one winner with an explicit group removes the old
            # rank, without deleting appearance or support constraints.
            _selection(frame, ent, "clear")
        if selector == "all" or count == "all":
            if selector not in {None, "all", "clear"} or count not in {None, "all"}:
                raise ValueError("context_selection_conflict")
            if role in {"destination", "reference"}:
                raise ValueError("context_selection_invalid")
            count = "all"
            selector = "all"
        if selector:
            _selection(frame, ent, selector)
            if selector in EXTREME_SPATIAL_RELATIONS or selector in {
                "nearest",
                "farthest",
            }:
                if count not in {None, 1}:
                    raise ValueError("context_selection_conflict")
                count = 1
        if count is not None:
            _quantity(turn, ent, count)
            if frame.layout and frame.layout.items.count_mode == "exact":
                if count == "all":
                    raise ValueError("context_layout_member_count_required")
                frame.layout.items.requested_count = count
    for key in ("relation", "direction", "paint", "distance", "basis"):
        if key not in delta:
            continue
        value = delta[key]
        op = _operator(frame, role, key)
        if key == "relation":
            if frame.robot and role == "destination" and op.placement_target:
                old = op.placement_target
                if old.region:
                    raise ValueError("context_change_conflict")
                kind = {"inside": "container_interior", "on": "support_surface"}.get(
                    value, "relative_object"
                )
                op.placement_target = PlacementTarget(
                    kind=kind,
                    reference=op.destination,
                    relation=value,
                    offset=old.offset,
                )
            elif frame.edit and role == "reference" and op.relation:
                op.relation = value
            else:
                raise ValueError("context_change_conflict")
        if key == "direction":
            field = "motion_direction" if frame.robot else "direction"
            if not getattr(op, field, None):
                raise ValueError("context_change_conflict")
            setattr(op, field, value)
        if key == "paint":
            if not frame.edit or "color" not in op.properties:
                raise ValueError("context_change_conflict")
            op.properties["color"] = _color(value)
        if key == "distance":
            field = (
                "placement_offset"
                if role in {"destination", "reference"}
                else "distance_m"
            )
            if field == "distance_m" and not (op.distance_m or op.motion_scale):
                raise ValueError("context_change_conflict")
            evidence = p.origin.fields[role + "." + key]
            _measure(
                turn,
                op,
                field,
                value,
                evidence.quote,
                new_basis=delta.get("basis", "product_default"),
            )
            if field == "distance_m":
                op.motion_scale = None
        if key == "basis":
            landing = op.placement_target if frame.robot else None
            offset = (
                landing.offset if landing else getattr(op, "placement_offset", None)
            )
            if not offset:
                raise ValueError("context_change_conflict")
            offset.basis = "reference_boundary" if value == "product_default" else value
            offset.basis_source = (
                "product_default" if value == "product_default" else "explicit"
            )


def _restore_principal(p, old, role):
    for target, source in (
        (p.grants, old.grants),
        (p.roles, old.roles),
        (p.origin.groups, old.origin.groups),
        (p.depends_on, old.depends_on),
        (p.origin.result_roles, old.origin.result_roles),
        (p.origin.changes, old.origin.changes),
    ):
        target.pop(role, None)
        if role in source:
            target[role] = deepcopy(source[role])
    for target, source in (
        (p.origin.fields, old.origin.fields),
        (p.conditions, old.conditions),
    ):
        for path in list(target):
            if path.startswith(role + "."):
                target.pop(path)
        target.update(
            {k: deepcopy(v) for k, v in source.items() if k.startswith(role + ".")}
        )


def _restore_typed(turn, p, old, role):
    if not old.canonical:
        raise ValueError("context_missing_role_history")
    before = BrainTurn.model_validate(old.canonical)
    a, b = StepFields(turn), StepFields(before)
    dst, src = _entity(a, role), _entity(b, role)
    eid = dst.entity_id
    if eid != src.entity_id or turn.turn_kind != before.turn_kind:
        raise ValueError("context_change_conflict")
    if any(
        _roles(a, r) & {eid}
        for r in ("source", "destination", "reference", "target")
        if r != role
        and r
        in {
            k
            for op in a.operations
            for k in ("source", "destination", "target", "reference")
            if getattr(op, k, None)
        }
    ):
        raise ValueError("context_role_not_unique:" + role)
    a.entities[a.entities.index(dst)] = src
    a.relations[:] = [r for r in a.relations if r.subject != eid] + [
        r for r in b.relations if r.subject == eid
    ]
    for attr in ("implicit_quantities", "held_roles", "focus_complements"):
        values = getattr(turn, attr)
        values[:] = [v for v in values if v != eid] + [
            v for v in getattr(before, attr) if v == eid
        ]
    for dst_map, src_map in (
        (turn.role_exclusions, before.role_exclusions),
        (turn.selection_pools, before.selection_pools),
        (p.bindings, old.bindings),
    ):
        dst_map.pop(eid, None)
        if eid in src_map:
            dst_map[eid] = deepcopy(src_map[eid])
    fields = {
        "destination": ("placement_target",),
        "reference": ("relation", "placement_offset"),
        "target": (
            "direction",
            "motion_direction",
            "distance_m",
            "measurement",
            "motion_scale",
            "properties",
        ),
    }.get(role, ())
    if a.operations and fields:
        oa, ob = _operator(a, role, "undo"), _operator(b, role, "undo")
        if oa.operation_id != ob.operation_id:
            raise ValueError("context_change_conflict")
        for key in fields:
            if hasattr(ob, key):
                setattr(oa, key, getattr(ob, key))


def amend_step(session, p, state, *, base=None):
    """Materialize only listed fields. Call on a private copy. No old U is rerun.

    When a never-started step has no typed representation, defer the patch
    until *its* U has parsed its original instruction. The patch's evidence
    travels with that step even across a restart.
    """
    turn = (
        BrainTurn.model_validate(p.canonical)
        if p.canonical
        else (base.model_copy(deep=True) if base else None)
    )
    for role, delta in list(p.origin.changes.items()):
        if "undo" in delta:

            def history(row):
                return {
                    k: f
                    for k, f in row.origin.fields.items()
                    if k.startswith(role + ".") and k != role + ".undo"
                }

            old = next(
                (
                    row
                    for row in reversed(state.undo.get(p.key, ()))
                    if history(row) != history(p)
                ),
                None,
            )
            if old is None:
                raise ValueError("context_missing_role_history")
            if turn:
                _restore_typed(turn, p, old, role)
            _restore_principal(p, old, role)
        elif turn:
            _amend_role(session, turn, p, role, delta)
            del p.origin.changes[role]
    if not turn:
        return None
    # The complete domain contract, including relationships, units, exclusions
    # and namespaced measurement IDs, remains authoritative after a patch.
    checked = BrainTurn.model_validate(turn.model_dump(mode="json"))
    if base is None:
        p.canonical = checked.model_dump(mode="json")
    # A newly read base is not verified yet. Domain registration persists it
    # only after authority, operations and all dependent roles are checked.
    return checked
