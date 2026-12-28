"""Round 1. Ground a transfer in a single authorized object table and the current sentence.

No other frame, fixture name, scene catalog, or expected answer is consulted.
The small bilingual glossary is static. Only words belonging to observed
classes can enter the index. Unknown words never introduce new entities.
"""

from __future__ import annotations

import re
from collections import defaultdict
from functools import lru_cache

from shared45 import read
from stanza_slots import (
    _COLORS,
    _DIR,
    _LAYER,
    _ORDINAL,
    _UNSUPPORTED,
    _VISUAL,
    Abstain,
    Span,
    StanzaSlots,
    _bind,
    _mask,
    _matches,
    _norm,
    _reference_index,
    _selections,
)

from transfer.paths import PROJECT

_SPATIAL = dict(
    _DIR,
    左手边="left",
    右手边="right",
    左手侧="left",
    右手侧="right",
    后头="behind",
    前头="front",
    **{"left-hand side": "left", "right-hand side": "right"},
)
_ARM = re.compile(
    r"(左|右)(?:手(?!边|侧|方)|臂|边的?机械臂|侧的?机械臂)|\b(left|right)[ -](?:arm|hand)(?![ -]side)\b|\barm[ _-]?([12])\b"
)
_LOCATION = re.compile(
    "^(?:(?:最|偏)?(?:[左右前后](?:侧|面|方|边|部|手边)|leftmost |rightmost |left |right |front |back |rear ))"
)
_CHROMA = re.compile(
    "^(?:"
    + "|".join(
        re.escape(x) for x in sorted(_COLORS, key=len, reverse=True) if not x.isascii()
    )
    + ")"
)
_TEXTURE = re.compile(
    "^(?:[\u4e00-\u9fff]色|[深浅亮暗][\u4e00-\u9fff]色|[\u4e00-\u9fff]盖|木质|金属|塑料|不锈钢|玻璃|陶瓷|透明|长条形|长方形|方形|圆形|小型|大型)(?:的)?"
)
_OTHER = re.compile(
    r"另(?:外)?一(?:个|件|只|支|把|个|根|块|条|瓶|枚|张|片|颗|台|盘|份)|\b(?:the\s+)?other(?:\s+one)?\b"
)
_SUBSTITUTE = re.compile(r"([一-鿿]色)的(?=(?:左|右|前|后|上|下|里|旁|附))|\bone\b")
_ACTION = re.compile(
    r"(?:摆|放|送|搁|置|移|叠|装到|收入|收到|扔|塞|挪|搬至|搬到)|\b(?:place|put|set|drop|leave|lay|move|stack|transfer|stash|tuck|pack|position|deposit|slide|bring)\b"
)
_COMPLEX = re.compile(
    r"别再|不准|不要|不必|不用|没说|还没|不能|并非|不是|放回|之前|不得|千万别|禁止|能不能|如果|否则|能否|先.{0,18}再|(?:然后|接着)再|之后|关着|未开|没(?:有)?(?:打开|拉开)|未(?:打开|拉开)|\b(?:without|nor|unless|if|afterwards|closed|shut|shutting|before|and|or|neither|don.t|cannot|can.t|should|every|both|previously|another)\b",
    re.IGNORECASE,
)
_QUANT = re.compile(
    r"\b\d+\s*(?:cm|mm|m|metres?|meters?|inches|in\b)|(?:半|两|\d+(?:\.\d+)?|[一二三四五六七八九十]+)[\s]*(?:毫米|厘米|公分|米|英寸|度)|(?<!第)[2-9]\s*[个件块条把支瓶台只枚]|几个|一些|一批|一组|一排|一列"
)


@lru_cache(maxsize=1)
def glossary():
    # Lexical equivalences from the existing Brain web editor. No OLS contents or scene list.
    groups = defaultdict(set)
    for a, k in read(PROJECT / "config/webeditor_aliases.json").items():
        groups[k].update((a, k))
    by_form = defaultdict(set)
    for names in groups.values():
        for a in names:
            by_form[a].update(names)
    return by_form


