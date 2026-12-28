"""One strict argument pass for the operation already authorized by the edit head.

No second intent classifier. Unconsumed constraints, unresolved roles and extra
predicates leave the fast path. Original text and Stanza spans are never edited.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .parser import Abstain
from .words import (
    DIRECTION,
    Slots,
    _attachment,
    vocabulary,
)


@dataclass(frozen=True)
class Arguments(Slots):
    initial_state: str | None = None


# These are/describe fields of one explicit request, never intent or authority.
FORM = vocabulary(["空", "空的", "empty"])
PREFACE = vocabulary(["先", "再", "首先", "first", "next"])
ONE_MORE = re.compile(r"\bone\s+more\b", re.IGNORECASE)
NEW_OBJECT = re.compile(r"全?新|\bnew\b", re.IGNORECASE)
COUNT = re.compile(
    r"一个|[一1][把件支根只颗台个枚本块辆瓶张座盒份]|(?<![a-z])(?:an?|one)(?![a-z])",
    re.IGNORECASE,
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
