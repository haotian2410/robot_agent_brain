"""Offline V4.5 CPU dependency parser and single-task grounding.

The task head supplies a candidate skill. Universal Dependencies attachments and
bilingual spatial cues assign modifiers and identify reference phrases. Entity
names come exclusively from the current authorized table. A miss is an
abstention, never a guess. Gripper, mechanism and execution gates are downstream.
"""

from __future__ import annotations

import math
import os
import re
import sys
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path


def _home():
    if os.environ.get("STANZA45_HOME"):
        return Path(os.environ["STANZA45_HOME"])
    return Path(os.environ["R"]) / "stanza"


def _norm(s):
    return unicodedata.normalize("NFKC", s).casefold().replace("’", "'")


class Abstain(Exception):
    """Unresolved role or unsupported modifier."""


@dataclass(frozen=True)
class Span:
    start: int
    end: int
    key: str

    def overlaps(self, other):
        return self.start < other.end and other.start < self.end


@dataclass(frozen=True)
class Token(Span):
    number: int
    pos: str
    dep: str
    head: int
    lemma: str
    features: str = ""


def _matches(text, aliases):
    """Longest non-overlapping lexical matches, preserving character offsets."""
    spans = []
    for word, key in aliases.items():
        if not word:
            continue
        a = "(?<![a-z0-9])" if word[0].isascii() and word[0].isalnum() else ""
        b = "(?![a-z0-9])" if word[-1].isascii() and word[-1].isalnum() else ""
        expr = a + r"[\s_-]+".join(map(re.escape, re.split(r"[\s_-]+", word))) + b
        spans.extend(Span(m.start(), m.end(), key) for m in re.finditer(expr, text))
    result = []
    for span in sorted(spans, key=lambda x: (x.start, -x.end)):
        if not result or result[-1].end <= span.start:
            result.append(span)
    return result


def _lexicon(groups):
    return {word: k for k, group in groups.items() for word in group.split("|")}


_COLORS = _lexicon(
    {
        "red": "red|红|红色",
        "blue": "blue|蓝|蓝色",
        "green": "green|绿|绿色",
        "white": "white|白|白色",
        "black": "black|黑|黑色",
        "yellow": "yellow|黄|黄色",
        "orange": "orange|橘色|橙色",
        "purple": "purple|紫|紫色",
        "pink": "pink|粉色|粉红色",
        "brown": "brown|棕色|褐色",
        "gray": "grey|gray|灰色",
        "silver": "silver|银色",
        "transparent": "transparent|透明|透明色",
        "gold": "gold|golden|金色",
    }
)
_DIR = _lexicon(
    {
        "left": "左|左侧|左方|左边|左面|left|leftmost|left hand side",
        "right": "右|右侧|右方|右边|右面|right|rightmost|right hand side",
        "front": "前|前面|前边|前侧|前方|正前方|front|frontmost|in front of|ahead of",
        "behind": "后|后面|后边|后侧|后方|正后方|behind|back|rear|backmost",
        "near": "旁|旁边|边上|附近|近旁|一旁|边儿|next to|by|near|beside|alongside|close to|adjacent to",
        "inside": "里|内|内部|里面|里边|里头|进|入|into|in|inside|within",
        "on": "上|上面|上方|上边|表面|顶部|上头|on|onto|atop|on top of|over",
    }
)
_VISUAL = re.compile(
    r"层|格子?|分区|区域|空位|空地|空闲|角落?|边缘|边沿|中间|中央|中心|最[内外]|"
    r"\b(?:layers?|shelves|levels?|tiers?|compartments?|slots?|sections?|corners?|edges?|rim|"
    r"cent(?:er|re)|middle|empty|free|vacant|available|zone|area|spot)\b"
)
_ARM = re.compile(
    r"(左|右)(?:手|臂|边的?机械臂|侧的?机械臂)|\b(left|right)[ -](?:arm|hand)(?![ -]side)\b|\barm[ _-]?([12])\b"
)
_ORDINAL = dict(zip("一二三四五六七八九十", range(1, 11)))
_ORDINAL.update(
    zip(
        [
            "first",
            "second",
            "third",
            "fourth",
            "fifth",
            "sixth",
            "seventh",
            "eighth",
            "ninth",
            "tenth",
        ],
        range(1, 11),
    )
)
_LAYER = re.compile(
    r"第\s*([0-9]+|[一二三四五六七八九十])|([一二三四五六七八九十0-9])层|"
    r"\b([0-9]+)(?:st|nd|rd|th)\b|\b(" + "|".join(list(_ORDINAL)[10:]) + r")\b|"
    r"\b(?:shelf|layer|level|tier|compartment)\s*([0-9]+)\b"
)
_UNSUPPORTED = re.compile(
    r"不要|不许|别|除[去了外]|剩下|取消|换成|都|所有|全部|每个|和|以及|再|然后|接着|"
    r"它|刚才|刚刚|改成|改为|添加|新增|删除|移除|缩放|旋转|多少|什么|哪里|能否|有没有|"
    r"\b(?:not|never|don't|except|other|each|both|every|all|then|also|again|it|them|instead|"
    r"previous|cancel|add|delete|remove|scale|resize|change|rotate|tell|count|which|where|what|"
    r"how many|two|three|four|several)\b|(?<![一二三四五六七八九十])(?:两|[二三四五六七八九十])(?:个|件|只|根|支|把|瓶)|"
    r"(?:\d|[一二三四五六七八九十])\s*(?:cm|mm|米|厘米|毫米|度|°)"
)