@lru_cache(maxsize=4096)
def bare_name(name):
    """Canonicalize display attributes, retaining a usable head noun."""
    name = _norm(name.strip()).replace("_", " ")
    name = re.sub(r"\s*[#（(]?\d+[）)]?$", "", name)
    for _ in range(5):
        prefix = _LOCATION.match(name) or _TEXTURE.match(name) or _CHROMA.match(name)
        if not prefix:
            break
        residual = name[prefix.end() :].lstrip("的 ")
        if not residual or residual in ("子", "色", "盖", "色的"):
            break
        name = residual
    return name


def reference_names(objects):
    """Full names outrank alternative names. An alias cannot conceal a primary homonym."""
    primary = defaultdict(dict)
    generic = defaultdict(dict)
    for o in objects:
        aliases = o.get("aliases", ()) or ()
        forms = [o.get("kind"), o.get("name"), o.get("label")]
        names = set()
        for word in forms:
            if not word:
                continue
            name = bare_name(word)
            if name:
                primary[name][o["id"]] = o
                names.add(name)
        names.update(
            bare_name(a)
            for a in ([aliases] if isinstance(aliases, str) else aliases)
            if a
        )
        for word in list(names):
            names.update(bare_name(a) for a in glossary().get(word, ()))
        for name in names:
            if not name or name in _COLORS or name in _SPATIAL:
                continue
            generic[name][o["id"]] = o
            if re.fullmatch("[一-鿿]{1,3}子", name) and name[:-1] not in _SPATIAL:
                generic[name[:-1]][o["id"]] = o
    for name, orig in primary.items():
        # The same category can have different display attributes. Keep its whole cohort.
        kinds = {x.get("kind") for x in orig.values()}
        generic[name] = {
            i: r
            for i, r in generic[name].items()
            if i in orig or r.get("kind") in kinds
        }
        generic[name].update(orig)
    return dict(generic)


def extract(text, tokens, objects):
    idx = reference_names(objects)
    hits = _matches(text, {k: k for k in idx})
    for tok in tokens:
        if (
            tok.pos in {"NOUN", "PROPN"}
            and tok.lemma in idx
            and not any(tok.overlaps(x) for x in hits)
        ):
            hits.append(Span(tok.start, tok.end, tok.lemma))
    nouns = []
    for x in sorted(hits, key=lambda h: h.start):
        tok = next((t for t in tokens if t.start <= x.start < t.end), None)
        if (
            len(x.key) == 1
            and tok
            and tok.start < x.start
            and tok.pos in {"NOUN", "PROPN"}
        ):
            prefix = text[tok.start : x.start]
            # Avoid treating a suffix of another known noun as a complete name.
            if (
                not _CHROMA.fullmatch(prefix)
                and not _LOCATION.fullmatch(prefix)
                and not _TEXTURE.fullmatch(prefix)
                and prefix not in ("那", "这", "小", "大", "只", "一", "个", "的")
            ):
                continue
        if tok and tok.dep == "clf" and x.end == tok.end:
            head = next(
                (
                    t
                    for t in tokens
                    if t.number == tok.head
                    and t.pos in ("NOUN", "PROPN")
                    and t.start == x.end
                ),
                None,
            )
            if head:
                key = head.key + x.key
                if key in idx:
                    x = Span(x.start, head.end, key)
                elif not any(z.start == x.end for z in hits):
                    raise Abstain("unverified_classifier_content")
        if not nouns or nouns[-1].end <= x.start:
            nouns.append(x)
    return nouns, idx


def _complete_pair(text, nouns):
    """Only resolve an elided peer within this clause, never from history."""
    marker = list(_OTHER.finditer(text))
    if len(marker) > 1:
        raise Abstain("multiple_alternatives")
    other = marker[0] if marker else None
    if len(nouns) == 1:
        n = nouns[0]
        if other and other.start() >= n.end:
            nouns.append(Span(other.start(), other.end(), n.key))
        else:
            tails = list(_SUBSTITUTE.finditer(text, n.end))
            if len(tails) == 1:
                m = tails[0]
                nouns.append(
                    Span(m.end() - 1 if m.group(1) else m.start(), m.end(), n.key)
                )
    if len(nouns) != 2:
        raise Abstain("unresolved_mentions")
    if other and (other.start() < nouns[0].end or other.end() > nouns[1].end):
        raise Abstain("unresolved_peer")
    return other


