"""Shared selection using Scene Semantic, never display or resource names."""
from ..contracts.scene import SceneConfig
from ..contracts.spatial import EXTREME_SPATIAL_RELATIONS, ResolvedSelectionRelation
from ..contracts.task_intent import QuantityMode, TaskEntity
from ..scene.component_access import SceneIndex
from .scene_relation_resolver import SceneRelationResolver
from ..asset_name_normalization import asset_name_for_object, canonical_name, names_existing_asset

# A single extremum/nearest phrase describes the result cardinality, not the
# size of the candidate pool.
SELECTION_RELATIONS = EXTREME_SPATIAL_RELATIONS | {"nearest", "farthest", "near"}


class GroundingAmbiguous(ValueError):
    """Carry the unresolved role and the witnesses, including nested references."""

    def __init__(self, entity, candidates, *, reason="multiple_candidates"):
        self.entity, self.candidates, self.reason = entity, candidates, reason
        super().__init__(f"grounding_ambiguous: entity={entity.entity_id} candidates="
                         f"{[o.object_id_in_scene for o in candidates]} reason={reason}")


def has_selection_relation(relations, identifier):
    return any(relation.scope == "selection" and relation.subject == identifier
               and relation.relation.value in SELECTION_RELATIONS for relation in relations)


def without_colour(entity: TaskEntity) -> TaskEntity:
    # Colour words inside ``tags`` are already split out before scoring, so
    # clearing the field is the whole relaxation.
    return entity.model_copy(update={"color": None})


