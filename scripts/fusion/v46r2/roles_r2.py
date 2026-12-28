"""One strict argument pass for the operation already authorized by the edit head.

No second intent classifier. Unconsumed constraints, unresolved roles and extra
predicates leave the fast path. Original text and Stanza spans are never edited.
"""

from __future__ import annotations
from dataclasses import asdict, dataclass
import re

from slots46 import (
    AREA,
    COLOR,
    DIRECTION,
    FILL,
    POLITE,
    PRED,
    REL,
    SELECT,
    TABLE,
    Abstain,
    Role,
    Slots,
    _attachment,
    _mask,
    _norm,
    hex_of,
    key,
    matches,
    vocabulary,
)


@dataclass(frozen=True)
class Arguments(Slots):
    initial_state: str | None = None


# These are/describe fields of one explicit request, never intent or authority.
FORM = vocabulary(["空", "空的", "empty"])
PREFACE = vocabulary(["先", "再", "首先", "first", "next"])
ONE_MORE = re.compile(r"\bone\s+more\b", re.I)
NEW_OBJECT = re.compile(r"全?新|\bnew\b", re.I)
COUNT = re.compile(
    r"一个|[一1][把件支根只颗台个枚本块辆瓶张座盒份]|(?<![a-z])(?:an?|one)(?![a-z])",
    re.I,
)
REGION = re.compile(r"(?:^|[在往向到])\s*$")
QUADRANTS = {
    h + s: axis
    for h, axis in zip("左右前后", ("left", "right", "front", "behind"))
    for s in ("半边", "半区", "半部", "半部分")
}
SPATIAL = {**DIRECTION, **QUADRANTS}
SIDE = vocabulary(SPATIAL)
REQUEST = re.compile(r"^\s*i(?:\s+would|'d)\s+like\s+to\b")
BARE_PLACEMENT = {"放", "放置", "放入", "摆放", "摆", "放上", "put", "place"}


# A qualifier must be accounted for by exactly one of the object roles.
def noun_index(mark, nouns, tokens):
    k = next((i for i, n in enumerate(nouns) if n.start >= mark.end), None)
    if k is None:
        raise Abstain("unattached_attribute")
    attached = _attachment(mark, tokens, nouns)
    if len(nouns) > 1 and attached is not None and attached != k:
        raise Abstain("conflicting_modifier")
    return k


def roles(operation, verb, nouns, sides, surfaces, source):
    if len(nouns) == 1:
        return 0
    if len(sides) != 1:
        raise Abstain("incomplete_binary_relation")
    first, second = nouns
    if surfaces and not (
        operation == "add" and surfaces[0].end <= verb.start and verb.end <= first.start
    ):
        raise Abstain("ambiguous_support_scope")
    side = sides[0]
    if operation != "add":
        if not (first.end <= side.start and side.end <= second.start):
            raise Abstain("unclear_relative_selector")
        if not source.isascii() and "的" not in source[side.end : second.start]:
            raise Abstain("unclear_relative_selector")
        return 0 if source.isascii() else 1
    # Preposed and postposed landmarks have distinct span orders.
    if second.end <= verb.start:
        raise Abstain("unclear_anchor")
    if side.end <= verb.start:
        return 1
    if first.end <= verb.start:
        return 0
    if verb.end <= first.start:
        return int(side.end <= first.start)
    raise Abstain("unclear_anchor")


