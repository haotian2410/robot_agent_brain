"""Authorized scope is an upper bound. Rank only within it, then verify cardinality."""

from __future__ import annotations

from ...contracts.spatial import EXTREME_SPATIAL_RELATIONS
from ...contracts.task_intent import QuantityMode
from ...grounding.semantic_entity_selector import (
    SemanticEntitySelector,
    discover_candidates,
)
from ...semantics.recovery_frame import StepFields
from ..binding import _roles
from ..contracts import RoleSet


def group(turn, entity):
    if turn.arrangement_spec:
        return RoleSet(
            mode="layout", requested_count=turn.arrangement_spec.items.requested_count
        )
    if entity.quantity_mode == QuantityMode.CANDIDATE_POOL:
        return RoleSet(mode="candidate")
    if entity.all_available:
        return RoleSet(mode="all")
    if entity.count > 1:
        return RoleSet(mode="exact", requested_count=entity.count)
    return (
        RoleSet()
        if entity.entity_id in turn.implicit_quantities
        else RoleSet(mode="one", requested_count=1)
    )


def select(turn, frame, entity, ids, scene, grounder):
    """Never use an ID order as an implicit tie-breaker, including for N=1."""
    scope = group(turn, entity)
    if not ids or len(set(ids)) != len(ids):
        raise ValueError("context_reference_conflict")
    # Validate the original grant, including on a re-read where
    # scene_object_ids contains only the previously selected subset.
    declared = turn.selection_pools.get(entity.entity_id)
    if declared is not None and declared != len(ids):
        raise ValueError("context_reference_count_conflict")
    available = len(ids)
    if entity.scene_object_ids:
        if not set(entity.scene_object_ids) <= set(ids):
            raise ValueError("context_reference_conflict")
        ids = list(entity.scene_object_ids)
    base = entity.model_copy(update={"scene_object_ids": []})
    if (
        base.semantic_name
        or base.category_only
        or base.aliases
        or base.color
        or base.tags
    ):
        pool = discover_candidates(
            base,
            scene,
            getattr(grounder, "category_aliases", None),
            aliases=getattr(grounder, "aliases", None),
            assets=getattr(grounder, "assets", None),
            strict_category=True,
        )
        allowed = {o.object_id_in_scene for o in pool}
        ids = [n for n in ids if n in allowed]
    ids = [n for n in ids if n not in entity.exclude_scene_object_ids]
    if not ids:
        raise ValueError("context_reference_conflict")
    # A rank on the referenced set is a restriction, not an ordering
    # instruction. A finite top-k that would silently consume the whole
    # supplied pool provides no such restriction. Never rewrite k to 1.
    if (
        scope.mode == "exact"
        and scope.requested_count == available
        and any(
            r.scope == "selection"
            and r.subject == entity.entity_id
            and r.relation in EXTREME_SPATIAL_RELATIONS | {"nearest", "farthest"}
            for r in frame.relations
        )
    ):
        raise ValueError("dialogue_reference_ambiguous")
    if any(
        r.scope == "selection" and r.subject == entity.entity_id
        for r in frame.relations
    ):
        if grounder is None:
            raise ValueError("context_reference_conflict")
        selector = SemanticEntitySelector(
            grounder.relations,
            assets=grounder.assets,
            aliases=grounder.aliases,
            category_aliases=grounder.category_aliases,
            scene_reference_catalog=grounder.scene_reference_catalog,
            table_metadata_ref=grounder.table_metadata_ref,
        )
        winners = selector.select(
            entity.entity_id,
            [base if x is entity else x for x in frame.entities],
            frame.relations,
            scene,
            bindings_override={entity.entity_id: ids},
            strict_category=True,
        )
        permitted = set(ids)
        ids = [o.object_id_in_scene for o in winners]
        if not set(ids) <= permitted or not ids:
            raise ValueError("context_reference_conflict")
    required = scope.requested_count
    if scope.mode in {"candidate", "unspecified"} and not entity.dialogue_ref_set:
        required = 1
    if required is not None and len(ids) != required:
        raise ValueError(
            "dialogue_reference_ambiguous"
            if len(ids) > required
            else "context_reference_count_conflict"
        )
    return ids


def check_cardinality(turn, grounded):
    """Last check before concrete task expansion and before any skill planning."""
    by_key = {e.entity_id: e for e in grounded.entities}
    for e in turn.task_intent.entities:
        if e.entity_id not in by_key:
            raise ValueError("context_reference_role_missing")
        actual = by_key[e.entity_id].scene_object_ids
        scope = group(turn, e)
        if not actual or len(actual) != len(set(actual)):
            raise ValueError("context_reference_count_conflict")
        if scope.requested_count is not None and len(actual) != scope.requested_count:
            raise ValueError("context_reference_count_conflict")
        if e.scene_object_ids and not set(actual) <= set(e.scene_object_ids):
            raise ValueError("context_reference_conflict")
        if set(actual) & set(e.exclude_scene_object_ids):
            raise ValueError("context_exclusion_conflict")


def record_groups(p, turn):
    frame = StepFields(turn)
    roles = (
        ("members",)
        if frame.layout
        else ("target", "reference")
        if not frame.robot
        else tuple(
            k
            for k in ("source", "target", "destination", "reference")
            if any(getattr(o, k, None) for o in frame.operations)
        )
    )
    for role in roles:
        match = _roles(frame, role)
        selected = [e for e in frame.entities if e.entity_id in match]
        if not selected:
            continue
        if frame.layout:
            value = group(turn, selected[0])
        elif len(selected) == 1:
            value = group(turn, selected[0])
            value.declared_pool_size = turn.selection_pools.get(selected[0].entity_id)
        else:
            groups = [group(turn, e) for e in selected]
            value = (
                RoleSet(mode="all")
                if any(x.mode == "all" for x in groups)
                else RoleSet(
                    mode="exact",
                    requested_count=sum(g.requested_count or 1 for g in groups),
                )
            )
        prior = p.origin.groups.get(role)
        if prior:
            value.candidate_ids = list(prior.candidate_ids)
        grant = p.grants.get(role)
        if grant and len(grant.ids) > 1:
            value.candidate_ids = list(grant.ids)
        value.selected_ids = list(
            dict.fromkeys(n for e in selected for n in p.bindings.get(e.entity_id, ()))
        )
        value.excluded_ids = list(
            dict.fromkeys(
                [
                    *(prior.excluded_ids if prior else ()),
                    *(
                        n
                        for e in selected
                        for n in getattr(e, "exclude_scene_object_ids", ())
                    ),
                ]
            )
        )
        p.origin.groups[role] = value
