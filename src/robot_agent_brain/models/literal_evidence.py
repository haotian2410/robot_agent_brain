"""Request-local literal evidence for the four fusion U domains.

Compile once per source clause and reuse through schema construction, parsing
and any technical retry. No scene access, cross-request text cache, selection
of referents or assignment of quantities to roles.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
import re

from ..contracts.measured_length import LENGTH, ONES, TENS, number


_ACTOR = re.compile(
    r"(?:^|[，,;；。]|\s|然后|接着|再|由|让|请|用|和|同时|并)(?:请)?(?:使用|用|让)?"
    r"(?:机器人(?:的)?)?([左右])(?:手|臂|机械臂|夹爪)(?!侧|边|旁|上|里|中|的|已|正|握着|抓着|拿着)"
    r"(?=先|再|去|把|将|拿|取|抓|夹|提|搬|放|移|开|关|推|拉|倒|接|递|来|操作|[，,;\s])"
    r"|\b(?:(?:use|using|with|have)\s+(?:(?:the|your|robot's)\s+)?"
    r"(left|right)\s+(?:arm|hand|gripper)\b(?!\s*[- ]?(?:side|holds?|is|holding)\b)"
    r"|(left|right)\s+(?:arm|hand|gripper)\s+(?=pick|grab|take|put|place|open|close))", re.I)


def _actor_hints(text):
    """Ordered explicit agents. A lateral object descriptor is not an arm."""
    hints = []
    for match in _ACTOR.finditer(text):
        if re.search(r"(?:不要|别|不用|禁止|不能|not |never |n't )\s*$", text[:match.start()], re.I):
            continue
        token = next(g for g in match.groups() if g).lower()
        hints.append({"左": "left", "右": "right"}.get(token, token))
    return hints


def _cardinal_literals(text):
    """Quote whole numbers once, without assigning any number to a noun.

    Sizes, angles, distances and object IDs are not group cardinalities.
    """
    words = "|".join((*ONES, *TENS, "hundred"))
    for hit in re.finditer(r"\b(?:" + words + r")(?:[ -](?:" + words + r"))*\b"
                           r"|(?<![a-z.\d])\d+(?![a-z\d]|\.\d)|[零一二两三四五六七八九十百]+", text):
        before, after = text[:hit.start()], text[hit.end():]
        if (re.search(r"(?:[#＃第]|编号|\bid)\s*$", before)
                or re.match(r"\s*(?:号|度|°|%|倍|级|层|degrees?\b)", after)):
            continue
        yield number(hit.group()), after


@dataclass(frozen=True)
class ClauseLiterals:
    instruction: str
    complement: bool = False

    @cached_property
    def references(self):
        from .request_schema import ReferenceGrant
        return ReferenceGrant.from_text(self.instruction, use_relative=True, complement=self.complement)

    @cached_property
    def text(self):
        return self.instruction.partition(" [dialogue_")[0]

    @cached_property
    def _measures(self):
        return tuple(LENGTH.finditer(self.text))

    @cached_property
    def lengths(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(m[0] for m in self._measures))

    @cached_property
    def placement(self):
        """Which optional constraints have *any* source evidence in this clause?

        Keep exact centre, other regions and zero clearance independent.
        Which object and which reference they qualify belongs to the model.
        """
        from ..semantics.spatial_phrases import TABLETOP_CENTER_PHRASES, TABLETOP_REGION_PHRASES
        text = self.text.casefold()
        center = (any(p in text for p in TABLETOP_CENTER_PHRASES)
                  or bool(re.search(r"中[心央部段线]|居中|正中|桌(?:上|面)?中|\b(?:middle|cent(?:er|re|ral))\w*\b", text)))
        region = (center or any(p in text for ps, _ in TABLETOP_REGION_PHRASES for p in ps)
                  or bool(re.search(
                      r"[左右角侧端]|(?:前|后)(?:面|部|边|排|半|段|沿|区|方)|[东西南北](?:半|方|面|部|边|区)|"
                      r"向[东西南北前后]|靠[前后]|半区|边缘|边上|上半|下半|[两二每各一双]边|两[旁头]|"
                      r"\b(?:left|right|front|rear|back|top|bottom|corner|half|side|edge|"
                      r"(?:north|south)?(?:east|west)|north|south)\w*\b", text)))
        contact = bool(re.search(
            r"贴|紧挨|挨着|靠紧|接触|不留|零间|无缝|\b(?:touch\w*|against|flush|adjacent|no gap|contact)\b", text))
        return region, center, contact

    @cached_property
    def quantities(self):
        # Replace lengths, including their units, before looking for the
        # integers used to authorize an inventory or explicit head count.
        start, parts = 0, []
        for match in self._measures:
            parts.append(self.text[start:match.start()])
            start = match.end()
        parts.append(self.text[start:])
        return tuple(_cardinal_literals(" ".join(parts).casefold()))

    @property
    def pools(self):
        return sorted({n for n, _ in self.quantities if n > 1})

    @cached_property
    def single_count(self):
        """Only check an explicit scalar. A range has no single owner or value."""
        text = self.text.casefold()
        if re.search(r"各|每|分别|第|[至～~]|或|至少|至多|\b(each|per|every|between|or|least|most)\b", text):
            return None
        spans = self.quantities
        if len(spans) == 1:
            (n, suffix), = spans
            if re.match(r"\s*[只件颗个根枚把支台本张套瓶辆块盒]|\s+[a-z]", suffix):
                return n
        return None

    @cached_property
    def colors(self) -> tuple[str, ...]:
        from ..semantics.attribute_evidence import color_choices
        return tuple(color_choices(self.text))

    @cached_property
    def allows_color(self):
        return bool(self.colors or re.search(r"色|\bcolou?r\w*\b", self.text, re.I))

    @cached_property
    def _actors_by_clause(self):
        return tuple(tuple(_actor_hints(piece)) for piece in re.split(r"[;；]", self.text) if piece.strip())

    @cached_property
    def mentions_holding(self):
        from ..semantics.robot_language_binding import _IN_HAND
        return bool(_IN_HAND.search(self.text))

    @cached_property
    def actors(self):
        return tuple(arm for part in self._actors_by_clause for arm in part)

    @property
    def assigned_everywhere(self):
        return bool(self.actors) and all(self._actors_by_clause)