def roles(text, tokens, nouns):
    """Keep postpositions with their noun, including a fronted destination."""
    gap = text[nouns[0].end : nouns[1].start]
    move = _ACTION.search(gap)
    if move:
        pre = gap[: move.start()]
        if any(
            x.key in ("left", "right", "front", "behind", "near", "on", "inside")
            for x in _matches(pre, _SPATIAL)
        ) and not re.search(r"把|将|拿|抓|\b(?:pick|take)\b", text[: nouns[0].start]):
            return 0
    return _reference_index(text, tokens, nouns)


def _arm_name(text, arms):
    cues = list(_ARM.finditer(text))
    if len(cues) > 1 or arms not in (1, 2):
        raise Abstain("ambiguous_arm")
    arm = (
        "arm2"
        if cues and next(x for x in cues[0].groups() if x) in ("2", "右", "right")
        else "arm1"
    )
    if arm == "arm2" and arms == 1:
        raise Abstain("arm_unavailable")
    return arm, _ARM.sub(lambda m: " " * len(m[0]), text)


def _levels(clean, tokens):
    matches = list(_LAYER.finditer(clean))
    for t in tokens:
        if (
            t.pos == "NUM"
            and t.dep == "nummod"
            and clean[t.start : t.end].strip()
            and not any(t.start < m.end() and m.start() < t.end for m in matches)
            and t.key not in ("1", "one", "一")
        ):
            raise Abstain("non_single_quantity")
    if len(matches) > 1:
        raise Abstain("unsupported_layers")
    if not matches:
        return None
    s = next(a for a in matches[0].groups() if a)
    n = _ORDINAL.get(s) or int(s)
    if n < 1:
        raise Abstain("invalid_layer")
    return n


class RoleSlots(StanzaSlots):
    """One parsing pass, one table and two roles. Keep the original non-transfer implementation."""

    def spatial_mentions(self, clean, nouns):
        return _matches(clean, _SPATIAL)

    def _ground(self, task, phrase, tokens, objects, arms):
        if task != "PickAndPlace":
            if task == "PickUp" and _ACTION.search(phrase):
                raise Abstain("additional_placement_action")
            return super()._ground(task, phrase, tokens, objects, arms)
        arm, masked = _arm_name(phrase, arms)
        nouns, idx = extract(masked, tokens, objects)
        self.trace.update(mentions=[n.key for n in nouns])
        other = _complete_pair(masked, nouns)
        clean = _mask(masked, nouns)
        if other:
            clean = _mask(clean, [Span(other.start(), other.end(), "other")])
        if (
            _UNSUPPORTED.search(clean)
            or _COMPLEX.search(clean)
            or _QUANT.search(clean)
            or any(t.dep in {"conj", "parataxis"} and t.pos == "VERB" for t in tokens)
        ):
            raise Abstain("complex_instruction")
        level = _levels(clean, tokens)
        dst = roles(masked, tokens, nouns)
        src = 1 - dst
        places = self.spatial_mentions(clean, nouns)
        modifiers, rel = _selections(clean, tokens, nouns, places, True)
        self.trace.update(
            mentions=[n.key for n in nouns],
            mention_ranges=[[n.start, n.end] for n in nouns],
            modifiers=modifiers,
            relations=rel,
            source_index=src,
            destination_index=dst,
            candidates=[list(idx[n.key]) for n in nouns],
        )
        moving = _bind(idx[nouns[src].key], modifiers[src], None)
        choices = idx[nouns[dst].key]
        if other:
            if moving["id"] not in choices or dst != 1:
                raise Abstain("unresolved_peer")
            choices = {i: o for i, o in choices.items() if i != moving["id"]}
        dest = _bind(choices, modifiers[dst], level)
        if moving["id"] == dest["id"]:
            raise Abstain("same_instance")
        directional = set(rel) - {"inside", "on"}
        region = bool(
            _VISUAL.search(clean)
            or level
            or dest.get("support")
            in {"multiple_surfaces", "compartments", "region_required"}
        )
        if region:
            relation = (
                "inside"
                if "inside" in rel or dest.get("support") == "compartments"
                else "on"
            )
        elif len(directional) == 1:
            relation = next(iter(directional))
        elif len(set(rel)) == 1:
            relation = rel[0]
        else:
            raise Abstain("relation_unresolved")
        args = {
            "s": moving["id"],
            "d": dest["id"],
            "arm": arm,
            "r": relation,
            "m": "visual" if region else "relation",
        }
        if level:
            args["layer"] = level
        return args
