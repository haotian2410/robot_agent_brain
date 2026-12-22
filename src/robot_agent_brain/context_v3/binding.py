"""Step-specific access to authorized instances. No history interpretation."""

from __future__ import annotations

from ..contracts.task_intent import QuantityMode
from ..contracts.turn import BrainTurn
from ..semantics.recovery_frame import StepFields
from .contracts import Pointer

_SCENE_FIELDS = frozenset(
    {
        "basis",
        "create_task_objects",
        "scene_identity",
        "primary_table_available",
        "primary_table_object_id",
        "object_count",
        "objects",
        "catalog_revision",
        "original_snapshot",
        "reference_names",
        "query_names",
        "workspace",
    }
)


def public_input(request):
    """Allow-list the live world separately from the role grants.

    In particular, old turn text cannot affect the prompt *or its grammar*.
    """

    def clean(context):
        out = {k: v for k, v in context.items() if k in _SCENE_FIELDS}
        if isinstance(out.get("original_snapshot"), dict):
            out["original_snapshot"] = clean(out["original_snapshot"])
        return out

    return request.model_copy(update={"task_memory": None, "scene_context": clean(request.scene_context)})


def public_roles(refs):
    return {
        key: ("exclude" if key == "exclude" else "bound" if len(ptr.ids) == 1 else "bound_set")
        for key, ptr in refs.items()
    }


def _roles(frame, requested):
    """Normalize the arity of a semantic role, never the user's words."""
    if frame.robot:
        # Preserve exact local identifiers (including case). A transfer
        # and a grasp may coexist in a single segment, with distinct roles.
        fields = {
            "source": ("source", "target"),
            "target": ("target", "source"),
            "members": ("source", "target"),
            "exclude": ("source", "target"),
            "destination": ("destination_entity",),
            "reference": ("reference", "destination"),
        }
        for field in fields.get(requested, ()):
            ids = {getattr(op, field) for op in frame.operations} - {None}
            if ids:
                return ids
        return set()
    if requested == "members" and frame.layout:
        return frame.subjects_for("member")
    if requested in {"target", "source", "members", "exclude"}:
        return frame.subjects_for("target")
    if requested in {"reference", "destination"}:
        return frame.subjects_for("reference")
    return set()


_PLACEHOLDERS = {"it", "them", "它", "它们", "dialogue_focus"}


def resolve_mechanism_subject(value, kind):
    """Resolve one authorized pronoun before the whole-mechanism type check.

    The regular ownership, scope and instance checks still run afterwards.
    Neither an explicit noun nor an unqualified part is a placeholder.
    """
    from ..semantics.operation_contracts import mechanism_owner

    operations = value.get("operations") or []
    if (len(operations) != 1 or operations[0].get("operation") not in {"open", "close"}
            or operations[0].get("reference") or not mechanism_owner(kind)):
        return value
    target = operations[0].get("target")
    entities = [
        dict(entity, semantic_name=kind, aliases=[])
        if target and entity.get("entity_id") == target and entity.get("semantic_name") in _PLACEHOLDERS
        else entity for entity in value.get("entities") or []
    ]
    return dict(value, entities=entities)


def _robot_endpoints(frame, refs):
    """For one two-ended transfer, target alongside source means receiver.

    Never reinterpret a distinct target operation in a combined segment.
    """
    if frame.robot and set(refs) in ({"source"}, {"target"}, {"reference"}):
        # A transfer may include a prerequisite on its receiver. A single
        # grant can only apply to the explicitly and uniquely typed endpoint.
        transfers = [op for op in frame.operations if op.source and op.destination]
        if len(transfers) == 1:
            transfer, = transfers
            others = [op for op in frame.operations if op is not transfer]
            ptr, = refs.values()
            nouns = {ent.entity_id: ent.semantic_name for ent in frame.entities}
            receiver = nouns.get(transfer.destination)
            source = nouns.get(transfer.source)
            if (source and receiver and source not in _PLACEHOLDERS and source != receiver
                    and len(ptr.ids) == 1 and ptr.kinds == (receiver,)
                    and all(op.task_type == "open" and op.target == transfer.destination for op in others)
                    and not frame.relations):
                return {"destination": ptr}
    if (frame.robot and set(refs) == {"source", "target"} and len(frame.operations) == 1):
        op = frame.operations[0]
        if (op.source and op.destination and not op.target
                and op.source != op.destination
                and not set(refs["source"].ids).intersection(refs["target"].ids)):
            return {"source": refs["source"], "destination": refs["target"]}
    return refs


