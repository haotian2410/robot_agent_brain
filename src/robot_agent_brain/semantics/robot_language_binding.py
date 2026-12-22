"""Bind the text-only robot U vocabulary to the local catalog and trusted focus."""
from __future__ import annotations

import re

from ..asset_name_normalization import asset_name_for_object, canonical_name, matched_term
from ..contracts.task_intent import TaskEntity
from .role_exclusions import bind_omissions
from .noun_index import category_entities, reference_vocabulary, term_spans, variant_fields


_IN_HAND = re.compile(
    r"(?:手|夹爪|爪子)(?:上|里|中|内|里边)(?:拿着|抓着|夹着|握着)?的?|(?:正[在]?|已经|刚才)?[拿抓握夹]着的|"
    r"\b(?:in (?:the |your )?(?:left |right )?(?:hand|gripper)|currently held|being held|"
    r"(?:you(?:'re| are)|the robot is) holding|held (?:item|object))\b", re.I)


def bind_confirmed_hands(intent, scene, *, arm_states, held, by_arm, assets, aliases, held_roles=(),
                         allow_pinned_hands=False):
    """Restrict a source to confirmed hands without erasing its noun or filters."""
    roles = set(held_roles)
    # v14 and earlier used a bare placeholder for an unnamed held item.
    legacy = {e.entity_id for e in intent.entities if e.semantic_name == "held_item"} - roles
    if legacy and not _IN_HAND.search(intent.instruction):
        raise ValueError("grounding_binding_invalid: held_item")
    roles.update(legacy)
    if not roles:
        return intent
    from ..scene.component_access import SceneIndex
    hands = dict(by_arm or {"single": held})
    if arm_states is not None:
        hands = {key: state.holding_object for key, state in arm_states.arms.items() if state.state_known}
        if len(hands) != len(arm_states.arms):
            raise ValueError("robot_runtime_state_unknown")
    index = SceneIndex(scene)
    objects = {o.object_id_in_scene: o for o in scene.objects}
    native_arms = {}
    if allow_pinned_hands:
        active = [obj for obj in hands.values() if obj is not None]
        if len(set(active)) != len(active) or not set(active) <= objects.keys():
            raise ValueError("robot_runtime_state_unknown")
        if {"arm1", "arm2"}.intersection(hands):
            from ..planning.scene_arm_tasks import dual_bindings
            native_arms = dual_bindings(scene)
    replacements = {}
    for item in intent.entities:
        if item.entity_id not in roles:
            continue
        ops = [op for op in intent.operations if (op.source or op.target) == item.entity_id]
        receivers = [op for op in intent.operations if allow_pinned_hands
                     and op.task_type == "pour_water" and op.destination == item.entity_id]
        if (not (ops or receivers) or item.count != 1 or item.all_available
                or item.scene_object_ids and (not allow_pinned_hands or len(item.scene_object_ids) != 1)):
            raise ValueError("grounding_binding_invalid: held_item")
        sides = {op.arm for op in ops if op.arm}
        sides.update("right" if op.arm == "left" else "left" for op in receivers
                     if op.arm in {"left", "right"})
        if native_arms and sides:
            # Native scene arm1/arm2 are not positional labels. Use the
            # same declared arm names that the simulator's planner checks.
            sides.discard("single")
            if sides:
                sides = {key for key, oid in native_arms.items()
                         if any(side in index.object(oid).object_name_in_scene.casefold() for side in sides)}
                if not sides:
                    raise ValueError("grounding_binding_conflict: held_item")
        ids = [obj for side, obj in hands.items() if obj is not None and (not sides or side in sides)]
        if any(i not in objects for i in ids):
            raise ValueError("robot_runtime_state_unknown")
        if item.scene_object_ids:
            # A V3 pin narrows the runtime facts. It never supplies a grip.
            if item.scene_object_ids[0] not in ids or item.scene_object_ids[0] in item.exclude_scene_object_ids:
                raise ValueError("grounding_binding_conflict: held_item")
            ids = list(item.scene_object_ids)
        if item.semantic_name != "held_item":
            # Never substitute the name of the object in hand for the name
            # requested. The normal entity selector also checks its attributes.
            from ..grounding.semantic_entity_selector import discover_candidates
            candidates = discover_candidates(item, scene, aliases=aliases, assets=assets, strict_category=True)
            eligible = {o.object_id_in_scene for o in candidates}
            ids = [i for i in ids if i in eligible]
        if len(ids) != 1:
            raise ValueError(("grounding_ambiguous" if ids else "grounding_missing") + ": held_item")
        changes = {"scene_object_ids": ids}
        if item.semantic_name == "held_item":
            name = asset_name_for_object(objects[ids[0]], index, assets, aliases)
            if not name:
                raise ValueError("grounding_missing: held_item")
            changes.update(semantic_name=name, dialogue_ref=False, dialogue_ref_set=False, category_only=False)
        replacements[item.entity_id] = item.model_copy(update=changes)
    if replacements.keys() != roles:
        raise ValueError("grounding_binding_invalid: held_item")
    return intent.model_copy(update={"entities": [replacements.get(e.entity_id, e) for e in intent.entities]})


