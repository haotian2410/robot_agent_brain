"""Compare R and U selection predicates without changing either task or binding objects."""
import re

from ..asset_name_normalization import canonical_name
from ..contracts.spatial import (BINARY_SPATIAL_RELATIONS, EXTREME_SPATIAL_RELATIONS,
                                 HALF_SPATIAL_RELATIONS, SpatialRelationType)
from .scene_references import SceneReferenceCatalog

# With a reference these pairs perform the same axis comparison in SceneRelationResolver.
_PREDICATES = frozenset(SpatialRelationType)
_RELATIVE_AXES = dict(left_of="left", right_of="right", front_of="front",
                      behind="back", above="up", below="down")
_LEGACY_SIDES = {f"{axis}_{suffix}": axis.value for axis in HALF_SPATIAL_RELATIONS
                 for suffix in ("side", "half")}


def _legacy_anchor(quote, predicate):
    # Old R stored only the predicate in value. Recover the anchor from the quoted
    # selector itself. Never take it from U's proposed relation or destination.
    quote = quote.strip().casefold().rstrip("。.!?")
    if predicate in {"near", "nearest", "farthest"}:
        distance = "最远" if predicate == "farthest" else "最近"
        match = re.fullmatch(rf"(?:距离|离)(.+?){distance}(?:的|那个)?", quote)
        if not match and predicate != "farthest":
            match = re.fullmatch(r"靠近(.+?)的", quote)
        if not match:
            adjective = "farthest|furthest" if predicate == "farthest" else "closest|nearest|near"
            match = re.fullmatch(rf"(?:the one )?(?:{adjective})(?: to| from)? (?:the )?(.+)", quote)
        return match[1] if match else None
    axis = _RELATIVE_AXES.get(predicate, predicate)
    if axis not in HALF_SPATIAL_RELATIONS:
        return None
    zh = {"left": "左", "right": "右", "front": "前", "back": "后", "up": "上", "down": "下"}[axis]
    match = re.fullmatch(rf"(?:在|位于)?(.+?)(?:的)?{zh}(?:侧|边|方|面)(?:的|那个)?", quote)
    if match:
        return match[1]
    match = re.fullmatch(rf"(?:the |on the )?{axis}(?: side| half)? of (?:the )?(.+)", quote)
    if match:
        return match[1]
    return None


def _identity(name, entities, aliases, catalog):
    if not name:
        return None
    if any(e.entity_id == name for e in entities):
        return ("entity", name)
    key = catalog.canonical(name) or canonical_name(name, aliases)
    ids = [e.entity_id for e in entities if key in {
        catalog.canonical(label) or canonical_name(label, aliases)
        for label in (e.semantic_name, *getattr(e, "aliases", ())) if label}]
    if len(ids) > 1:
        return None
    return ("entity", ids[0]) if ids else ("reference", key)


def spatial_selection_matches(amendment, relations, subjects, entities, aliases, catalog=None):
    """None identifies non-spatial legacy selections (name, count/all or instance ID)."""
    value = amendment["value"]
    if isinstance(value, dict):
        if set(value) != {"relation", "reference"}:
            return False
        predicate, anchor = value["relation"], value["reference"]
        if anchor is not None and (not isinstance(anchor, str) or not anchor.strip()):
            return False
    elif isinstance(value, str):
        predicate = value.strip().casefold()
        predicate = _LEGACY_SIDES.get(predicate, predicate)
        if predicate not in _PREDICATES:
            return None
        anchor = None
        quote = (amendment.get("evidence") or {}).get("text")
        if isinstance(quote, str):
            anchor = _legacy_anchor(quote, predicate)
    else:
        return None
    if not isinstance(predicate, str) or predicate not in _PREDICATES:
        return False
    if predicate in BINARY_SPATIAL_RELATIONS and anchor is None:
        return False
    if predicate in EXTREME_SPATIAL_RELATIONS and anchor is not None:
        return False
    catalog = catalog or SceneReferenceCatalog()
    expected = _identity(anchor, entities, aliases, catalog)
    if anchor is not None and expected is None:
        return False
    for r in relations:
        if r.scope != "selection" or r.subject not in subjects:
            continue
        actual_anchor = getattr(r, "reference", None)
        if (actual_anchor is None) != (anchor is None):
            continue
        if _identity(actual_anchor, entities, aliases, catalog) != expected:
            continue
        if _RELATIVE_AXES.get(r.relation, r.relation) == _RELATIVE_AXES.get(predicate, predicate):
            return True
    return False