def _mask(text, spans):
    chars = list(text)
    for span in spans:
        chars[span.start : span.end] = " " * (span.end - span.start)
    return "".join(chars)


def _entities(text, tokens, objects):
    index = {}
    for row in objects:
        names = [row.get(key) for key in ("name", "kind", "label")]
        aliases = row.get("aliases") or []
        names.extend([aliases] if isinstance(aliases, str) else aliases)
        for name in names:
            if isinstance(name, str) and name.strip():
                key = _norm(name.strip())
                index.setdefault(key, {})[row["id"]] = row
    hits = _matches(text, {k: k for k in index})
    for t in tokens:
        if (
            t.pos in {"NOUN", "PROPN"}
            and t.lemma in index
            and not any(t.overlaps(x) for x in hits)
        ):
            hits.append(Span(t.start, t.end, t.lemma))
    return sorted(hits, key=lambda x: x.start), index


def _modified_noun(cue, tokens, nouns):
    """Walk a modifier's UD head chain, stopping at a verb or clause boundary."""
    by_id = {t.number: t for t in tokens}
    for t in tokens:
        if t.overlaps(cue):
            for _ in range(4):
                if t.dep not in {
                    "amod",
                    "nmod",
                    "acl",
                    "compound",
                    "advmod",
                    "det",
                    "case",
                    "nummod",
                }:
                    break
                t = by_id.get(t.head)
                if not t or t.pos in {"VERB", "AUX"}:
                    break
                for i, noun in enumerate(nouns):
                    if noun.overlaps(t):
                        return i
    return None


def _reference_index(text, tokens, nouns):
    """Normally source precedes goal. Handle fronted locatives symmetrically."""
    first, second = nouns
    prefix = text[: first.start]
    gap = text[first.end : second.start]
    if re.search(
        r"(?:往|向|在|给|放到|放在|放入|放进|塞进)\s*[^把将]*$", prefix
    ) and re.search(r"放|摆|搁|置|塞|插|把|将|移|安|送", gap):
        return 0
    if re.search(
        r"\b(to|in|on|inside|into|onto|behind|beside|of|near)\b", prefix
    ) and re.search(r"\b(?:put|place|set|move|bring|drop|lay)\b", gap):
        return 0
    if re.search(r"把|将|拿|抓", prefix) or re.search(
        r"到|在|入|进|放|摆|置|往|给|\b(?:to|on|in|into|onto|behind|of|inside|near|beside)\b",
        gap,
    ):
        return 1
    roles = [{t.dep for t in tokens if n.overlaps(t)} for n in nouns]
    if "obj" in roles[1] and "obl" in roles[0]:
        return 0
    return 1