def resolve_placeholders(turn, refs, *, role_names=None):
    if not turn.task_intent or turn.status != "accepted":
        return turn
    frame = StepFields(turn)
    refs = _robot_endpoints(frame, refs)
    for ent in frame.entities:
        if ent.semantic_name not in _PLACEHOLDERS:
            continue
        matches = [
            ptr for role, ptr in refs.items() if role != "exclude" and ent.entity_id in _roles(frame, role)
        ]
        replacements = [
            name for role, name in (role_names or {}).items() if ent.entity_id in _roles(frame, role)
        ]
        if replacements:
            if matches or len(replacements) != 1:
                raise ValueError("dialogue_reference_ambiguous")
            # The user supplied the missing noun. Its catalog resolution and
            # selector checks still run before a binding can be established.
            ent.semantic_name = replacements[0]
            ent.aliases = []
            ent.dialogue_ref = ent.dialogue_ref_set = False
            continue
        if not matches and "exclude" in refs and ent.entity_id in turn.focus_complements:
            # The excluded instance can supply the noun of "the other one".
            # It is never a positive binding for that noun.
            matches = [refs["exclude"]]
        if len(matches) != 1:
            raise ValueError("dialogue_reference_missing")
        (ptr,) = matches
        # Substitute the name only for a role which U left as a pronoun.
        # The authority to bind remains with the checked local pointer.
        if len(set(ptr.kinds)) != 1:
            # A confirmed mixed set has no single asset name. Use the
            # existing ID-only selector for an unfiltered whole-set request.
            # authorize() will still validate scene ownership and membership.
            if (not ptr.ids or len(ptr.kinds) != len(ptr.ids)
                    or not (ent.all_available or ent.quantity_mode == QuantityMode.ALL)
                    or ent.color or ent.tags or ent.category_only or ent.scene_object_ids
                    or ent.exclude_scene_object_ids or ent.entity_id not in _roles(frame, "source")
                    or any(r.subject == ent.entity_id and r.scope == "selection" for r in frame.relations)):
                raise ValueError("dialogue_reference_ambiguous")
            ent.scene_object_ids = list(ptr.ids)
            ent.semantic_name = ""
        else:
            ent.semantic_name = ptr.kinds[0]
        ent.aliases = []
        ent.dialogue_ref = ent.dialogue_ref_set = False
    return turn


def _partition(frame, ids, ptr):
    chosen = [e for e in frame.entities if e.entity_id in ids]
    if not chosen:
        raise ValueError("context_reference_role_missing")
    if len(chosen) == 1:
        return [(chosen[0], ptr.ids)]
    groups = {}
    for oid, name in zip(ptr.ids, ptr.kinds):
        group = [e.entity_id for e in chosen if e.semantic_name == name]
        if len(group) != 1:
            raise ValueError("dialogue_reference_ambiguous")
        groups.setdefault(group[0], []).append(oid)
    return [(e, groups[e.entity_id]) for e in chosen if e.entity_id in groups]


def _check_rank(frame, entity, selected, scene, grounder):
    """Pinning an ID before a comparison would make that ID win by default.

    Compare against the unpinned set first. Do not use a different winner
    to silently repair a contradictory reference.
    """
    from ..contracts.spatial import EXTREME_SPATIAL_RELATIONS
    from ..grounding.semantic_entity_selector import SemanticEntitySelector

    if not any(
        r.scope == "selection"
        and r.subject == entity.entity_id
        and r.relation in EXTREME_SPATIAL_RELATIONS | {"nearest", "farthest"}
        for r in frame.relations
    ):
        return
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
    operands = [
        e if e is not entity else e.model_copy(update={"scene_object_ids": []}) for e in frame.entities
    ]
    winners = selector.select(entity.entity_id, operands, frame.relations, scene)
    if set(selected) != {o.object_id_in_scene for o in winners}:
        raise ValueError("context_reference_conflict")


def _exclude(entity, selected, scene, grounder):
    """Reject a no-op subtraction from an unrelated class of objects."""
    from ..grounding.semantic_entity_selector import discover_candidates

    if set(entity.scene_object_ids).intersection(selected):
        raise ValueError("context_exclusion_conflict")
    base = entity.model_copy(
        update={"color": None, "tags": [], "scene_object_ids": [], "exclude_scene_object_ids": []}
    )
    pool = discover_candidates(
        base,
        scene,
        getattr(grounder, "category_aliases", None),
        assets=getattr(grounder, "assets", None),
        aliases=getattr(grounder, "aliases", None),
        strict_category=True,
    )
    excluded = set(selected).intersection(o.object_id_in_scene for o in pool)
    if not excluded:
        raise ValueError("dialogue_reference_missing")
    entity.exclude_scene_object_ids = sorted(excluded.union(entity.exclude_scene_object_ids))


