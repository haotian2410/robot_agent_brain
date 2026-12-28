"""One UD parse. Only extract slots for the operation already selected by the head.

The recognizer never votes on a different domain or invents a missing object.
Keep every supplied modifier accountable; residue exits to the ordinary planner.
"""

from __future__ import annotations
from dataclasses import dataclass, asdict
from collections import defaultdict
import re
from stanza_slots import Span, Abstain, _norm, _mask, _DIR, _COLORS
from robot_agent_brain.scene.colors import ColorResolver, PALETTE, ALIASES


def vocabulary(terms):
    def word(t):
        pattern = r"[\s_-]+".join(map(re.escape, re.split(r"[\s_-]+", t)))
        return r"(?<![a-z0-9])" + pattern + r"(?![a-z0-9])" if t.isascii() else pattern

    return re.compile("|".join(word(t) for t in sorted(terms, key=lambda t: (-len(t), t))), re.I)


def matches(pattern, text):
    return [Span(m.start(), m.end(), m[0]) for m in pattern.finditer(text)]


def key(s):
    return re.sub(r"[\s_-]+", " ", _norm(s.strip()))


class Names:
    def __init__(self, catalog):
        self.revision = catalog.revision
        self.aliases = defaultdict(set)
        self.titles = defaultdict(set)
        self.tags = defaultdict(set)
        self.by_key = {m.asset_key: m for m in catalog.models}
        for m in catalog.models:
            for table, strings in (
                (self.titles, (m.name, m.display_name, m.display_name_chinese)),
                (self.aliases, m.aliases),
                (self.tags, m.tags),
            ):
                for word in strings:
                    if not word:
                        continue
                    k = key(word)
                    if not k or k in TABLES or k in COLORS or k in ("object", "东西", "物品", "物体"):
                        continue
                    if table is self.tags and (len(k) < 2 or k in (m.category,)):
                        continue
                    table[k].add(m.asset_key)
        self.terms = set(self.titles) | set(self.aliases)
        self.names = vocabulary(self.terms)
        # Only match tags outside name spans. A color in a compound title is
        # never a paint instruction, nor is a tag a new catalog asset.
        self.forms = vocabulary(set(self.tags) - self.terms)

    def extract(self, phrase):
        names = matches(self.names, phrase)
        extra = matches(self.forms, _mask(phrase, names))
        return sorted(names + extra, key=lambda s: s.start)

    def options(self, term, *, creating=False):
        t = key(term)
        ids = self.titles.get(t) or self.aliases.get(t) or (() if creating else self.tags.get(t, ()))
        return [self.by_key[k] for k in sorted(ids)]


TABLES = (
    "工作台",
    "桌面",
    "桌子",
    "桌上",
    "台面",
    "桌",
    "tabletop",
    "work surface",
    "table",
    "desk",
    "worktop",
)
TABLE = vocabulary(TABLES)
COLORS = {**{k: v for k, v in _COLORS.items() if v in PALETTE}, **ALIASES, **{k: k for k in PALETTE}}
COLOR = re.compile(r"#[0-9a-f]{6}(?:[0-9a-f]{2})?(?![0-9a-z])|" + vocabulary(COLORS).pattern, re.I)


def hex_of(term):
    return ColorResolver.resolve(COLORS.get(term, term))


DIRECTION = {k: v for k, v in _DIR.items() if v in ("left", "right", "behind", "front", "near")}
DIRECTION.update(
    {
        "中间": "center",
        "中央": "center",
        "正中": "center",
        "正中央": "center",
        "正中间": "center",
        "中心": "center",
        "centre": "center",
        "center": "center",
        "middle": "center",
        "front left": "left_front",
        "front right": "right_front",
        "back left": "left_back",
        "back right": "right_back",
        "rear right": "right_back",
        "rear left": "left_back",
        "left front": "left_front",
        "right front": "right_front",
        "left rear": "left_back",
        "right rear": "right_back",
        "upper left": "left_front",
        "upper right": "right_front",
        "lower left": "left_back",
        "lower right": "right_back",
        "top left": "left_front",
        "top right": "right_front",
        "bottom left": "left_back",
        "bottom right": "right_back",
    }
)
for horizontal, h in (("左", "left"), ("右", "right")):
    for vertical, v in (("前", "front"), ("后", "back"), ("上", "front"), ("下", "back")):
        for suf in ("", "侧", "方", "角", "角落"):
            DIRECTION[horizontal + vertical + suf] = h + "_" + v