def _selections(text, tokens, nouns, places, placement):
    """Split object selectors from the final spatial relation."""
    modifiers = [{} for _ in nouns]
    relation = []
    for cue in places:
        before = text[: cue.start]
        after = text[cue.end :]
        owner = _modified_noun(cue, tokens, nouns)
        next_noun = next((i for i, n in enumerate(nouns) if n.start >= cue.end), None)
        if cue.key in {"inside", "on", "near"}:
            relation.append(cue.key)
            continue
        english = text[cue.start : cue.end].isascii()
        if not english:
            selector = next_noun is not None and bool(
                re.match(r"\s*(?:的|那|这|最)", after)
                or not re.search(
                    r"放|摆|搁|拿|置|移|插|到|往|给|把|将|在",
                    text[cue.end : nouns[next_noun].start],
                )
            )
        else:
            selector = next_noun is not None and not (
                re.match(r"\s*(?:side\s+)?of\b", after)
                or cue.key == "behind"
                and text[cue.start : cue.end] == "behind"
                or " of" in text[cue.start : cue.end]
                or re.match(r"\s*(?:put|place|move)\b", after)
            )
            if re.search(r"\bon (?:the )?\s*$", before) and re.match(
                r"\s*(?:to|into|in|beside|behind|on|next|near|inside)\b", after
            ):
                # A postnominal selector preceding the actual destination phrase.
                previous = [i for i, n in enumerate(nouns) if n.end <= cue.start]
                if previous:
                    selector = True
                    next_noun = previous[-1]
                    if relation and relation[-1] == "on":
                        relation.pop()
            if next_noun is None and (
                not placement or re.search(r"\bon the\s*$", before)
            ):
                selector = True
                next_noun = len(nouns) - 1
        if selector:
            # A case-marked postposition is not the selector of a later noun.
            if (
                owner is not None
                and owner != next_noun
                and any(t.overlaps(cue) and t.dep == "amod" for t in tokens)
            ):
                raise Abstain("modifier_conflict")
            i = next_noun
            if "direction" in modifiers[i]:
                raise Abstain("multiple_selectors")
            modifiers[i]["direction"] = cue.key
        else:
            relation.append(cue.key)
    for color in _matches(text, _COLORS):
        owner = _modified_noun(color, tokens, nouns)
        nearest = next((i for i, n in enumerate(nouns) if n.start >= color.end), None)
        if owner is None or nearest is not None and owner < nearest:
            owner = nearest
        if owner is None:
            raise Abstain("orphan_color")
        if "color" in modifiers[owner]:
            raise Abstain("multiple_colors")
        modifiers[owner]["color"] = color.key
    return modifiers, relation


def _xy(row):
    box = row.get("bbox_2d")
    if box and len(box) == 4:
        x1, y1, x2, y2 = box
        if x1 < x2 and y1 < y2:
            return (x1 + x2) / 2, (y1 + y2) / 2
    raise Abstain("missing_position")


def _bind(candidates, modifiers, layer):
    rows = list(candidates.values())
    if "color" in modifiers:

        def color_of(row):
            value = _norm(str(row.get("color", "")))
            return _COLORS.get(value, value)

        rows = [r for r in rows if color_of(r) == modifiers["color"]]
    if layer and any("layer" in r for r in rows):
        rows = [r for r in rows if r.get("layer") == layer]
    direction = modifiers.get("direction")
    if direction and len(rows) > 1:
        axis = int(direction in {"front", "behind"})
        sign = -1 if direction in {"right", "front"} else 1
        points = sorted([(sign * _xy(r)[axis], r) for r in rows], key=lambda p: p[0])
        if (
            not all(math.isfinite(x) for x, _ in points)
            or points[1][0] - points[0][0] < 1
        ):
            raise Abstain("ambiguous_position")
        rows = [points[0][1]]
    if len(rows) != 1:
        raise Abstain("ambiguous_instance" if rows else "missing_instance")
    return rows[0]


