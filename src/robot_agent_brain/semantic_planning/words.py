"""One UD parse. Only extract slots for the operation already selected by the head.

The recognizer never votes on a different domain or invents a missing object.
Keep every supplied modifier accountable; residue exits to the ordinary planner.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import asdict, dataclass

from robot_agent_brain.scene.colors import ALIASES, PALETTE, ColorResolver

from .parser import _COLORS, _DIR, Span, _mask, _norm


def vocabulary(terms):
    def word(t):
        pattern = r"[\s_-]+".join(map(re.escape, re.split(r"[\s_-]+", t)))
        return r"(?<![a-z0-9])" + pattern + r"(?![a-z0-9])" if t.isascii() else pattern

    return re.compile(
        "|".join(word(t) for t in sorted(terms, key=lambda t: (-len(t), t))),
        re.IGNORECASE,
    )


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
                    if (
                        not k
                        or k in TABLES
                        or k in COLORS
                        or k in ("object", "东西", "物品", "物体")
                    ):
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
        ids = (
            self.titles.get(t)
            or self.aliases.get(t)
            or (() if creating else self.tags.get(t, ()))
        )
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
COLORS = {
    **{k: v for k, v in _COLORS.items() if v in PALETTE},
    **ALIASES,
    **{k: k for k in PALETTE},
}
COLOR = re.compile(
    r"#[0-9a-f]{6}(?:[0-9a-f]{2})?(?![0-9a-z])|" + vocabulary(COLORS).pattern,
    re.IGNORECASE,
)


def hex_of(term):
    return ColorResolver.resolve(COLORS.get(term, term))


DIRECTION = {
    k: v for k, v in _DIR.items() if v in ("left", "right", "behind", "front", "near")
}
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
    for vertical, v in (
        ("前", "front"),
        ("后", "back"),
        ("上", "front"),
        ("下", "back"),
    ):
        for suf in ("", "侧", "方", "角", "角落"):
            DIRECTION[horizontal + vertical + suf] = h + "_" + v
SIDE = vocabulary(DIRECTION)
REL = {
    "left": "left_of",
    "right": "right_of",
    "front": "front_of",
    "behind": "behind",
    "near": "near",
}
SELECT = {
    "left": "leftmost",
    "right": "rightmost",
    "front": "frontmost",
    "behind": "backmost",
    "center": "middle",
}
AREA = {
    "left": "left_half",
    "right": "right_half",
    "front": "front_half",
    "behind": "back_half",
}
# Lexemes for delimiting a selected operation's arguments, never for proposing a task.
PRED = {
    "add": vocabulary(
        [
            "新增",
            "添加",
            "增加",
            "添上",
            "放置",
            "放入",
            "放上",
            "加入",
            "摆放",
            "加上",
            "创建",
            "新建",
            "生成",
            "加",
            "添",
            "放",
            "摆",
            "add",
            "create",
            "insert",
            "spawn",
            "place",
            "put",
        ]
    ),
    "remove": vocabulary(
        [
            "移除",
            "删除",
            "去掉",
            "删掉",
            "删去",
            "删了",
            "删",
            "清除",
            "去除",
            "remove",
            "delete",
            "erase",
            "clear",
        ]
    ),
    "update_properties": vocabulary(
        [
            "变成",
            "改为",
            "改成",
            "换成",
            "设为",
            "设成",
            "设置为",
            "设置成",
            "调成",
            "调为",
            "调整为",
            "涂成",
            "涂为",
            "刷成",
            "改色",
            "改",
            "涂",
            "刷",
            "染成",
            "换为",
            "change",
            "set",
            "color",
            "colour",
            "recolor",
            "recolour",
            "paint",
            "turn",
            "make",
        ]
    ),
}
DISALLOWED = re.compile(
    r"所有|全都|每个|各个|全部|几个|一些|任意|其余|剩下|其他|另一个|刚[才刚]|刚加|上一步|还是|之前|刚放|那个也|它|这些|那些|再|改回|撤|还原|恢复|换掉|不要|别|没有|不[用要能可想]|禁止|取消|如果|先|然后|接着|继续|一对|一批|多个|这批|一共|是否|多少|有没有|吗[?。]?$|了吗|[?？]$|\b(?:all|both|every|each|other|another|few|it|them|those|these|that one|then|again|previous|last|instead|also|undo|except|if|when|don't|not|never|did|was|has|how many|which|why|already|after|before)\b",
    re.IGNORECASE,
)
POLITE = re.compile(
    r"^(?:(?:could|can|would|will) you(?: please)?\b|请问能否|能不能请|能否请)",
    re.IGNORECASE,
)
# These closed-class words can remain after all content words have been assigned.
FILL = re.compile(
    r"(?:全新|请|帮忙|帮我|給我|给我|麻烦|替我|为我|帮|我|给|在|往|把|将|到|向|从|上|的|中|场景|里|里边|一个|一[把件支根只颗台个枚个本块辆瓶张]|1[把件支根只颗台个枚本块辆瓶张]|个|这|那|最|吧|一下|下|呢|呀|新|好|就|颜色|色彩|色|为|成|是|改为|改成|设置为|设置成|调成)|\b(?:please|single|me|a|an|the|one|of|at|to|in|on|into|onto|from|for|my|your|its|this|that|there|as|new|side|corner|color|colour|scene|object|now)\b|(?:'s\b)|[\s,，。.!！、]",
    re.IGNORECASE,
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
                if n.overlaps(node) and not any(
                    s.end <= x.start < n.start for x in names
                ):
                    return i
    return None