SIDE = vocabulary(DIRECTION)
REL = {"left": "left_of", "right": "right_of", "front": "front_of", "behind": "behind", "near": "near"}
SELECT = {
    "left": "leftmost",
    "right": "rightmost",
    "front": "frontmost",
    "behind": "backmost",
    "center": "middle",
}
AREA = {"left": "left_half", "right": "right_half", "front": "front_half", "behind": "back_half"}
# Lexemes for delimiting a selected operation's arguments, never for proposing a task.
PRED = {
    "add": vocabulary(
        "新增 添加 增加 添上 放置 放入 放上 加入 摆放 加上 创建 新建 生成 加 添 放 摆 add create insert spawn place put".split()
    ),
    "remove": vocabulary("移除 删除 去掉 删掉 删去 删了 删 清除 去除 remove delete erase clear".split()),
    "update_properties": vocabulary(
        "变成 改为 改成 换成 设为 设成 设置为 设置成 调成 调为 调整为 涂成 涂为 刷成 改色 改 涂 刷 染成 换为 change set color colour recolor recolour paint turn make".split()
    ),
}
DISALLOWED = re.compile(
    r"所有|全都|每个|各个|全部|几个|一些|任意|其余|剩下|其他|另一个|刚[才刚]|刚加|上一步|还是|之前|刚放|那个也|它|这些|那些|再|改回|撤|还原|恢复|换掉|不要|别|没有|不[用要能可想]|禁止|取消|如果|先|然后|接着|继续|一对|一批|多个|这批|一共|是否|多少|有没有|吗[?。]?$|了吗|[?？]$|\b(?:all|both|every|each|other|another|few|it|them|those|these|that one|then|again|previous|last|instead|also|undo|except|if|when|don't|not|never|did|was|has|how many|which|why|already|after|before)\b",
    re.I,
)
POLITE = re.compile(r"^(?:(?:could|can|would|will) you(?: please)?\b|请问能否|能不能请|能否请)", re.I)
# These closed-class words can remain after all content words have been assigned.
FILL = re.compile(
    r"(?:全新|请|帮忙|帮我|給我|给我|麻烦|替我|为我|帮|我|给|在|往|把|将|到|向|从|上|的|中|场景|里|里边|一个|一[把件支根只颗台个枚个本块辆瓶张]|1[把件支根只颗台个枚本块辆瓶张]|个|这|那|最|吧|一下|下|呢|呀|新|好|就|颜色|色彩|色|为|成|是|改为|改成|设置为|设置成|调成)|\b(?:please|single|me|a|an|the|one|of|at|to|in|on|into|onto|from|for|my|your|its|this|that|there|as|new|side|corner|color|colour|scene|object|now)\b|(?:'s\b)|[\s,，。.!！、]",
    re.I,
)


@dataclass(frozen=True)
class Role:
    name: str
    color: str | None = None
    selection: str | None = None
    table: bool = False


@dataclass(frozen=True)
class Slots:
    operation: str
    target: Role
    paint: str | None = None
    reference: Role | None = None
    relation: str | None = None
    region: str | None = None

    def public(self):
        return asdict(self)


def _attachment(s, tokens, names):
    """Follow an attributive UD modifier when it reaches a noun in the same phrase."""
    by_id = {t.number: t for t in tokens}
    starts = [t for t in tokens if t.overlaps(s)]
    for node in starts:
        for _ in range(3):
            if node.dep not in {"amod", "nmod", "compound", "acl", "det", "case"}:
                break
            node = by_id.get(node.head)
            if not node:
                break
            for i, n in enumerate(names):
                if n.overlaps(node) and not any(s.end <= x.start < n.start for x in names):
                    return i
    return None