def authorize(turn, resolved: dict[str, Pointer], scene, *, original=False, grounder=None,
              scoped=False, primary_table_id=None):
    """Use exact membership. Grounding still checks descriptions and filters."""
    if turn.status != "accepted":
        return turn
    if turn.focus_complements and "exclude" not in resolved:
        raise ValueError("dialogue_reference_missing")
    if not resolved:
        if turn.selection_pools:
            raise ValueError("context_reference_role_missing")
        return turn
    if scene is None or original:
        raise ValueError("context_reference_stale")
    turn = turn.model_copy(deep=True)
    frame = StepFields(turn)
    if scoped:
        resolved = _robot_endpoints(frame, resolved)
    created = {op.target for op in frame.operations if frame.edit and op.operation == "add"}
    created.update(
        op.replacement_entity for op in frame.operations if frame.edit and op.operation == "replace"
    )
    if frame.layout and frame.layout.operation == "create":
        raise ValueError("context_layout_must_rearrange")
    if (scoped and frame.edit and set(resolved) == {"source", "target"}
            and len(frame.operations) == 1 and frame.operations[0].operation == "move_relative"):
        # A transfer uses source/target as a pair. In U-Edit the same
        # endpoints are called target/reference. Never bind both to target.
        op = frame.operations[0]
        mover, landmark = resolved["source"], resolved["target"]
        nouns = {e.entity_id: e.semantic_name for e in frame.entities}
        if (op.reference and mover.kinds == (nouns.get(op.target),)
                and landmark.kinds == (nouns.get(op.reference),)
                and not set(mover.ids).intersection(landmark.ids)):
            resolved = {"target": mover, "reference": landmark}
    if scoped and frame.edit and set(resolved) == {"target"} and frame.operations:
        # C+D assigns a generic target before U has declared the operation.
        # For pure creation, the only possible pre-existing participant is
        # the placement anchor. Require an exact, unambiguous role match.
        ptr = resolved["target"]
        nouns = {e.entity_id: e.semantic_name for e in frame.entities}
        if (len(ptr.ids) == len(ptr.kinds) == 1 and all(
            op.operation == "add" and op.reference in nouns and op.reference not in created
            and nouns[op.reference] == ptr.kinds[0] and nouns.get(op.target) != ptr.kinds[0]
            for op in frame.operations
        )):
            resolved = {"reference": ptr}
    ranked = []
    if scoped and not frame.layout:
        # Make explicit singleton anchors available even when the comparative
        # operand occurs first on the wire. This is a private copy. All grants
        # are still checked below before any binding can escape this method.
        for role, ptr in resolved.items():
            if role == "exclude" or len(ptr.ids) != 1:
                continue
            slots = _roles(frame, role)
            if len(slots) != 1:
                continue
            for entity in frame.entities:
                if entity.entity_id not in slots:
                    continue
                if entity.scene_object_ids and entity.scene_object_ids != list(ptr.ids):
                    raise ValueError("context_reference_conflict")
                entity.scene_object_ids = list(ptr.ids)
    known = {o.object_id_in_scene for o in scene.objects}
    for role, ptr in resolved.items():
        if (
            ptr.scene_id != scene.scene_id
            or not ptr.ids
            or len(set(ptr.ids)) != len(ptr.ids)
            or len(ptr.ids) != len(ptr.kinds)
            or not set(ptr.ids) <= known
        ):
            raise ValueError("context_reference_stale")
        slots = _roles(frame, role)
        if role == "exclude" and turn.focus_complements:
            if not set(turn.focus_complements) <= slots:
                raise ValueError("context_exclusion_conflict")
            slots = set(turn.focus_complements)
        if slots & created:
            raise ValueError("context_creation_target_invalid")
        # A placement can cite the environment directly. The table literal
        # has no entity slot. A pointer to some *other* surface (or to more
        # than one surface) must never turn into an implicit table binding.
        if scoped and frame.layout and role in {"reference", "destination"} and not slots:
            # Layout keeps the landmark on its region, outside the list
            # of movable entities. Verify it using the layout resolver's
            # lookup contract, never by selecting a member with that name.
            from ..grounding.scene_reference_resolver import SceneReferenceResolver

            region = frame.layout.region
            selector = region.anchor_ref or region.surface_ref
            if selector == "table":
                oid = primary_table_id
            else:
                resolver = SceneReferenceResolver(
                    getattr(grounder, "scene_reference_catalog", None),
                    assets=getattr(grounder, "assets", None),
                    aliases=getattr(grounder, "aliases", None),
                    table_metadata_ref=getattr(grounder, "table_metadata_ref", None),
                )
                oid = resolver.resolve(selector, scene=scene).object_id
            if oid is None or tuple(ptr.ids) != (oid,):
                raise ValueError("context_reference_conflict")
            continue
        if (
            scoped and frame.edit and role in {"reference", "destination"}
            and slots == {"table"}
            and not any(e.entity_id == "table" for e in frame.entities)
            and any(op.reference == "table" for op in frame.operations)
        ):
            if primary_table_id is None or tuple(ptr.ids) != (primary_table_id,):
                raise ValueError("context_reference_conflict")
            continue
        if (scoped and frame.edit and role in {"reference", "destination"}
                and len(ptr.ids) == 1 and len(slots) > 1):
            # U-Edit declares a separate inline landmark per operation.
            # Multiple placements can share one confirmed anchor. Reuse
            # only a consistent singleton; all selector checks still run.
            anchors = [e for e in frame.entities if e.entity_id in slots]
            if len(anchors) != len(slots) or any(e.semantic_name != ptr.kinds[0] for e in anchors):
                raise ValueError("context_reference_conflict")
            matches = [(e, ptr.ids) for e in anchors]
        else:
            matches = _partition(frame, slots, ptr)
        if frame.layout and role == "members":
            if frame.layout.operation != "rearrange":
                raise ValueError("context_layout_must_rearrange")
            if (
                len(matches) != len(frame.entities)
                or frame.layout.items.requested_count != len(ptr.ids)
                or any(entity.count != len(group) for entity, group in matches)
            ):
                raise ValueError("context_reference_count_conflict")
        if role == "exclude" and set(turn.focus_complements) - {e.entity_id for e, _ in matches}:
            raise ValueError("context_exclusion_conflict")
        for entity, selected in matches:
            if role == "exclude":
                _exclude(entity, selected, scene, grounder)
                continue
            if scoped and not frame.layout:
                from .manifest.members import select
                selected=select(turn,frame,entity,selected,scene,grounder)
            elif entity.scene_object_ids and set(entity.scene_object_ids) != set(selected):
                raise ValueError("context_reference_conflict")
            if entity.count > 1 and entity.count != len(selected) and not (
                    scoped and entity.quantity_mode == QuantityMode.CANDIDATE_POOL):
                raise ValueError("context_reference_count_conflict")
            if set(selected) & set(entity.exclude_scene_object_ids):
                raise ValueError("context_exclusion_conflict")
            if len(selected) > 1 and role in {"destination", "reference"}:
                raise ValueError("dialogue_reference_ambiguous")
            if (
                frame.robot
                and ptr.hand is not None
                and any(
                    (op.source or op.target) == entity.entity_id
                    or op.task_type == "pour_water"
                    and op.destination == entity.entity_id
                    for op in frame.operations
                )
            ):
                # A grounded, possibly persisted turn must still require a
                # confirmed grip when U described this role by name alone.
                if entity.entity_id not in turn.held_roles:
                    turn.held_roles.append(entity.entity_id)
                if entity.entity_id in turn.implicit_quantities:
                    entity.all_available = False
                    entity.quantity_mode = QuantityMode.SINGLE
            ranked.append((entity, selected, scoped and len(ptr.ids) > 1))
            entity.scene_object_ids = list(selected)
            entity.dialogue_ref = entity.dialogue_ref_set = False
    if not turn.selection_pools.keys() <= {e.entity_id for e, _, _ in ranked}:
        raise ValueError("context_reference_role_missing")
    if scoped and "reference" in resolved and any(
            resolved.get(k) == resolved["reference"] for k in ("target", "source")):
        def bound_ids(role):
            slots = _roles(frame, role)
            return {n for e, ids, _ in ranked if e.entity_id in slots for n in ids}

        targets, anchors = bound_ids("target") | bound_ids("source"), bound_ids("reference")
        if not targets or not anchors or targets & anchors:
            raise ValueError("context_reference_role_conflict")
    # Resolve comparison anchors before checking any rank. The order of the
    # keys in the model's references object cannot affect the result.
    for entity, selected, scoped_group in ranked:
        # A set defines the authorised comparison domain. A singleton
        # resolves an identity, it cannot win a fresh comparison by default.
        if not scoped_group:
            _check_rank(frame, entity, selected, scene, grounder)
        if len(selected) > 1 and (not scoped or entity.dialogue_ref_set):
            entity.all_available = True
            entity.quantity_mode = QuantityMode.ALL
    turn.focus_complements = []
    return BrainTurn.model_validate(turn.model_dump(mode="json"))
