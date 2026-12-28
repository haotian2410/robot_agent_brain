"""Second round. Preserve uncertainty for class aliases and visibility.

The generated lexicon is never consumed directly. Restrict to reviewed generic
terms. A proposed alias cannot authorize creation or remove a missing modifier.
"""

from __future__ import annotations

import re
from dataclasses import replace
from functools import lru_cache

from shared45 import digest, freeze, read
from stanza_slots import Abstain, _norm

from transfer.roles import _ACTION, RoleSlots, bare_name
from transfer.terms import LEX

# Offline human lexical audit. Omit polysemous terms, subtypes and part/parent pairs.
# Index the accepted groups once. No scene values, IDs, or sentence templates here.
REVIEWED = """
苹果 袋子 香蕉 篮子 珠子 长凳 长椅 方块 积木 书籍 瓶子 盒子 箱子 柜子
摄像机 照相机 相机 易拉罐 罐子 糖果 汽车 卡片 纸盒 夹子 时钟 硬币 钱币 容器
曲奇 饼干 杯子 水杯 橱柜 餐具 桌子 书桌 色子 骰子 抽屉 叉子 餐叉 餐叉子 水果
齿轮 眼镜 手柄 把手 拉手 水壶 盖子 记号笔 马克笔 微波炉 牛奶 马克杯 本子 笔记本
橙子 纸张 铅笔 盘子 碟子 钳子 拼图 尺子 直尺 剪刀 螺丝 螺钉 螺丝刀 起子 架子
水槽 池子 球体 海绵 勺子 汤匙 调羹 开关 台面 桌面 茶杯 茶盏 番茄 西红柿 工具 工具箱
玩具 托盘 扳手
"""


def build():
    d = read(LEX / "translations.json")
    keep = set(REVIEWED.split())
    # Ambiguous translations (e.g. the same word for several English classes)
    # cannot serve as a disambiguator.
    unique = {a for a in keep if sum(a in words for words in d.values()) == 1}
    # If a shared alias is seen in the scene, restore it only when observed
    # independently on every in-frame alternative.
    exact = {k: [a for a in v if a in keep] for k, v in d.items()}
    record = {
        "source": digest(d),
        "vocabulary": {k: v for k, v in exact.items() if v},
        "conflicts": sorted(keep - unique),
    }
    freeze(LEX / "reviewed.json", record)
    return record


@lru_cache(maxsize=1)
def vocabulary():
    return read(LEX / "reviewed.json")["vocabulary"]


def prefixed(text, tokens):
    """Repair a fused unit/noun after a demonstrative or explicit single quantifier."""
    unit = r"(?:这|那|每|另|一)(?:一)?([只支件个枚颗条根台把张把片块幅卷本双套份])"
    for token in tokens:
        if token.pos in ("NOUN", "PROPN") and token.end > token.start + 1:
            m = re.search(unit + "$", text[: token.start + 1])
            if m:
                token = replace(
                    token, start=token.start + 1, key=token.key[1:], lemma=token.key[1:]
                )
        yield token


_QUESTION = re.compile(
    r"是否|是不是|可否|有没有|了吗|了没|能否|哪一|[吗么呢？?]\s*$|^(?:is|are|was|were|has|have|will|would|could|should|can|do|does|did|where|why|which|what)\b",
    re.IGNORECASE,
)
_OPENED = re.compile(
    r"(?:已(?:经)?)?(?:打开|拉开|开着|敞开|开启)(?:了)?的|\b(?:opened|open)\s+\w",
    re.IGNORECASE,
)


class VerifiedSlots(RoleSlots):
    """Untrusted photographed aliases cannot by themselves justify a relative selection."""

    visual = False

    def _ground(self, task, phrase, tokens, objects, arms):
        if _QUESTION.search(phrase):
            raise Abstain("indirect_or_query")
        if task != "PickAndPlace":
            return super()._ground(task, phrase, tokens, objects, arms)
        if not _ACTION.search(phrase):
            raise Abstain("unverified_transfer")
        adjusted = list(prefixed(phrase, tokens))
        if not self.visual:
            return super()._ground(task, phrase, adjusted, objects, arms)
        items = []
        strong = {}
        # Same normalized alias shared by two classes is deliberately left ambiguous.
        names = vocabulary()
        for item in objects:
            kind = _norm(item["kind"].strip()).replace("_", " ")
            aliases = item.get("aliases") or []
            aliases = [aliases] if isinstance(aliases, str) else list(aliases)
            words = names.get(kind, [])
            strong[item["id"]] = {
                bare_name(w) for w in [kind, item.get("label", "")] + words if w
            }
            items.append(dict(item, aliases=sorted(set(aliases + words))))
        # Explicit attribute is evidence, merely being a possible destination is not.
        if _OPENED.search(phrase):
            items = [
                x for x in items if x.get("open_state") not in ("closed", "unknown")
            ]
            if not any(x.get("open_state") == "open" for x in items):
                raise Abstain("unverified_open_selector")
        args = super()._ground(task, phrase, adjusted, items, arms)
        pairs = [("s", "source_index"), ("d", "destination_index")]
        for slot, key in pairs:
            pos = self.trace[key]
            noun = self.trace["mentions"][pos]
            mods = self.trace["modifiers"][pos]
            candidates = self.trace["candidates"][pos]
            # A directional contrast on an unconfirmed alias must not collapse
            # to a sole candidate. A generic display label may hide a competitor.
            if (
                mods.get("direction")
                and len(candidates) < 2
                and noun not in strong[args[slot]]
            ):
                raise Abstain("unverified_directional_alias")
            if len(
                {item["kind"] for item in items if item["id"] in candidates}
            ) > 1 and mods.get("direction"):
                raise Abstain("cross_class_selector")
        if _OPENED.search(phrase) and not any(
            i.get("open_state") == "open" and i["id"] == args["d"] for i in items
        ):
            raise Abstain("unverified_open_selector")
        return args


if __name__ == "__main__":
    print("reviewed words", sum(len(v) for v in build()["vocabulary"].values()))