def decode(operation, text, tokens, names, trace):
    phrase = _norm(text.strip())
    if not tokens or operation not in PRED:
        raise Abstain("invalid_operation")
    work = phrase
    courtesy = POLITE.match(work)
    if courtesy:
        work = " " * courtesy.end() + work[courtesy.end() :]
        work = re.sub(r"[?？]$", " ", work)
    if DISALLOWED.search(work):
        raise Abstain("context_quantity_or_disallowed")
    if any(t.pos in ("NOUN", "PROPN") and "Number=Plur" in t.features for t in tokens):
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
    if len(predicates) > 1 and operation == "update_properties":
        # English 'the color of' is an attribute noun, not a second change.
        predicates = [
            s
            for s in predicates
            if s.key not in {"color", "colour"}
            or not any(q.key not in {"color", "colour"} for q in predicates)
        ]
    trace.update(
        mentions=[asdict(t) for t in nouns],
        attributes=[asdict(t) for t in colors],
        spatial=[asdict(t) for t in sides],
        predicates=[asdict(t) for t in predicates],
    )
    if len(predicates) != 1:
        raise Abstain("not_one_predicate")
    verb = predicates[0]
    rest = _mask(rest, predicates)
    if len(nouns) not in (1, 2) or len(surfaces) > 1:
        raise Abstain("non_single_role")
    if operation == "add":
        rest = re.sub(r"^\s*i(?:\s+would|'d)\s+like\s+to\b", " ", rest)
        rest = re.sub(r"\bone\s+more\b", " ", rest)
    # A relative locative may qualify the noun, but cannot supply a second action.
    if operation in ("remove", "update_properties") and len(nouns) == 1 and surfaces and sides:
        if verb.end <= surfaces[0].start < sides[0].end < nouns[0].start:
            rest = re.sub(r"放在(?=\s+的)", " ", rest)
    if FILL.sub("", rest).strip():
        raise Abstain("unaccounted_modifier")
    if any(
        t.dep in {"parataxis", "conj"}
        and t.pos in ("VERB", "AUX")
        and not t.overlaps(verb)
        and not any(t.overlaps(n) for n in nouns + colors + sides)
        for t in tokens
    ):
        raise Abstain("another_verb")
    if len(sides) > 1:
        raise Abstain("multiple_spatial_scopes")
    # Place/put by itself cannot authorize materializing an absent asset.
    if operation == "add" and verb.key in {"放", "放置", "放入", "摆放", "摆", "放上", "put", "place"}:
        if not re.search(r"新|\bnew\b", rest):
            raise Abstain("creation_not_explicit")
    target = 0
    if len(nouns) == 2:
        if len(sides) != 1 or surfaces:
            raise Abstain("incomplete_binary_relation")
        if operation == "add":
            if nouns[0].end <= verb.start and sides[0].end <= verb.start:
                target = 1
            elif nouns[0].end <= verb.start and sides[0].start >= verb.end:
                target = 0
            elif verb.end <= nouns[0].start:
                target = 0 if sides[0].start >= nouns[0].end else 1
            else:
                raise Abstain("unclear_anchor")
        else:
            target = 1 if not phrase.isascii() else 0
    attrs = [None] * len(nouns)
    paint = None
    for col in colors:
        if operation == "update_properties" and col.start > nouns[-1].end and col.start >= verb.end:
            if paint:
                raise Abstain("multiple_new_colors")
            paint = hex_of(col.key)
            continue
        aligned = _attachment(col, tokens, nouns)
        k = next((i for i, n in enumerate(nouns) if n.start >= col.end), None)
        if k is None or attrs[k] is not None:
            raise Abstain("ambiguous_color_scope")
        if aligned is not None and aligned != k and len(nouns) > 1:
            trace.setdefault("attachment_conflicts", []).append([aligned, k])
            raise Abstain("conflicting_modifier")
        attrs[k] = hex_of(col.key)
    if operation == "update_properties" and paint is None:
        raise Abstain("missing_paint")
    direction = DIRECTION[key(sides[0].key)] if sides else None
    rel = None
    ref = None
    region = None
    sel = None
    if len(nouns) == 2:
        if direction not in REL:
            raise Abstain("unresolved_relation")
        if operation != "add":
            # Only an unambiguous noun/landmark attachment can authorize changing an instance.
            if not (nouns[0].end <= sides[0].start and sides[0].end <= nouns[1].start):
                raise Abstain("unclear_relative_selector")
            if not phrase.isascii() and "的" not in phrase[sides[0].end : nouns[1].start]:
                raise Abstain("unclear_relative_selector")
        rel = REL[direction]
        ref = Role(nouns[1 - target].key, attrs[1 - target])
    elif operation == "add":
        if direction == "near":
            raise Abstain("missing_anchor")
        if sides and not surfaces:
            raise Abstain("missing_table_reference")
        rel = "on"
        region = AREA.get(direction, direction)
    elif direction:
        if direction not in SELECT:
            raise Abstain("missing_anchor")
        sel = SELECT[direction]
    return Slots(
        operation, Role(nouns[target].key, attrs[target], sel, bool(surfaces)), paint, ref, rel, region
    )
