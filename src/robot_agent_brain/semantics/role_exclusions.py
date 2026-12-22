"""Resolve a role’s declared subtractions once, on the snapshot it will actually use."""
from __future__ import annotations

from ..asset_name_normalization import asset_name_for_object


def _excluded_instances(turn, entities, entity, filters, scene, *, assets, aliases, category_aliases):
    """Resolve all negative filters over the *same* positive selection.

    Use the normal selector (including support/anchor and colour filters).
    A tie is an unresolved choice, never permission to omit every tied ID.
    """
    from ..contracts.spatial import ResolvedSelectionRelation
    from ..contracts.turn import ExcludedColor
    from ..grounding.semantic_entity_selector import SemanticEntitySelector
    from ..scene.colors import ColorEvidenceResolver, ColorResolver
    from ..scene.component_access import SceneIndex
    scope = (turn.task_intent.spatial_relations if turn.task_intent else
             (turn.scene_query or turn.scene_edit).relations)
    if entity.dialogue_ref or entity.dialogue_ref_set or entity.scene_object_ids:
        raise ValueError("grounding_binding_conflict: exclusion requires an explicit pool")
    selector = SemanticEntitySelector(aliases=aliases, category_aliases=category_aliases, assets=assets)
    pool = selector.select(entity.entity_id, entities, scope, scene, strict_category=True)
    omitted = set()
    for rank in filters:
        if isinstance(rank, ExcludedColor):
            # This is the set difference "except the <colour> ones". As
            # in positive selection, overrides precede library colours. A
            # missing referent must never turn into an unrestricted edit.
            ColorResolver.resolve(rank.cl)
            evidence, index = ColorEvidenceResolver(assets), SceneIndex(scene)
            found = {o.object_id_in_scene for o in pool if evidence.matches(rank.cl, o, index)}
            if not found:
                raise ValueError("grounding_missing: excluded colour on " + entity.entity_id)
            omitted.update(found)
            continue
        if rank.pool is not None and len(pool) != rank.pool:
            raise ValueError("grounding_candidate_count_mismatch: " + entity.entity_id)
        rel = ResolvedSelectionRelation(relation=rank.rl, reference_object_id=None)
        selected = selector.relations.resolve(pool, [rel], scene, entity.entity_id)
        if not selected:
            raise ValueError("grounding_missing: " + entity.entity_id)
        if len(selected) > 1:
            choices = [o.object_id_in_scene for o in selected]
            raise ValueError(f"grounding_ambiguous: entity={entity.entity_id} candidates={choices} reason=exclusion_tie")
        omitted.add(selected[0].object_id_in_scene)
    return omitted


def _named_omissions(turn, catalog, scene, assets, aliases, groups):
    """Index only explicitly subtracted kinds. Positional/colour filters need no lexical pass."""
    tokens = {t for terms in turn.role_exclusions.values() for t in terms if isinstance(t, str)}
    if not tokens:
        return {}
    if catalog is None:
        raise ValueError("exclusion_requires_scene")
    from ..scene.component_access import SceneIndex
    # Strings have already been authorised by the role's U vocabulary or
    # the post-U language binder. Only translate canonical names to IDs here.
    choices, names = groups or {}, {a.name for a in catalog.models}
    index, ids = SceneIndex(scene), {}
    for obj in index.semantic_objects():
        if index.metadata_type(obj.object_id_in_scene) != "robot":
            name = asset_name_for_object(obj, index, assets, aliases)
            ids.setdefault(name, set()).add(obj.object_id_in_scene)
    result = {}
    for token in tokens:
        matches = choices.get(token.strip().casefold(), ())
        if not matches and (token in names or (not turn.scene_query and token in ids)):
            matches = (token,)
        if not matches:
            raise ValueError("exclusion_asset_unknown: " + token)
        result[token] = {oid for name in matches for oid in ids.get(name, ())}
    return result


def bind_omissions(turn, entities, catalog, scene, *, assets=None, aliases=None, category_aliases=None, groups=None):
    """Map the negative nouns on each role to instance IDs in this snapshot.

    Query/edit U choose from published names. Robot U's quoted nouns have
    already been resolved together with its positive names after U.
    This never reorders operations, changes their roles or synthesizes IDs.
    """
    if not turn.role_exclusions:
        return entities
    if scene is None:
        raise ValueError("exclusion_requires_scene")
    if turn.scene_edit:
        created = {op.target for op in turn.scene_edit.operations if op.operation == "add"}
        created.update(op.replacement_entity for op in turn.scene_edit.operations if op.operation == "replace")
        if created.intersection(turn.role_exclusions):
            raise ValueError("grounding_binding_conflict: exclusion requires an existing target")
    by_kind = _named_omissions(turn, catalog, scene, assets, aliases, groups)
    result = []
    for ent in entities:
        omitted = set(ent.exclude_scene_object_ids)
        filters = []
        for token in turn.role_exclusions.get(ent.entity_id, []):
            if isinstance(token, str):
                omitted.update(by_kind[token])
            else:
                filters.append(token)
        if filters:
            omitted.update(_excluded_instances(turn, entities, ent, filters, scene, assets=assets,
                                               aliases=aliases, category_aliases=category_aliases))
        if omitted & set(ent.scene_object_ids):
            raise ValueError("grounding_binding_conflict: excluded instance")
        result.append(ent.model_copy(update={"exclude_scene_object_ids": sorted(omitted)}))
    return result