def _attested_nouns(entity, instruction, mentions, terms, broad):
    """Link the role's quoted noun to OLS terms in the same word group.

    A literal can include a colour that U already moved to cl. Never infer
    an adjective here. Only consider terms from the quoted role, not another
    occurrence, an asset's unrelated tags, or a partial English word.
    """
    from ..scene.colors import color_name
    spans = {match.span(): matched_term(match.group(), terms) for match in mentions}
    found = set()
    for alias in entity.aliases or entity.tags:
        word = matched_term(alias, terms)
        if not word or word in broad:
            continue
        for (start, end), term in spans.items():
            if term in broad or term not in terms:
                continue
            if term == word:
                found.add(term)
            elif entity.color and word.endswith(term):
                prefix = word[:-len(term)]
                if (prefix and color_name(prefix.strip().removesuffix("的")) == color_name(entity.color)
                        and start >= len(prefix) and instruction[start-len(prefix):end].casefold() == word):
                    found.add(term)
    return found


def _qualified_identity(name, term, mentions, terms):
    """An OLS object named by a neighbouring tag is stronger evidence than
    an overlapping family tag. A different noun elsewhere is not evidence.
    """
    owners = terms.get(name, ())
    if len(owners) != 1:
        return None
    owner, = owners
    matches = [m for m in mentions if matched_term(m.group(), terms) == term]
    if len(matches) == 1:
        phrase = matches[0]
        for m in mentions:
            if (m.end() == phrase.start() or m.start() == phrase.end()) and (
                    terms.get(matched_term(m.group(), terms)) == {owner}):
                return owner
    return None


def self_contained_roles(intent, instruction):
    """True when U reused a named role and cited *all* roles in this utterance.

    In particular a local pronoun needs no cross-turn marker. A missing,
    implicit or dialogue role still goes through the normal focus checks.
    """
    from collections import Counter
    from ..session.dialogue_state import DialogueState
    if not intent or len(intent.operations) < 2:
        return False
    uses = Counter(k for op in intent.operations for k in
                   {op.source, op.target, op.destination, op.reference} if k)
    named = set()
    for entity in intent.entities:
        if entity.dialogue_ref or entity.dialogue_ref_set or entity.semantic_name in {"dialogue_focus", "held_item"}:
            return False
        if not term_spans(instruction, [word for word in entity.aliases
                                    if not DialogueState.PRONOUN_SINGULAR.fullmatch(word)
                                    and not DialogueState.PRONOUN_PLURAL.fullmatch(word)]):
            return False
        named.add(entity.entity_id)
    return set(uses) == named and any(n > 1 for n in uses.values())


def _bound_omissions(exclusions, mentions, words):
    """Use exactly the same attested names and families for negative roles.

    No second scan of the utterance. A translation may name the unique
    product behind a literal, never one arbitrary member of a family.
    Ranks and colours depend on the actual selected pool and stay typed.
    """
    if not exclusions:
        return {}
    attested = {matched_term(m[0], words) for m in mentions}
    families = {key: sorted(words[key]) for key in attested if key in words}
    for names in list(families.values()):
        if len(names) == 1:
            families.setdefault(names[0], names)
    def expand(item):
        if not isinstance(item, str):
            return (item,)
        options = families.get(matched_term(item, words))
        if not options:
            raise ValueError("exclusion_asset_unknown: " + item)
        return options
    return {role: [name for item in items for name in expand(item)]
            for role, items in exclusions.items()}


