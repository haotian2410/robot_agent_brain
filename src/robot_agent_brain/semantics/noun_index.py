"""Immutable evidence from names, tags and categories, never an instance choice.

Creation uses only selectable model names. Reading and binding an existing
instance additionally see its exact MetadataRef and shared OLS tags. Role
selection belongs to the model. The same dictionary is used in both directions.
"""
from __future__ import annotations

import re

from ..asset_name_normalization import canonical_name, matched_term


def term_spans(text, labels):
    """Match whole English words and CJK spans without publishing scene IDs."""
    labels = [t for t in labels if t and t.strip()]
    if not labels:
        return ()
    # Multiword names win over embedded shorter names.
    alternatives = [
        r"(?<![a-z0-9])" + re.escape(t) + r"(?:es|s)?(?![a-z0-9])"
        if t.isascii() else re.escape(t)
        for t in sorted(set(labels), key=lambda v: (-len(v), v))]
    return tuple(re.finditer("|".join(alternatives), text, re.I))


def named_assets(text, catalog):
    """Publish the exact alias-to-name options, never choose a model/variant for U."""
    if not catalog:
        return {}
    from collections import defaultdict
    words = defaultdict(set)
    for item in catalog.models:
        for term in (item.name, item.display_name, item.display_name_chinese, *item.aliases):
            if term:
                words[term.strip().casefold()].add(item.name)
    return registered_terms(text, words)


def _registered_spellings(words):
    from ..semantic_context import ACTIVE
    if ACTIVE.get() is None:
        return words
    from ..semantic_planning.spelling import _spellings
    return _spellings(words)


def registered_terms(text, words):
    words = _registered_spellings(words)
    return {m[0]: sorted(choices) for m in term_spans(text, words)
            if (choices := words.get(matched_term(m[0], words)))}


def category_entities(entities, catalog, category_aliases, asset_names):
    if not catalog:
        return entities
    from .category_aliases import default_category_aliases
    terms = {canonical_name(str(k)): canonical_name(str(v))
             for k, v in {**default_category_aliases(), **(category_aliases or {})}.items()}
    categories = {canonical_name(row.category) for row in catalog.models if row.category}
    for category in categories:
        terms[category] = category
        terms[category + "s"] = category
    changed = []
    for entity in entities:
        name = canonical_name(entity.semantic_name)
        category = terms.get(name)
        if (category in categories and name not in asset_names and not entity.scene_object_ids
                and not entity.dialogue_ref and not entity.dialogue_ref_set and category != "object"):
            tags = [t for t in entity.tags if terms.get(canonical_name(t)) != category]
            entity = entity.model_copy(update={"semantic_name": category, "category": category,
                                                "category_only": True, "tags": tags})
        changed.append(entity)
    return changed


def reference_vocabulary(catalog, scene=None, assets=None):
    """Existing-instance names for both queries and actions, never a creation catalog.

    no_display limits the picker. A preset may already contain such a model.
    Resolve it by MetadataRef only for this scene. Robot U must finish first.
    Distinguish canonical identities from tags shared by unrelated mechanisms.
    """
    from ..scene.colors import color_name, PALETTE
    from ..scene.component_access import SceneIndex
    labels, terms, families = set(), {}, {}
    heads = {}

    def add(name, values):
        labels.add(name)
        for word in values:
            if word and color_name(word) not in PALETTE:
                key = word.strip().casefold()
                terms.setdefault(key, set()).add(name)
                if key.isascii():
                    terms.setdefault(re.sub(r"[\s-]+", "_", key), set()).add(name)

    def size_variant(name, label):
        # Only index a size when the canonical asset and its registered
        # display name agree. Never distribute a qualifier across siblings.
        if not label:
            return
        size = {"小":"small", "中":"medium", "大":"large"}.get(label[0])
        if size and size in name.casefold().split("_") and len(label) > 1:
            noun = label[1:].removeprefix("号")
            if noun:
                add(name, (label[0] + "号" + noun, label[0] + "号的" + noun))

    for model in getattr(catalog, "models", ()):
        label = model.display_name_chinese or ""
        size_variant(model.name, label)
        add(model.name, (model.name, model.display_name, label, *model.aliases, *model.tags))
        # Bilingual family names must agree as *sets*. A translated
        # display name suffix alone isn't sufficient evidence.
        display = (model.display_name or "").casefold().split()
        if len(display) > 1 and display[-1].isascii() and display[-1].isalpha():
            for tag in model.tags:
                if tag and label != tag and label.endswith(tag):
                    heads.setdefault(display[-1], {}).setdefault(tag, set()).add(model.name)
        stem = re.sub(r"_\d+$", "", model.name)
        if label and stem != model.name:
            # Identically named numbered variants can share a head noun,
            # never a sibling's colour, model-specific name or descriptive tag.
            families.setdefault((stem, label), set()).update(
                word for word in model.tags if word and label.endswith(word))
    if scene is not None and hasattr(assets, "resolve"):
        index = SceneIndex(scene)
        seen = set()
        for obj in index.semantic_objects():
            oid = obj.object_id_in_scene
            ref = index.metadata_ref(oid)
            if not ref or ref in seen or index.metadata_type(oid) != "model":
                continue
            seen.add(ref)
            try:
                view = assets.resolve(ref, "model")
            except (KeyError, ValueError):
                continue
            if getattr(view, "no_display", False):
                name, label = view.semantic_name, view.display_name_chinese
                size_variant(name, label)
                stem = re.sub(r"_\d+$", "", name)
                inherited = families.get((stem, label), ()) if stem != name else ()
                add(name, (name, label, getattr(view, "display_name_english", None), *view.tags, *inherited))
    # A deployment alias must not displace a catalogue identity. A head
    # noun can also denote a family when both official languages attest
    # exactly the same family. This affects references, never asset keys.
    for key in labels:
        terms[key] = {key}
    for head, candidates in heads.items():
        members = set().union(*candidates.values())
        if (terms.get(head, set()) <= members and len(members) > 1
                and any(group == members == terms.get(tag) for tag, group in candidates.items())):
            terms[head] = members
    return labels, _registered_spellings(terms)


