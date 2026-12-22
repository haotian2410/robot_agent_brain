"""Literal evidence for a *proposed* C+D field, never a choice of target or route."""

from __future__ import annotations

import re

from ..semantics.action_language import _NEGATIVE_SCOPE
from ..semantics.recovery_selection import bare_comparison
from ..semantics.spatial_phrases import TABLETOP_REGION_PHRASES, TABLE_REFERENCE_TOKENS

# Half-table synonyms already used by the scene editor. A corner needs two
# predicates; it cannot be represented by a one-field change.
_HALVES = {
    region.removesuffix("_half"): words
    for words, region in TABLETOP_REGION_PHRASES
    if region.endswith("_half")
}
_CORNERS = tuple(word for words, region in TABLETOP_REGION_PHRASES if not region.endswith("_half") for word in words)
_AXES = {"left": "左", "right": "右", "front": "前", "back": "后", "up": "上", "down": "下"}
_LANDINGS = {"left_of": "left", "right_of": "right", "front_of": "front", "behind": "back",
             "above": "up", "below": "down"}
_EXTRA = {
    "back": r"\b(?:rear(?:most)?|behind|backward[s]?)\b",
    "front": r"\b(?:foremost|forward[s]?)\b",
    "up": r"\b(?:top(?:most)?|above|upper(?:most)?|higher|highest)\b|高(?:的|那|处|点)|最高",
    "down": r"\b(?:bottom(?:most)?|below|lower(?:most)?|lowest|under(?:neath)?)\b|低(?:的|那|处|点)|最低",
}
# Require a spatial word or a standalone answer. Incidental letters such as
# 前/后 in temporal connectives, and "right" in "all right", convey no direction.
_AXIS = {
    key: re.compile(
        rf"{zh}(?:边|侧|面|方|端|半|部|头|排|手[边侧])|(?:最(?:靠|偏)?|靠|偏|往|向|[移改换][到成为在]){zh}"
        rf"|^{zh}(?:的|那个)?$|\b{key}(?:most|ward[s]?|[- ]hand)\b"
        rf"|\b{key}[- ](?:one[s]?|side|half|of|first)\b|\b(?:the|my|your|its|far|on|at|in|to|towards?) {key}\b"
        rf"|^{key}$|" + _EXTRA.get(key, r"(?!)"),
        re.I,
    )
    for key, zh in _AXES.items()
}
_OTHER_RANKS = {
    "middle": r"中间|正中|中央|居中|中心|\b(?:middle|cent(?:er|re)|central)\b",
    "nearest": r"最近|最靠近|最接近|\b(?:nearest|closest)\b",
    "farthest": r"最远|\b(?:farthest|furthest)\b",
}
_VETO = re.compile(
    r"不(?:是|选|要|能|可|准|想|用|许|行)(?![，,。.!！])|不要|勿|禁止|并非|而非|都不|全不"
    r"|\b(?:not|never|neither|without|except|instead of|rather than|no(?!\s*[,!.]))\b",
    re.I,
)
_GROUP = re.compile(
    r"所有|全部|都|全体|全[拿抓放搬移删改换选清]|每[一件个只种支]|各[个件只]|一并|全数|它们|这些|那些"
    r"|\b(?:all(?!\s+right)|every|each|both|them|these|those)\b",
    re.I,
)
_HALF = re.compile(r"[左右前后]半|\bhalf\b")
_SUPERLATIVE = re.compile(r"最(?:靠|偏)?[左右前后]|\b(?:[a-z]+most|far (?:left|right|back|front))\b")
_CANDIDATE = re.compile(r"[那这][个只件根款支把瓶项颗]|[边面侧方]的\s*$|\bones?\b")
_TABLE = re.compile("|".join(rf"\b{word}\b" if word.isascii() else word for word in TABLE_REFERENCE_TOKENS))


def _attests(text: str, key: str) -> bool:
    # Require one unambiguous axis. In particular a second direction must
    # not silently disappear in a change supporting just one predicate.
    if _NEGATIVE_SCOPE.search(text) or _VETO.search(text) or any(w in text for w in _CORNERS):
        return False
    matches = {
        axis for axis, pattern in _AXIS.items()
        if pattern.search(text) or any(word in text for word in _HALVES.get(axis, ()))
    }
    matches.update(rank for rank, pattern in _OTHER_RANKS.items() if re.search(pattern, text))
    return not matches if key == "all" else matches == {key}


def direction_attested(text: str, relation: str) -> bool:
    """Check one directional landing or axis against the user's exact quote."""
    text = text.casefold().strip(" ，。,!.！")
    axis = _LANDINGS.get(relation, relation)
    return bool(axis in _AXES and not (_CANDIDATE.search(text) or bare_comparison(text)) and _attests(text, axis))


def selection_attested(text: str, value: str, *, supported_pair: bool = False) -> bool:
    """Check only the proposed value, including its frame and group scope."""
    text = text.casefold().strip(" ，。,!.！")
    if value == "all":
        from .amendments import _group_extent

        # An English s-suffix opens a schema choice. It is not sufficient
        # on its own to authorize reusing an action on every instance.
        eligible, count = _group_extent(text)
        return bool(eligible and (count or _GROUP.search(text)) and _attests(text, value))
    if value in _OTHER_RANKS:
        return _attests(text, value)
    if value in {"highest", "lowest"}:
        return _attests(text, "up" if value == "highest" else "down")
    table = value.startswith("table_")
    axis = value.removeprefix("table_") if table else value.removesuffix("most")
    if axis not in _HALVES or not _attests(text, axis):
        return False
    # A table half is not an extremum among candidates. An explicit
    # superlative still ranks objects when the table is also mentioned.
    half = bool(_HALF.search(text))
    extreme = bool(_SUPERLATIVE.search(text))
    named_table = bool(_TABLE.search(text))
    if table:
        return not extreme and (half or named_table)
    # Repeating a shared support is compatible with comparing two members.
    # An explicit region ("left side of the table") remains a region.
    if supported_pair and named_table and not half and value == axis + "most":
        support = _TABLE.search(text)
        after = text[support.end():].lstrip()
        before = text[:support.start()].strip()
        if after.startswith("上") or re.search(r"\b(?:on|from)\s+(?:(?:this|that|the)\s+)?$", before + " "):
            return True
    return value == axis + "most" and not half and (not named_table or extreme)