def bind_language_roles(turn, markers, instruction, catalog, aliases, category_aliases=None, *,
                        scene=None, assets=None):
    if turn.status != "accepted" or turn.task_intent is None:
        return turn
    roles = turn.task_intent
    from .category_aliases import default_category_aliases
    labels, words = reference_vocabulary(catalog, scene, assets)
    broad = {key.casefold() for key in (*default_category_aliases(), *(category_aliases or {}))}
    broad.update(row.category.casefold() for row in getattr(catalog, "models", ()) if row.category)
    # One dictionary pass. Exact user terms scope each interpretation;
    # imported deployment aliases are never treated as a user quotation.
    mentions = tuple(term_spans(instruction, words))
    entities = []
    # Only the source of a transfer can inherit category-wide scope.
    # An unqualified destination or a specific product stays singular.
    defaults = set(turn.implicit_quantities).intersection(
        op.source for op in roles.operations if op.task_type == "pick_and_place") - set(turn.held_roles)
    # TaskIntent has already admitted unreferenced operations only for
    # whole mechanisms. A matching OLS *tag* is not authority to turn an
    # arbitrary object into a mechanism owner or erase that typed role.
    owners = {op.target for op in roles.operations
              if op.task_type in {"open", "close"} and not op.reference}
    for ent in category_entities(roles.entities, catalog, category_aliases, labels):
        name = canonical_name(ent.semantic_name, aliases)
        updates = {}
        if ent.entity_id in defaults and ent.category_only:
            updates.update(quantity_mode="all", all_available=True)
        if name == "held_item":
            # Even archived generic placeholders can contain a precise
            # quoted noun. It must not disappear in a placeholder conversion.
            if any(m[0].casefold() in quote.casefold() and m.start() >= start
                   and m.end() <= start + len(quote)
                   for quote in ent.aliases if quote
                   if (start := instruction.casefold().find(quote.casefold())) >= 0
                   for m in mentions):
                raise ValueError("grounding_binding_conflict: held noun")
            updates = {"semantic_name": "held_item", "aliases": [], "dialogue_ref": False,
                       "dialogue_ref_set": False}
        elif name in {"dialogue_focus", "it", "them", "它", "它们"}:
            singular = markers.get("dialogue_ref") or []
            plural = markers.get("dialogue_ref_set") or []
            if not (singular or plural) or ent.scene_object_ids:
                raise ValueError("dialogue_reference_missing")
            names = singular or plural
            # A plural focus spanning several kinds is a reference to a
            # verified ID set, not a new OLS category called "object".
            updates = {"semantic_name": names[0] if len(names) == 1 else "", "tags": [],
                       "aliases": [], "dialogue_ref": bool(singular), "dialogue_ref_set": bool(plural)}
            if plural:
                updates.update(all_available=True, quantity_mode="all", category_only=False)
        elif ent.entity_id in owners:
            if name not in labels:
                raise ValueError("grounding_missing: " + ent.entity_id)
            updates = {"semantic_name": name, "aliases": []}
        elif not ent.category_only and not (ent.dialogue_ref or ent.dialogue_ref_set or ent.scene_object_ids):
            # al is the original noun on this role. Only a literal in the
            # utterance can expand an English translation to a family.
            words_for_role = _attested_nouns(ent, instruction, mentions, words, broad)
            if len(words_for_role) == 1:
                term, = words_for_role
                names = words[term]
                qualified = _qualified_identity(name, term, mentions, words) if name not in names else None
                if qualified and term not in labels:
                    updates["semantic_name"] = qualified
                elif len(names) > 1:
                    updates = variant_fields(ent, term, names)
                elif ent.semantic_name not in labels:
                    updates["semantic_name"] = next(iter(names))
                elif ent.semantic_name not in names:
                    raise ValueError("grounding_binding_conflict: source noun")
            elif ent.semantic_name not in labels and len(words.get(name, ())) == 1:
                updates["semantic_name"] = next(iter(words[name]))
        entities.append(TaskEntity.model_validate({**ent.model_dump(), **updates}) if updates else ent)
    return turn.model_copy(update={"task_intent": roles.model_copy(update={"entities": entities}),
                                  "role_exclusions": _bound_omissions(turn.role_exclusions, mentions, words)})