class StanzaSlots:
    """Load both CPU models once, without any network requests at inference."""

    def __init__(self, home=None, threads=2):
        started = time.perf_counter()
        root = Path(home) if home else _home()
        env = (
            root
            / "venv/lib"
            / f"python{sys.version_info.major}.{sys.version_info.minor}"
            / "site-packages"
        )
        if env.is_dir() and str(env) not in sys.path:
            sys.path.append(str(env))
        import stanza
        import torch

        torch.set_num_threads(threads)
        self.parsers = {}
        self.trace = {}
        self.load_ms = {}
        for lang in ("zh-hans", "en"):
            tick = time.perf_counter()
            self.parsers[lang] = stanza.Pipeline(
                lang,
                dir=str(root / "models"),
                package="default_fast",
                processors="tokenize,pos,lemma,depparse",
                download_method=None,
                tokenize_no_ssplit=True,
                use_gpu=False,
                verbose=False,
            )
            self.load_ms[lang] = (time.perf_counter() - tick) * 1000
        self.load_ms["total"] = (time.perf_counter() - started) * 1000

    def parse(self, text):
        lang = "zh-hans" if re.search(r"[一-鿿]", text) else "en"
        doc = self.parsers[lang](text)
        if len(doc.sentences) != 1:
            raise Abstain("invalid_sentence")
        tokens = []
        for token in doc.sentences[0].tokens:
            for w in token.words:
                tokens.append(
                    Token(
                        token.start_char,
                        token.end_char,
                        w.text,
                        w.id,
                        w.upos,
                        w.deprel.split(":")[0],
                        w.head,
                        w.lemma or w.text,
                        w.feats or "",
                    )
                )
        self.trace.update(lang=lang, tokens=[vars(t) for t in tokens])
        return tokens

    def fill(self, task, text, objects, arms, *, on_parsed=None):
        self.trace = {}
        started = time.perf_counter()
        try:
            phrase = _norm(text.strip())
            if (
                not phrase
                or len(phrase) > 256
                or (
                    on_parsed is None
                    and task not in {"PickUp", "PickAndPlace", "Open", "Close"}
                )
            ):
                raise Abstain("outside_task_set")
            tokens = self.parse(phrase)
            self.trace["parse_ms"] = (time.perf_counter() - started) * 1000
            if on_parsed is not None:
                task = on_parsed()
                if task == "standard":
                    raise Abstain("full_planning_required")
            result = self._ground(task, phrase, tokens, objects, arms)
            if result.get("m") == "visual":
                result["desc"] = text.strip()
            return result
        except Abstain as exc:
            return {"status": "fallback", "reason": str(exc)}
        finally:
            self.trace["total_ms"] = (time.perf_counter() - started) * 1000

    def _ground(self, task, phrase, tokens, objects, arms):
        arm_cues = list(_ARM.finditer(phrase))
        if len(arm_cues) > 1 or arms not in (1, 2):
            raise Abstain("ambiguous_arm")
        arm = "arm1"
        if arm_cues and next(g for g in arm_cues[0].groups() if g) in {
            "右",
            "right",
            "2",
        }:
            arm = "arm2"
        if arms == 1 and arm == "arm2":
            raise Abstain("arm_unavailable")
        masked = _ARM.sub(lambda m: " " * len(m[0]), phrase)
        nouns, index = _entities(masked, tokens, objects)
        transfer = task == "PickAndPlace"
        if len(nouns) != 1 + int(transfer):
            raise Abstain("unresolved_mentions")
        clean = _mask(masked, nouns)
        if _UNSUPPORTED.search(clean) or any(
            t.dep in {"conj", "parataxis"} and t.pos == "VERB" for t in tokens
        ):
            raise Abstain("complex_instruction")
        layer_matches = list(_LAYER.finditer(clean))
        levels = [next(g for g in m.groups() if g) for m in layer_matches]
        for t in tokens:
            if (
                t.dep == "nummod"
                and t.pos == "NUM"
                and clean[t.start : t.end].strip()
                and not any(
                    t.start < m.end() and m.start() < t.end for m in layer_matches
                )
                and t.key not in {"1", "one", "一"}
            ):
                raise Abstain("non_single_quantity")
        if len(levels) > 1 or levels and task == "PickUp":
            raise Abstain("unsupported_layers")
        level = _ORDINAL.get(levels[0], 0) if levels else None
        if levels and not level:
            level = int(levels[0])
            if level < 1:
                raise Abstain("invalid_layer")
        region = bool(_VISUAL.search(clean) or level)
        if transfer:
            dst = _reference_index(masked, tokens, nouns)
            src = 1 - dst
        else:
            src, dst = 0, None
        places = _matches(clean, _DIR)
        modifiers, rel = _selections(clean, tokens, nouns, places, transfer)
        self.trace.update(
            mentions=[n.key for n in nouns],
            modifiers=modifiers,
            relations=rel,
            source_index=src,
            destination_index=dst,
        )
        source = _bind(
            index[nouns[src].key], modifiers[src], None if transfer else level
        )
        args = {"s": source["id"], "arm": arm}
        if level:
            args["layer"] = level
        if transfer:
            dest = _bind(index[nouns[dst].key], modifiers[dst], level)
            if dest["id"] == source["id"]:
                raise Abstain("same_instance")
            directional = set(rel) - {"inside", "on"}
            if len(directional) > 1 and not region:
                raise Abstain("multiple_relations")
            if region or dest.get("support") in {
                "multiple_surfaces",
                "compartments",
                "region_required",
            }:
                relation = (
                    "inside"
                    if "inside" in rel or dest.get("support") == "compartments"
                    else "on"
                )
                args["m"] = "visual"
            else:
                if directional:
                    relation = next(iter(directional))
                elif len(set(rel)) == 1:
                    relation = rel[0]
                else:
                    raise Abstain("relation_unresolved")
                args["m"] = "relation"
            args.update(d=dest["id"], r=relation)
        return args