def discover_candidates(entity, scene: SceneConfig, category_aliases=None, *, aliases=None, assets=None,
                        strict_category=False, query_members=False):
    names = {key.strip().casefold(): value.strip().casefold() for key, value in (aliases or {}).items()}
    def canonicalize_name(value):
        normalized = canonical_name(value, names)
        return names.get(normalized, normalized)
    categories = {key.strip().casefold(): value.strip().casefold() for key, value in (category_aliases or {}).items()}
    def category(value):
        value = value.strip().casefold()
        return categories.get(value, value)
    index = SceneIndex(scene)
    all_available = [obj for obj in index.semantic_objects()
                     if obj.object_id_in_scene not in entity.exclude_scene_object_ids]
    available = [obj for obj in all_available
                 if category(index.semantic(obj.object_id_in_scene).category) == category(entity.category)]
    if not any((entity.semantic_name, entity.tags, entity.aliases, entity.color)) and not entity.category_only:
        # A live edit can point at instances ("把7放到13里") without describing
        # them. Nothing below can match an empty description, so honour the ids
        # and let bind() reject the ones absent from (or excluded from) the scene.
        requested = set(entity.scene_object_ids)
        if requested:
            # The id alone is trusted, but the slug the parser used for it is a
            # name too: refuse ids that point somewhere else by that evidence.
            ident = canonicalize_name(entity.entity_id)
            same_name = {obj.object_id_in_scene for obj in all_available
                         if ident and canonicalize_name(
                             asset_name_for_object(obj, index, assets, names)) == ident}
            if same_name and not requested <= same_name:
                return []
            return [obj for obj in all_available if obj.object_id_in_scene in requested]
    def resolve_asset(obj):
        if assets is None or index.metadata_ref(obj.object_id_in_scene) is None:
            return None
        kind = index.metadata_type(obj.object_id_in_scene)
        ref = index.metadata_ref(obj.object_id_in_scene)
        try:
            return assets.resolve(ref, kind) if kind else assets.resolve(ref)
        except (ValueError, AttributeError, LookupError):
            return None

    # Imported scenes often use the protocol-level category "graspable".
    # A category-only request must still see the catalog's fruit/container
    # classification. Never override an explicit, non-generic scene category.
    def category_members():
        for obj in all_available:
            scene_category = category(index.semantic(obj.object_id_in_scene).category)
            if scene_category == category(entity.category):
                yield obj
            elif scene_category in {"object", "graspable", "placement"}:
                asset = resolve_asset(obj)
                asset_category = getattr(asset, "category", None)
                if asset_category and category(asset_category) == category(entity.category):
                    yield obj

    if entity.category_only and strict_category:
        def effective_category(obj):
            asset = resolve_asset(obj)
            return category(getattr(asset, "category", None) or index.semantic(obj.object_id_in_scene).category)
        available = [obj for obj in all_available if effective_category(obj) == category(entity.category)]
    elif entity.category_only and assets is not None:
        available = list(category_members())

    def paintable(value):
        from ..scene.colors import ColorResolver
        try:
            ColorResolver.resolve(value)
        except ValueError:
            return False
        return True

    def features(candidates, ignore_colour=False, *, matched_name=""):
        from ..scene.colors import ColorEvidenceResolver, PALETTE, color_name
        from ..scene.asset_features import tag_overlap_score
        requested = ([entity.color] if entity.color else []) + [tag for tag in entity.tags if color_name(tag) in PALETTE]
        # A word the paint system cannot express is not a colour constraint at all.
        # Only a name that can be painted enters the evidence check, so 彩色 never
        # turns into a mismatch against the apples that did declare a colour.
        colors = [] if ignore_colour else [value for value in requested if paintable(value)]
        # A canonical object-name synonym is not a material/style constraint.
        # Keep genuine features strict (e.g. woven/red), while avoiding a second
        # exact tag match that rejects ToyPanda for the noun "熊猫玩具".
        other_tags = [tag for tag in entity.tags if color_name(tag) not in PALETTE
                      and canonicalize_name(tag) != canonicalize_name(entity.semantic_name)
                      and not names_existing_asset(tag, matched_name)]
        evidence = ColorEvidenceResolver(assets)
        kept = []
        saw_color_evidence = saw_tag_evidence = attempted_tags = False
        for obj in candidates:
            # Unknown evidence never counts as a match, but it must not veto the
            # siblings that did declare one: a recolored object sitting next to
            # two untouched ones used to abort the entire selection.
            color_matches = [evidence.matches(value, obj, index) for value in colors]
            saw_color_evidence = saw_color_evidence or any(value is not None for value in color_matches)
            if not all(color_matches):
                continue
            score = 0
            if other_tags:
                attempted_tags = True
                asset = resolve_asset(obj)
                if asset is None:
                    continue
                saw_tag_evidence = True
                score = tag_overlap_score(asset, other_tags)
                if score == 0:
                    continue
            kept.append((obj, score))
        if not kept:
            # Nobody in the pool declared a colour, so the colour word carries no
            # information here: the paint of a texture is not something this system
            # can measure.  Match the subject instead of refusing the turn -- an
            # untouched 红苹果 request is answered by 「哪个苹果?」, never by an error.
            if candidates and colors and not saw_color_evidence and not (entity.category_only and strict_category):
                return features(candidates, ignore_colour=True, matched_name=matched_name)
            if attempted_tags and not saw_tag_evidence:
                raise ValueError("grounding_evidence_missing: tags")
            return []
        # A synonym tag such as "杯子" is shared by every mug, so overlap alone
        # cannot separate them. Only the distinguishing tags raise one asset
        # above the rest; keeping the best score avoids a false ambiguity.
        best = max(score for _, score in kept)
        return [obj for obj, score in kept if score == best]
    # Only a read-only inventory request can use the generic object type.
    # Keep relation anchors and all edit/robot bindings on the normal path.
    if (query_members and category(entity.category) == "object"
            and canonicalize_name(entity.semantic_name) in {"object", ""}
            and not (entity.dialogue_ref or entity.dialogue_ref_set or entity.aliases
                     or entity.scene_object_ids or entity.view_index is not None)
            and not any(canonicalize_name(asset_name_for_object(obj, index, assets, names))
                        == "object" for obj in all_available)):
        return features([obj for obj in all_available
                         if index.metadata_type(obj.object_id_in_scene) != "robot"
                         and index.semantic(obj.object_id_in_scene).category not in {
                             "surface", "robot", "end_effector", "sensor", "support"}])
    if entity.category_only:
        return features(available)
    def by_tags(pool):
        """Tag-overlap matching, the prompt's primary signal, best score wins."""
        from ..scene.asset_features import tag_overlap_score
        if not entity.tags or assets is None:
            return []
        scored = []
        for obj in pool:
            asset = resolve_asset(obj)
            if asset is None:
                continue
            score = tag_overlap_score(asset, entity.tags)
            if score > 0:
                scored.append((obj, score))
        if not scored:
            return []
        max_score = max(s for _, s in scored)
        return [obj for obj, s in scored if s == max_score]

    name = canonicalize_name(entity.semantic_name)

    # Tag-based matching path: when semantic_name is empty but tags are present
    if not name and entity.tags and not entity.aliases:
        return features(by_tags(category_members()))

    # Scene v1 assets may use a broad protocol category such as ``object``
    # while the task parser uses a useful lexical category such as ``fruit``.
    # An explicit semantic name is stronger evidence than that optional hint;
    # resolve it first and only use category to narrow a real match.
    named = [obj for obj in all_available
             if (getattr(assets, "typed_namespaces", False)
                 or category(index.semantic(obj.object_id_in_scene).category) in {"object", "graspable", "placement"})
             and canonicalize_name(asset_name_for_object(obj, index, assets, names)) == name]
    exact = [obj for obj in available if canonicalize_name(asset_name_for_object(obj, index, assets, names)) == name]
    # Imported Scene v1 objects use broad categories while newly added objects
    # use lexical ones. Both are the same named candidates; adding one must not
    # make the imported instances disappear from counts or nearest/farthest.
    exact_ids = {obj.object_id_in_scene for obj in exact}
    exact += [obj for obj in named if obj.object_id_in_scene not in exact_ids]
    if exact:
        return features(exact, matched_name=name)
    requested_names = {canonicalize_name(alias) for alias in entity.aliases} | {name}
    named = [obj for obj in all_available
             if (getattr(assets, "typed_namespaces", False)
                 or category(index.semantic(obj.object_id_in_scene).category) in {"object", "graspable", "placement"})
             and canonicalize_name(asset_name_for_object(obj, index, assets, names)) in requested_names]
    matched = [obj for obj in available if canonicalize_name(asset_name_for_object(obj, index, assets, names)) in requested_names]
    matched_ids = {obj.object_id_in_scene for obj in matched}
    by_name = features(matched + [obj for obj in named if obj.object_id_in_scene not in matched_ids])
    if by_name:
        return by_name
    # The slug the parser used can still miss the scene: 「绿色苹果」 arrives as
    # ``green_apple`` while every instance carries ``apple``.  Tags widen what
    # the name gate could not reach, then still obey the colour/tag filters.
    # A generic Scene category also occurs on imported named objects. For
    # these new fallback candidates require an actual OLS noun tag, so a
    # shared colour or style alone cannot substitute another model.
    if not entity.tags:
        return []
    available_ids = {obj.object_id_in_scene for obj in available}
    noun_tags = {tag.strip().casefold() for tag in entity.tags
                 if canonicalize_name(tag) in requested_names}
    pool = [obj for obj in category_members()
            if obj.object_id_in_scene in available_ids
            or noun_tags.intersection(getattr(resolve_asset(obj), "tags", ()))]
    return features(by_tags(pool))


