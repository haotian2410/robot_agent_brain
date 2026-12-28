"""A single evidence ledger per utterance. The readout alone chooses an edit type.

Character spans are not rewritten. Match aliases before attributes, physical
measurements before directions, then attach remaining qualifiers to one role.
Only closed grammatical material can go unused. The same ledger follows C+D.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from functools import cached_property

from robot_agent_brain.semantics.spatial_phrases import TABLETOP_REGION_PHRASES

from .edit_arguments import (
    BARE_PLACEMENT,
    FORM,
    NEW_OBJECT,
    ONE_MORE,
    PREFACE,
    REGION,
    SPATIAL,
    Arguments,
    noun_index,
    roles,
)
from .measurements import Metric, scan
from .parser import Abstain
from .words import (
    AREA,
    COLOR,
    FILL,
    PRED,
    REL,
    SELECT,
    TABLES,
    Role,
    Span,
    _mask,
    _norm,
    hex_of,
    key,
    matches,
    vocabulary,
)

TABLE = vocabulary((*TABLES, "desktop", "workbench", "桌面上"))
REGION_NAMES = {v: k for k, v in AREA.items()}
SHARED = {
    key(p): REGION_NAMES.get(zone, zone)
    for phrases, zone in TABLETOP_REGION_PHRASES
    for p in phrases
}
SPOTS = {
    **SPATIAL,
    **SHARED,
    "居中": "center",
    "正中心": "center",
    "最中间": "center",
    "东": "right",
    "西": "left",
    "北": "front",
    "南": "behind",
    "east": "right",
    "west": "left",
    "north": "front",
    "south": "behind",
    "closest": "nearest",
    "nearest": "nearest",
    "farthest": "farthest",
    "furthest": "farthest",
    "最近": "nearest",
    "最远": "farthest",
    "最靠近": "nearest",
    "最接近": "nearest",
    "最远离": "farthest",
    "正左边": "left",
    "正右边": "right",
    "正左方": "left",
    "正右方": "right",
    "正前面": "front",
    "正后面": "behind",
    "靠左": "left",
    "靠右": "right",
    "偏左": "left",
    "偏右": "right",
    "靠前": "front",
    "靠后": "behind",
    "一侧": "near",
    "边儿上": "near",
    "边上": "near",
    "身边": "near",
    "left half": "left",
    "right half": "right",
    "front half": "front",
    "back half": "behind",
}
SIDE = vocabulary(SPOTS)
PREDICATES = {
    **PRED,
    "move": vocabulary(
        [
            "移至",
            "移动至",
            "移到",
            "挪至",
            "挪到",
            "移动",
            "平移",
            "挪动",
            "移",
            "挪",
            "shift",
            "move",
            "slide",
            "reposition",
            "relocate",
        ]
    ),
    "update_properties": re.compile(
        PRED["update_properties"].pattern + "|换(?=\\s*$|\\s*(?:色|颜色|成|为))",
        re.IGNORECASE,
    ),
}
# Only the already chosen edit's argument delimiters are used. A noun with
# a numeral or a mixed clause is never dropped by the courtesy filter.
INTRO = re.compile(
    r"^\s*(?:(?:请问|请)?(?:能不能|可不可以|能否|可以|能|可否)(?:麻烦|请|帮忙|帮我|替我|劳烦)(?:你|您)?(?:一下)?"
    r"|(?:麻烦|劳烦|劳驾|请)(?:您|你)?(?:帮忙|帮我|替我)?(?:一下)?(?:了)?"
    r"|(?:我)?(?:想要|想|希望|要)|(?:could|can|would|will) you(?: please)?\b"
    r"|i(?:\s+would|'d)\s+like(?:\s+to)?\b|(?:please|kindly)\b)",
    re.IGNORECASE,
)
END = re.compile(
    r"(?:[,，。!！\s]*(?:谢谢(?:你|您|啦|了)?|多谢|辛苦了|麻烦了|拜托了|thanks(?: a lot)?|thank you|please|就行了?|就可以了?|就好|可以吗|行吗|好吗))[\s,，。.!！?？]*$",
    re.IGNORECASE,
)
OTHER = vocabulary(
    (
        "另一个",
        "另一个的",
        "另外一个",
        "另一",
        "其余的",
        "余下",
        "剩下的",
        "the other",
        "the remaining",
        "the rest of",
    )
)
EXCEPT = vocabulary(
    (
        "除了",
        "除去",
        "排除",
        "以外",
        "之外",
        "except",
        "excluding",
        "other than",
        "apart from",
    )
)
# Do not match a plural, a comparative or an ordinal as a singular determiner.
SINGLE = re.compile(
    r"(?<![\d一二两三四五六七八九十])(?:这|那)?(?:[一1]?[个只支颗件块条张本根枚粒台辆盏座朵枝罐棵片]|[一1]把)"
)
COUNT_WORD = re.compile(r"\b(?:one|a|an|single)\b")
MOTION = re.compile(
    r"(?:从原位|过去|位置|地方|去|至)|\b(?:over|across)\b", re.IGNORECASE
)
# A second predicate cannot be hidden in an unparsed string. Permit a
# disfluent recoloring phrase only if it contains no competing value.
_RESTATE = re.compile(r"^\s*(?:个?颜色|一下)?[\s,，、]*$")
_META = re.compile(
    r"位置(?:是|为)?|处|就行|即可|一下子|(?:\bjust\b|\bfor me\b)", re.IGNORECASE
)
_DISTANCE_WORDS = re.compile(
    r"两者|两物体|二者|从上面看|正(?=[\s])|之间|相距|间隔|相隔|距离|保持|留出|为|离|距|处|相差|往|向|\b(?:apart|from|to|of|by|with|between|a|distance|away)\b",
    re.IGNORECASE,
)
_ENGLISH = re.compile("[\u3400-\u9fff]")


def direction(mark):
    return SPOTS[key(mark.key)]


def blank(text, regexp):
    return regexp.sub(lambda m: " " * len(m[0]), text)


def courtesy(text):
    """Permit a request frame, never a question simply ending in a question mark."""
    text = blank(text, END)
    m = INTRO.match(text)
    if m:
        text = blank(text, INTRO)
        if re.search(r"能不能|可不可以|能否|可否|可以|能|you\b", m[0]):
            text = blank(text, re.compile(r"(?:[吗么][?？]?|[?？])\s*$"))
    return text


@dataclass(frozen=True)
class Fields(Arguments):
    metric: Metric = field(default_factory=Metric)
    displacement: str | None = None
    selection_reference: str | None = None


@dataclass(frozen=True)
class ColorClaim:
    """A restriction on one already identified role, never an edit grant."""

    binding: str
    name: str
    literal: str


class Ledger:
    def __init__(self, source, names, trace):
        self.source = source
        self.names = names
        self.phrase = _norm(source.strip())
        self.trace = trace
        self.evidence_ids = ()
        self.passed_plan = None
        self.color_claims = ()
        self.attributed_operation = None

    @cached_property
    def nouns(self):
        return self.names.extract(courtesy(self.phrase))

    @cached_property
    def gaps(self):
        return _mask(courtesy(self.phrase), self.nouns)

    @cached_property
    def metrics(self):
        return scan(self.gaps, self.source.strip())

    @cached_property
    def others(self):
        return matches(OTHER, self.gaps)

    @cached_property
    def exclusions(self):
        return matches(EXCEPT, self.gaps)

    @cached_property
    def empty(self):
        """Only a state modifier can constrain a container.

        Measurement spans are already owned. A substring of a longer
        predicate is not a separate adjective. Use the UD analysis already
        collected at the boundary, never ask for another parse on fallback.
        If boundaries are ambiguous keep the constraint and fail closed.
        """
        marks = matches(FORM, _mask(self.gaps, self.metrics.marks))
        if not marks:
            return []
        predicates = [
            (t["start"], t["end"])
            for t in self.trace.get("ud", {}).get("tokens", ())
            if t["pos"] == "VERB"
            and not any(n.start < t["end"] and n.end > t["start"] for n in self.nouns)
        ]
        return [
            m
            for m in marks
            if not any(
                a <= m.start and m.end <= b and b - a > m.end - m.start
                for a, b in predicates
            )
        ]

    @cached_property
    def colors(self):
        return matches(COLOR, self.gaps)

    def slots(self, op, tokens):
        if op not in PREDICATES or not tokens:
            raise Abstain("invalid_operation")
        if self.others or self.exclusions:
            raise Abstain("requires_exclusion")
        nouns = self.nouns
        if len(nouns) not in (1, 2):
            raise Abstain("non_single_role")
        if self.metrics.issue:
            raise Abstain(self.metrics.issue)
        metric = self.metrics.metric
        work = _mask(courtesy(self.phrase), nouns)
        surfaces = matches(TABLE, work)
        work = _mask(work, surfaces + self.colors + list(self.metrics.marks))
        sides = matches(SIDE, work)
        if metric.length:
            # "by" introducing a measured displacement has no landmark.
            sides = [
                s
                for s in sides
                if not (
                    s.key == "by"
                    and any(
                        m.start >= s.end and not work[s.end : m.start].strip()
                        for m in self.metrics.marks
                    )
                )
            ]
        work = _mask(work, sides)
        verbs = matches(PREDICATES[op], work)
        if op == "update_properties":
            if any(v.key not in ("color", "colour") for v in verbs):
                verbs = [v for v in verbs if v.key not in ("color", "colour")]
            if len(verbs) == 2 and _RESTATE.fullmatch(
                self.phrase[verbs[0].end : verbs[1].start]
            ):
                work = _mask(work, [verbs[0]])
                verbs = verbs[1:]
        self.trace.update(
            mentions=list(map(asdict, nouns)),
            attributes=list(map(asdict, self.colors)),
            spatial=list(map(asdict, sides)),
            predicates=list(map(asdict, verbs)),
        )
        if len(verbs) != 1:
            raise Abstain("not_one_predicate")
        verb = verbs[0]
        if any(
            t.pos in ("NOUN", "PROPN")
            and "Number=Plur" in t.features
            and any(t.overlaps(n) for n in nouns)
            and key(t.key) not in self.names.titles
            for t in tokens
        ):
            raise Abstain("plural_patient")
        work = _mask(work, verbs)
        if any(
            t.dep in {"parataxis", "conj"}
            and t.pos in {"VERB", "AUX"}
            and work[t.start : t.end].strip()
            and not FILL.fullmatch(work[t.start : t.end])
            for t in tokens
        ):
            raise Abstain("another_verb")
        selection = relation = region = delta = rank = None
        source_table = bool(surfaces)
        initial = None
        english = not _ENGLISH.search(self.phrase)
        if op == "move":
            if len(surfaces) > 2 or len(sides) > 2:
                raise Abstain("multiple_spatial_scopes")
            # One patient precedes any landmark. The landmark must occur after the motion.
            target = 0
            if len(nouns) == 2 and nouns[1].start < verb.end:
                raise Abstain("ambiguous_motion_roles")
            pivot = nouns[target]
            source_table = any(t.end <= pivot.start for t in surfaces)
            table_goal = any(t.start >= pivot.end for t in surfaces)
            qualifiers = [
                s
                for s in sides
                if s.end <= pivot.start
                and (
                    s.end <= verb.start
                    or english
                    and s.key.endswith("most")
                    or "的" in self.phrase[s.end : pivot.start]
                )
            ]
            if qualifiers:
                selection = SELECT.get(direction(qualifiers[0]))
                if len(qualifiers) != 1 or not selection:
                    raise Abstain("unclear_source_selector")
            goals = [s for s in sides if s not in qualifiers]
            if metric.point:
                if goals or len(nouns) != 1:
                    raise Abstain("conflicting_destination")
                relation = "on"
            else:
                if len(goals) != 1:
                    raise Abstain("missing_motion_goal")
                side = goals[0]
                rel = direction(side)
                if len(nouns) == 2:
                    if table_goal or rel not in REL:
                        raise Abstain("ambiguous_destination")
                    if not english and side.start < nouns[1].end:
                        raise Abstain("unclear_anchor")
                    if english and side.end > nouns[1].start:
                        raise Abstain("unclear_anchor")
                    relation = REL[rel]
                elif metric.length:
                    if metric.basis or rel not in REL or rel == "near" or table_goal:
                        raise Abstain("ambiguous_displacement")
                    delta = "back" if rel == "behind" else rel
                else:
                    if not table_goal or rel in ("near", "nearest", "farthest"):
                        raise Abstain("missing_table_reference")
                    relation = "on"
                    region = AREA.get(rel, rel)
            work = blank(work, MOTION)
        else:
            if len(surfaces) > 1 or len(sides) > 1:
                raise Abstain("multiple_spatial_scopes")
            rel = direction(sides[0]) if sides else None
            if metric.touching and not sides and op == "add" and len(nouns) == 2:
                sides = list(self.metrics.marks)
                rel = "near"
            if (
                len(nouns) == 2
                and rel in ("nearest", "farthest")
                and sides[0].end <= nouns[0].start
                and not english
                and "的" in self.phrase[nouns[0].end : nouns[1].start]
            ):
                target = 1
            else:
                target = roles(op, verb, nouns, sides, surfaces, self.phrase)
            if op == "add":
                if verb.key in BARE_PLACEMENT and not NEW_OBJECT.search(work):
                    raise Abstain("creation_not_explicit")
                pre = matches(PREFACE, work)
                if pre:
                    if len(pre) != 1 or pre[0].end > verb.start:
                        raise Abstain("unresolved_sequence")
                    work = _mask(work, pre)
                if self.empty:
                    if (
                        len(self.empty) != 1
                        or noun_index(self.empty[0], nouns, tokens) != target
                    ):
                        raise Abstain("unsupported_state_scope")
                    initial = "empty"
                    work = _mask(work, self.empty)
                if len(nouns) == 2:
                    if rel not in REL or metric.point:
                        raise Abstain("unresolved_relation")
                    relation = REL[rel]
                else:
                    if rel in {"near", "nearest", "farthest"} or (metric.point and rel):
                        raise Abstain("missing_anchor")
                    if (
                        sides
                        and not surfaces
                        and not (
                            sides[0].end <= verb.start
                            and REGION.search(self.phrase[: sides[0].start])
                        )
                    ):
                        raise Abstain("missing_table_reference")
                    relation = "on"
                    region = AREA.get(rel, rel)
                work = ONE_MORE.sub("one", work)
            elif len(nouns) == 2:
                if rel in ("nearest", "farthest"):
                    rank = rel
                    work = re.sub(r"距离?|离|\bto\b", "", work)
                elif rel in REL:
                    relation = REL[rel]
                else:
                    raise Abstain("unresolved_relation")
            elif rel:
                selection = SELECT.get(rel)
                if not selection:
                    raise Abstain("missing_anchor")
                if (
                    surfaces
                    and verb.end <= surfaces[0].start < sides[0].end < nouns[0].start
                ):
                    work = re.sub(r"放在(?=\s+的)", "", work)
        if op not in {"move", "add"} and metric != Metric():
            raise Abstain("unexpected_measurement")
        if (
            metric.length
            and not delta
            and (
                relation not in ("left_of", "right_of", "front_of", "behind")
                or not metric.basis
            )
        ):
            raise Abstain("distance_without_basis")
        if metric.touching and (op != "add" or relation not in REL.values()):
            raise Abstain("contact_unsupported")
        if metric.length:
            work = blank(work, _DISTANCE_WORDS)
        attrs, paint = self._attributes(op, target, verb, tokens)
        if english and self.colors and op != "update_properties":
            for c in self.colors:
                bridge = self.phrase[nouns[-1].end : c.start]
                if re.fullmatch(r"\s*(?:painted|colou?red)\s+", bridge):
                    work = _mask(work, [Span(nouns[-1].end, c.start, bridge)])
        # A closed residue check is intentionally independent of domain selection.
        # Unknown conditions, negation, extra verbs and plurals remain visible.
        if len(SINGLE.findall(work)) + len(COUNT_WORD.findall(work)) > len(nouns):
            raise Abstain("multiple_determiners")
        work = SINGLE.sub(" ", work)
        residue = FILL.sub("", _META.sub("", work)).strip()
        if residue:
            self.trace["unresolved"] = residue
            raise Abstain("unaccounted_modifier")
        anchor = None
        if len(nouns) == 2:
            n = 1 - target
            anchor = Role(nouns[n].key, attrs[n], table=bool(surfaces) and op == "add")
        return Fields(
            op,
            Role(nouns[target].key, attrs[target], selection, source_table),
            paint,
            anchor,
            relation,
            region,
            initial,
            metric,
            delta,
            rank,
        )

    def _attributes(self, op, target, verb, tokens):
        nouns = self.nouns
        paint = None
        attrs = [None] * len(nouns)
        claims = []
        for mark in self.colors:
            if op == "update_properties" and mark.start >= max(verb.end, nouns[-1].end):
                if paint:
                    raise Abstain("multiple_new_colors")
                paint = hex_of(mark.key)
                claims.append(ColorClaim("paint", nouns[target].key, mark.key))
            else:
                # Post-nominal restrictive attributes, e.g. 'the one in red'.
                if (
                    nouns[-1].end <= mark.start
                    and op != "update_properties"
                    and re.fullmatch(
                        r"\s*(?:painted|colou?red|in)\s+",
                        self.phrase[nouns[-1].end : mark.start],
                    )
                ):
                    pos = len(nouns) - 1
                elif (
                    len(nouns) == 1
                    and nouns[0].end <= mark.start
                    and (op != "add" and mark.end <= verb.start)
                ):
                    pos = 0
                else:
                    pos = noun_index(mark, nouns, tokens)
                if attrs[pos] is not None:
                    raise Abstain("ambiguous_color_scope")
                attrs[pos] = hex_of(mark.key)
                binding = "target" if pos == target else "reference"
                claims.append(ColorClaim(binding, nouns[pos].key, mark.key))
        if op == "update_properties" and not paint:
            raise Abstain("missing_paint")
        # Keep the whole assignment, or none of it. If a later constraint
        # forces fallback, the transaction can verify roles without re-parsing.
        self.color_claims = tuple(claims)
        self.attributed_operation = op
        return attrs, paint
