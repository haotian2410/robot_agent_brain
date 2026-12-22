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

# R records the user's selector. U sees the complete resolved command. They
# must agree on the comparison word even when the user repeats the noun.
COMPARISON_CUES = tuple(
    (cue, direction + "most")
    for direction, markers in (
        ("left", ("左边的", "左边那个", "左面的", "the left ")),
        ("right", ("右边的", "右边那个", "右面的", "the right ")),
        ("front", ("前面的", "前面那个", "the front ")),
        ("back", ("后面的", "后面那个", "the back ")),
    )
    for cue in markers
)


def bare_comparison(user_text, *, asset_names=()):
    """Match a complete unanchored answer, never a placement or a half-region."""
    text = user_text.strip().casefold().strip("。.!！?？ ")
    text = re.sub(r"^(?:不对[,， ]*|(?:no|actually)[, ]+)?(?:改成|换成|选择|选|"
                  r"(?:use|choose|switch to)\s+)?", "", text)
    if re.fullmatch(r"(?:left|right|front|back) one", text):
        text = "the " + text
    # A demonstrative and a singular counter can replace 的 before the
    # same noun. Do not discard numerals or prepositions introducing an anchor.
    text = re.sub(r"^((?:最)?[左右前后][边面])那[个只根件支本张块把颗瓶台册条辆]", r"\1的", text)
    text = re.sub(r"^(?:the )?(left|right|front|back)most ", r"the \1 ", text)
    names = {str(label).strip().casefold() for label in asset_names if label}
    if text.startswith("最"):
        text = text[1:]
    for cue, comparison in COMPARISON_CUES:
        if not text.startswith(cue):
            continue
        noun = text[len(cue):].strip()
        if noun in {"", "one", "那个"}:
            return comparison, None
        if noun in names:
            return comparison, noun
    return None


# Historical wire values are compared as recorded. Current revisions use
# the predicate and explicit frame selected in the R response.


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


def existing_anchor(value, quote, entities, aliases, catalog=None):
    """Resolve only a named, attested reference in this frame or the environment."""
    if not isinstance(value["relation"], str) or value["relation"] not in (
            BINARY_SPATIAL_RELATIONS | HALF_SPATIAL_RELATIONS):
        return None
    anchor = value["reference"]
    if not isinstance(anchor, str) or not anchor.strip():
        return None
    catalog = catalog or SceneReferenceCatalog()
    identity = _identity(anchor, entities, aliases, catalog)
    if identity is None:
        return None
    kind, key = identity
    if kind == "reference":
        spec = catalog.lookup(key)
        if spec is None:
            return None
        labels = [spec.canonical_id, *spec.aliases]
    else:
        ent = next(e for e in entities if e.entity_id == key)
        labels = [ent.semantic_name, *ent.aliases, *ent.tags]
        # A name shared by several catalogue assets becomes a variant set
        # (empty canonical noun, several concrete aliases). Quote matching
        # must use the same identity as _identity, not the empty name.
        labels.extend(k for k,v in (aliases or {}).items()
                      if v in (ent.semantic_name, *ent.aliases))
    from .noun_index import term_spans
    if any(term_spans(quote, {label for label in labels if label})):
        return key
    return None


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