class SemanticEntitySelector:
    def __init__(self, relation_resolver=None, *, aliases=None, category_aliases=None, assets=None,
                 scene_reference_catalog=None, table_metadata_ref=None):
        self.assets = assets
        self.relations = relation_resolver or SceneRelationResolver(assets)
        self.aliases = aliases or {}
        self.category_aliases = category_aliases or {}
        from .scene_reference_resolver import SceneReferenceResolver
        self.reference_resolver = SceneReferenceResolver(scene_reference_catalog,
                                                         table_metadata_ref=table_metadata_ref,
                                                         assets=assets, aliases=self.aliases)

    def select(self, entity_id, entities, relations, scene, *, bindings_override=None, resolved_relations=None,
               allow_description_fallback=False, strict_category=False, query_members=False):
        overrides = bindings_override or {}
        by_entity = {entity.entity_id: entity for entity in entities}
        by_object = {obj.object_id_in_scene: obj for obj in scene.objects}
        resolved, visiting = {}, set()
        def relax_colour(entity):
            """Re-select without the colour term, but only where it cannot pick arbitrarily.

            「红色的苹果」 in a scene where no apple is red must not become an arbitrary
            apple: either the sentence already pins one down with an extremum/near
            relation, or the colourless pool holds a single object.  Bulk quantities
            never relax, because operating on every apple because none was red would
            act on objects the user excluded.
            """
            if entity.quantity_mode is not QuantityMode.SINGLE:
                return []
            candidates = discover_candidates(without_colour(entity), scene, self.category_aliases,
                                             aliases=self.aliases, assets=self.assets)
            if len(candidates) == 1 or has_selection_relation(relations, entity.entity_id):
                return candidates
            return []
        def bind(identifier):
            if identifier in resolved:
                return resolved[identifier]
            if identifier in visiting:
                raise ValueError("scene_relation_reference_cycle")
            if identifier not in by_entity:
                # Environment references (table/桌面 and configured aliases)
                # are resolved to a concrete scene object rather than being
                # fabricated as task entities.
                bound = self.reference_resolver.resolve(identifier, entities=entities, scene=scene)
                if bound.object_id is None or bound.object_id not in by_object:
                    raise ValueError("scene_reference_unresolved: " + identifier)
                resolved_object = by_object[bound.object_id]
                resolved[identifier] = [resolved_object]
                return resolved[identifier]
            visiting.add(identifier)
            entity = by_entity[identifier]
            eligible = discover_candidates(entity, scene, self.category_aliases, aliases=self.aliases,
                                           assets=self.assets, strict_category=strict_category,
                                           query_members=query_members and identifier == entity_id)
            if not eligible and entity.color and allow_description_fallback and not (entity.category_only and strict_category):
                eligible = relax_colour(entity)
            if entity.scene_object_ids:
                requested_ids = entity.scene_object_ids
                if (len(requested_ids) != len(set(requested_ids))
                        or not set(requested_ids) <= {obj.object_id_in_scene for obj in eligible}):
                    raise ValueError("grounding_binding_invalid: " + identifier)
                eligible = [obj for obj in eligible if obj.object_id_in_scene in set(requested_ids)]
            if identifier in overrides:
                ids = overrides[identifier]
                if not ids or any(type(value) is not int or value not in by_object for value in ids):
                    raise ValueError("grounding_missing: stale binding")
                # A pronoun carries no description of its own -- Qwen answers 「把它放到篮子里」
                # with dialogue_ref=true and an empty semantic_name, because only the previous
                # turn knows the witness.  Requiring such an entity's Python binding to fall
                # inside its own candidate pool compares ids against the empty set that an
                # undescribed entity discovers, so it rejected the correct banana.  An entity
                # that does describe itself keeps the subset check, which is what catches a
                # stale binding that has drifted onto a different kind of object.
                undescribed = (not any((entity.semantic_name, entity.tags, entity.aliases, entity.color))
                               and not entity.category_only)
                if (len(ids) != len(set(ids)) or set(ids) & set(entity.exclude_scene_object_ids)
                        or (not undescribed
                            and not set(ids) <= {obj.object_id_in_scene for obj in eligible})):
                    raise ValueError("grounding_binding_invalid: " + identifier)
                candidates = [by_object[value] for value in ids]
            else:
                candidates = eligible
            # Scene reference filters must narrow the pool before extrema and
            # before SceneGrounder checks the requested result cardinality.
            selected_relations = list((resolved_relations or {}).get(identifier, []))
            for relation in relations:
                if relation.scope != "selection" or relation.subject != identifier:
                    continue
                reference = None
                if relation.reference is not None:
                    references = bind(relation.reference)
                    if not references:
                        raise ValueError("grounding_missing: " + relation.reference)
                    if len(references) > 1 and relation.reference in by_entity:
                        raise GroundingAmbiguous(by_entity[relation.reference], references,
                                                 reason="selection_reference_not_unique")
                    if len(references) != 1:
                        raise ValueError("scene_relation_reference_ambiguous")
                    reference = references[0].object_id_in_scene
                selected_relations.append(ResolvedSelectionRelation(
                    relation=relation.relation, reference_object_id=reference))
            # A single extremum/nearest/farthest phrase describes the result
            # cardinality, not the size of the candidate pool.  Older Qwen
            # payloads occasionally encoded it as candidate_pool/count=1;
            # rejecting before applying the selector made ordinary phrases
            # such as “最左边的苹果” fail with an internal pool mismatch.
            result_selector = any(item.relation.value in SELECTION_RELATIONS
                                  for item in selected_relations)
            # ``all_available`` plus an extremum relation means “choose one
            # result from the current complete candidate set”.  A provider
            # may report the pre-filter count while dialogue/context removes
            # an already-satisfied instance; requiring the remaining pool to
            # equal that stale count incorrectly rejects valid phrases such
            # as “将距离杯子最远的那个苹果设为蓝色”.  An explicit
            # “两个苹果中最右边的那个” still keeps the exact pool-count
            # check because it is not marked all_available.
            selection_from_all = result_selector and entity.all_available
            if (entity.quantity_mode == QuantityMode.CANDIDATE_POOL
                    and not ((entity.count == 1 and result_selector) or selection_from_all)
                    and len(candidates) != entity.count):
                raise ValueError("grounding_candidate_pool_count_mismatch: " + identifier)
            # A finite output cardinality is independent of a declared
            # candidate pool. "Two leftmost" and "leftmost of two" differ.
            count = (entity.count if entity.quantity_mode == QuantityMode.ALL
                     and not entity.all_available else 1)
            candidates = self.relations.resolve(candidates, selected_relations, scene, identifier,
                                                result_count=count)
            resolved[identifier] = candidates
            visiting.remove(identifier)
            return candidates
        return bind(entity_id)