def extract(operation, text, tokens, names, trace):
    if not tokens or operation not in PRED:
        raise Abstain("invalid_operation")
    phrase = _norm(text.strip())
    work = phrase
    if request := POLITE.match(work):
        work = " " * request.end() + work[request.end() :]
        work = re.sub(r"\?$", " ", work)
    if any(t.pos in {"NOUN", "PROPN"} and "Number=Plur" in t.features for t in tokens):
        raise Abstain("plural_patient")
    nouns = names.extract(work)
    rest = _mask(work, nouns)
    surfaces = matches(TABLE, rest)
    rest = _mask(rest, surfaces)
    colors = matches(COLOR, rest)
    rest = _mask(rest, colors)
    sides = matches(SIDE, rest)
    rest = _mask(rest, sides)
    predicates = matches(PRED[operation], rest)
    if operation == "update_properties" and any(
        v.key not in {"color", "colour"} for v in predicates
    ):
        predicates = [v for v in predicates if v.key not in {"color", "colour"}]
    trace.update(
        mentions=list(map(asdict, nouns)),
        attributes=list(map(asdict, colors)),
        spatial=list(map(asdict, sides)),
        predicates=list(map(asdict, predicates)),
    )
    if len(predicates) != 1:
        raise Abstain("not_one_predicate")
    if len(nouns) not in (1, 2) or len(surfaces) > 1:
        raise Abstain("non_single_role")
    if len(sides) > 1:
        raise Abstain("multiple_spatial_scopes")
    verb = predicates[0]
    rest = _mask(rest, predicates)
    if any(
        t.dep in {"parataxis", "conj"}
        and t.pos in {"VERB", "AUX"}
        and not any(t.overlaps(w) for w in predicates + nouns + colors + sides)
        for t in tokens
    ):
        raise Abstain("another_verb")
    focus = roles(operation, verb, nouns, sides, surfaces, phrase)
    initial = None
    if operation == "add":
        if verb.key in BARE_PLACEMENT and not NEW_OBJECT.search(rest):
            raise Abstain("creation_not_explicit")
        # Only consume a discourse preface for a fully specified creation.
        # No deleted predicate, quantity, pronoun, negation or second clause.
        pre = matches(PREFACE, rest)
        if pre:
            if len(pre) != 1 or pre[0].end > verb.start:
                raise Abstain("unresolved_sequence")
            trace["preface"] = asdict(pre[0])
            rest = _mask(rest, pre)
        state = matches(FORM, rest)
        if state:
            if len(state) != 1 or noun_index(state[0], nouns, tokens) != focus:
                raise Abstain("unsupported_state_scope")
            initial = "empty"
            rest = _mask(rest, state)
        rest = ONE_MORE.sub("one", REQUEST.sub(" ", rest))
    elif (
        len(nouns) == 1
        and surfaces
        and sides
        and verb.end <= surfaces[0].start < sides[0].end < nouns[0].start
    ):
        rest = re.sub(r"放在(?=\s+的)", " ", rest)
    # A literal singular determiner can occur once per role; the closed grammar
    # rejects unsupported quantities instead of inferring an alternative count.
    if len(COUNT.findall(rest)) > len(nouns):
        raise Abstain("multiple_determiners")
    # Content not typed above cannot silently disappear. This handles omitted
    # targets, additional actions and unresolved modifiers without a rejection
    # vocabulary of conversational phrases.
    residue = FILL.sub("", rest).strip()
    if residue:
        trace["unresolved"] = residue
        raise Abstain("unaccounted_modifier")
    paint = None
    attrs = [None] * len(nouns)
    for c in colors:
        if operation == "update_properties" and c.start >= max(verb.end, nouns[-1].end):
            if paint:
                raise Abstain("multiple_new_colors")
            paint = hex_of(c.key)
        else:
            k = noun_index(c, nouns, tokens)
            if attrs[k] is not None:
                raise Abstain("ambiguous_color_scope")
            attrs[k] = hex_of(c.key)
    if operation == "update_properties" and paint is None:
        raise Abstain("missing_paint")
    direction = SPATIAL[key(sides[0].key)] if sides else None
    rel = ref = region = sel = None
    if len(nouns) == 2:
        if direction not in REL:
            raise Abstain("unresolved_relation")
        ref = Role(nouns[1 - focus].key, attrs[1 - focus], table=bool(surfaces))
        rel = REL[direction]
    elif operation == "add":
        if direction == "near":
            raise Abstain("missing_anchor")
        if sides and not surfaces:
            # A bare preposed workspace region is meaningful only for a new
            # entity. Postposed relative/elliptic locations require a landmark.
            if not (
                sides[0].end <= verb.start and REGION.search(phrase[: sides[0].start])
            ):
                raise Abstain("missing_table_reference")
            trace["implicit_region"] = True
        rel = "on"
        region = AREA.get(direction, direction)
    elif direction:
        sel = SELECT.get(direction)
        if not sel:
            raise Abstain("missing_anchor")
    return Arguments(
        operation,
        Role(nouns[focus].key, attrs[focus], sel, bool(surfaces)),
        paint,
        ref,
        rel,
        region,
        initial,
    )