def variant_fields(entity, term, options):
    # A set of catalogue names must not give priority to the first one.
    # In particular an old one-to-one deployment alias can be a shared
    # tag in the current OLS. Keep style/colour filters on that same role.
    return {"semantic_name": "", "aliases": sorted(options),
            "tags": [t for t in entity.tags if t.strip().casefold() != term]}


def reference_names(text, vocabulary, catalog, category_aliases, *, canonical_singles=False):
    """Compile labels once, without deciding the subject or its filters.

    A shared tag is a possible name *itself*, never a menu of individual
    products to pick from. The same scope is used for a subject, an anchor
    or an omission. A narrower name occurring elsewhere stays independent.
    """
    from .category_aliases import default_category_aliases
    from .scene_references import SceneReferenceCatalog

    labels, words = vocabulary
    categories = {item.category for item in catalog.models if item.category}
    classes = {**default_category_aliases(), **(category_aliases or {}),
               **{name: name for name in categories}}
    surfaces = {**SceneReferenceCatalog().aliases(), "桌": "table", "tabletop": "table"}
    lookup = words.keys() | classes.keys() | surfaces.keys()
    options, families = {}, {}
    for match in term_spans(text, lookup):
        raw = match.group()
        term = matched_term(raw, lookup)
        if term in surfaces:
            symbol = surfaces[term]
        elif term in labels and words.get(term) == {term}:
            symbol = term
        elif term in classes and classes[term] in categories:
            symbol = classes[term]
        elif canonical_singles and len(words.get(term, ())) == 1:
            symbol, = words[term]
        elif term in words:
            symbol = term
            families[symbol] = sorted(words[term])
        else:
            continue
        options[raw] = [symbol]
    return {"names": options, "groups": families}


query_names = reference_names


def query_member(entity, groups):
    """Look up exactly one role. Its anchor's name cannot affect membership."""
    term = entity.semantic_name
    if (term not in groups or entity.dialogue_ref or entity.dialogue_ref_set
            or entity.scene_object_ids or entity.category_only):
        return entity
    values = groups[term]
    fields = variant_fields(entity, term, values)
    if len(values) == 1:
        fields.update(semantic_name=values[0], aliases=[])
    return entity.model_copy(update=fields)


def bind_existing_roles(turn, catalog, category_aliases, *, scene=None, assets=None, aliases=None,
                        vocabulary=None, groups=None):
    """Project each selected name once. Creating a model is never a set lookup."""
    edit = turn.scene_edit
    plan = edit or turn.scene_query
    if plan is None or not catalog:
        return turn
    vocabulary = vocabulary or reference_vocabulary(catalog, scene, assets)
    fresh = set()
    if edit:
        fresh = {op.target if op.operation == "add" else op.replacement_entity
                 for op in edit.operations if op.operation in ("add", "replace")}
    changed = category_entities(plan.entities, catalog, category_aliases, vocabulary[0])
    groups = groups or {}
    changed = [old if old.entity_id in fresh else query_member(e, groups)
               for old, e in zip(plan.entities, changed, strict=True)]
    if edit:
        # Negative references are resolved into IDs later, in bound_edit,
        # when the execution snapshot (including original) is available.
        exclusions = {key: [member for token in items
                            for member in (groups.get(token, (token,)) if isinstance(token, str) else (token,))]
                      for key, items in turn.role_exclusions.items()}
        return turn.model_copy(update={"scene_edit":edit.model_copy(update={"entities":changed}),
                                       "role_exclusions":exclusions})
    from .role_exclusions import bind_omissions
    changed = bind_omissions(turn, changed, catalog, scene, assets=assets, aliases=aliases,
                             category_aliases=category_aliases, groups=groups)
    return turn.model_copy(update={"scene_query": plan.model_copy(update={"entities": changed})})


bind_query_categories = bind_existing_roles
