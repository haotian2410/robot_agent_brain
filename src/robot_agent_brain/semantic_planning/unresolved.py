"""Keep literal operands when a camera inventory cannot ground a single Task.

The ordinary parser runs first. A miss can relax *binding*, never the decision to
attempt an independent action. No temporary instance, box or command is made.
"""

import re

from .authorization import TRANSFER
from .lexical import _OPENED, prefixed
from .operands import RECOVERABLE, GroundedSlots
from .parser import (
    _COLORS,
    _UNSUPPORTED,
    Abstain,
    Span,
    _bind,
    _mask,
    _matches,
    _selections,
)
from .placement_slots import _REGION as _VISUAL
from .placement_slots import _quantity_only
from .roles import (
    _ACTION,
    _COMPLEX,
    _OTHER,
    _QUANT,
    _SPATIAL,
    _arm_name,
    _levels,
    reference_names,
    roles,
)
from .visual_names import (
    certify,
    index_frame,
    name_key,
    query_vocab,
    region_scope,
)

BINDING_MISSES = RECOVERABLE | {
    "ambiguous_instance",
    "ambiguous_position",
    "missing_instance",
    "cross_class_selector",
    "unverified_open_selector",
}


def operand(name, modifiers, layer=None):
    # The literal name is primary. The alias is optional, never a localization.
    out = {"name": name}
    canonical = name_key(name)
    if canonical != name:
        out["canonical_name"] = canonical
    if "direction" in modifiers:
        out["selection"] = modifiers["direction"]
    if "color" in modifiers:
        out["color"] = modifiers["color"]
    if layer:
        out["layer"] = layer
    return out


def mentions(text, tokens, index, *, transfer=True):
    """Collect nouns independently of whether they appeared in the frame."""
    vocab = {w: w for w in set(index) | set(query_vocab()) if w in text}
    nouns = _matches(text, vocab)
    attributes = _matches(text, _SPATIAL) + _matches(text, _COLORS)
    # Partial aliases inside a spatial or colour expression are not operands.
    nouns = [
        n
        for n in nouns
        if not any(a.start <= n.start and a.end >= n.end for a in attributes)
    ]
    compound = []
    for t in tokens:
        if t.dep == "clf":
            nouns = [n for n in nouns if not (n.start == t.start and n.end == t.end)]
        if t.dep != "compound":
            continue
        head = next((h for h in tokens if h.number == t.head), None)
        if (
            head
            and (t.pos in {"NOUN", "PROPN"} or head.pos in {"NOUN", "PROPN", "PART"})
            and t.end <= head.start
            and not text[t.end : head.start].strip()
        ):
            compound.append(Span(t.start, head.end, text[t.start : head.end]))

    if (
        not transfer
        and len(nouns) == 1
        and not any(t.dep in {"conj", "parataxis", "cc"} for t in tokens)
    ):
        # Mechanism names often share a Stanza token with the following predicate.
        return nouns
    # Keep complete unseen noun compounds. Do not bind the suffix of a different noun.
    clean = _mask(text, attributes)
    for token in [*tokens, *compound]:
        if token not in compound and (
            token.pos not in {"NOUN", "PROPN"} or token.dep in ("case", "clf")
        ):
            continue
        # Masking a direction can leave a single adverb/particle in a predicted
        # compound. Never promote this clipped fragment to a new noun.
        literal = text[token.start : token.end]
        word = clean[token.start : token.end].strip()
        if token in compound and word != literal:
            continue
        # Bound a spatial suffix to the expression it follows. A nominal head
        # immediately following an action remains available for compounding.
        if any(
            a.end <= token.start and not text[a.end : token.start].strip()
            for a in attributes
        ) and word in {
            "side",
            "边",
            "面",
            "方",
            "侧",
        }:
            continue
        if (
            not word
            or not re.fullmatch(r"[\w -]+", word)
            or _VISUAL.match(word)
            and word not in vocab
            and not any(n.overlaps(token) for n in nouns)
            or _ACTION.search(word)
            or word in {"个", "下"}
        ):
            continue
        at = clean.index(word, token.start, token.end)
        candidate = Span(at, at + len(word), word)
        overlap = [n for n in nouns if n.overlaps(candidate)]
        if any(n.start <= at and n.end >= candidate.end for n in overlap):
            continue
        if overlap and not all(
            at <= n.start and n.end <= candidate.end for n in overlap
        ):
            continue
        # An out-of-vocabulary noun is semantic evidence only, never a new object.
        nouns = [n for n in nouns if n not in overlap] + [candidate]
    chunks = []
    for n in sorted(nouns, key=lambda n: n.start):
        # Maximal continuous nominal phrase, including split compound endings.
        if chunks and (
            chunks[-1].end == n.start
            and not n.key.isascii()
            or n.key.isascii()
            and text[chunks[-1].end : n.start].isspace()
            and chunks[-1].key not in index
            and chunks[-1].key not in query_vocab()
        ):
            prev = chunks.pop()
            n = Span(prev.start, n.end, text[prev.start : n.end])
        if transfer and not n.key.isascii() and n.end - n.start == 1:
            tail = next(
                (
                    t
                    for t in tokens
                    if t.start == n.end
                    and t.end == n.end + 1
                    and t.pos in {"PART", "VERB"}
                    and t.dep not in {"mark", "case"}
                    and not _ACTION.search(t.key)
                    and clean[t.start : t.end].strip()
                    and re.fullmatch("[一-鿿]", t.key)
                ),
                None,
            )
            if tail and not any(tail.overlaps(x) for x in nouns):
                n = Span(n.start, tail.end, text[n.start : tail.end])
        chunks.append(n)
    return chunks


class ReviewSlots(GroundedSlots):
    """No second NLP pass and no dependency on a control-side object registry."""

    def _ground(self, task, phrase, tokens, objects, arms):
        if task not in {TRANSFER, "PickUp", "Open", "Close"} or not self.visual:
            raise Abstain("review_requires_visual_task")
        try:
            args = super()._ground(task, phrase, tokens, objects, arms)
        except Abstain as exc:
            if str(exc) not in BINDING_MISSES:
                raise
            self.trace["initial_miss"] = str(exc)
            return self._partial(
                task, phrase, list(prefixed(phrase, tokens)), objects, arms
            )
        self.trace["operands"] = {
            key: operand(
                self.trace["mentions"][i],
                self.trace["modifiers"][i],
                args.get("layer") if key == "d" or task != TRANSFER else None,
            )
            for key, i in (
                ("s", self.trace["source_index"]),
                ("d", self.trace["destination_index"]),
            )
            if i is not None
        }
        self.trace["missing"] = {}
        return args

    def _operand_spans(self, masked, tokens, idx, transfer):
        nouns = mentions(masked, tokens, idx, transfer=transfer)
        if len(nouns) != 1 + int(transfer) or _OTHER.search(masked):
            raise Abstain("unresolved_operand_roles")
        return nouns, masked, False

    def _partial(self, task, phrase, tokens, objects, arms):
        result = self._partial_result(task, phrase, tokens, objects, arms)
        if task == "PickAndPlace" and result.get("m") == "visual":
            result.pop("r", None)
        return result

    def _partial_result(self, task, phrase, tokens, objects, arms):
        self.check_intent(phrase, tokens)
        arm, masked = _arm_name(phrase, arms)
        transfer = task == TRANSFER
        items, _ = index_frame(objects)
        idx = reference_names(items)
        scoped, _ = region_scope(tokens) if transfer else ([], None)
        masked = _mask(masked, scoped)
        nouns, masked, peer = self._operand_spans(masked, tokens, idx, transfer)
        clean = _mask(masked, nouns)
        if (
            _UNSUPPORTED.search(clean)
            or _QUANT.search(clean)
            or transfer
            and _COMPLEX.search(clean)
            or any(t.dep in {"conj", "parataxis"} and t.pos == "VERB" for t in tokens)
        ):
            raise Abstain("complex_instruction")
        layer = _quantity_only(clean, tokens) if transfer else _levels(clean, tokens)
        if layer and task == "PickUp":
            raise Abstain("unsupported_layers")
        mods, rel = _selections(
            clean, tokens, nouns, self.spatial_mentions(clean, nouns), transfer
        )
        dst = roles(masked, tokens, nouns) if transfer else None
        src = 1 - dst if transfer else 0
        self.trace["mention_ranges"] = [[n.start, n.end] for n in nouns]
        if peer and dst != 1:
            raise Abstain("unresolved_peer")
        self.trace.update(
            mentions=[n.key for n in nouns],
            modifiers=mods,
            source_index=src,
            destination_index=dst,
            relations=rel,
        )
        args = {"arm": arm}
        if layer:
            args["layer"] = layer
        operands, missing = {}, {}
        for key, i in (("s", src), ("d", dst)):
            if i is None:
                continue
            name = nouns[i].key
            lvl = layer if key == "d" or not transfer else None
            operands[key] = operand(name, mods[i], lvl)
            choices = idx.get(name, {})
            if peer and key == "d":
                operands[key]["different_from"] = "source"
                # A lone peer in a partial view may still be the source.
                if args["s"] is None:
                    args["d"] = None
                    missing[key] = "peer_requires_source"
                    continue
                choices = {i: obj for i, obj in choices.items() if i != args["s"]}
            if key == "d" and _OPENED.search(masked):
                operands[key]["open_state"] = "open"
                choices = {
                    k: o for k, o in choices.items() if o.get("open_state") == "open"
                }
            try:
                row = _bind(choices, mods[i], lvl)
                if name == self.trace.get("check_term"):
                    raise Abstain("unconfirmed_match")
                if self.trace["initial_miss"] == "cross_class_selector" and mods[i].get(
                    "direction"
                ):
                    raise Abstain("ambiguous_instance")
                args[key] = row["id"]
            except Abstain as err:
                args[key] = None
                missing[key] = "not_observed" if not choices else str(err)
        self.trace.update(operands=operands, missing=missing)
        if transfer:
            if args["s"] is not None and args["s"] == args["d"]:
                raise Abstain("same_instance")
            dest = next((r for r in items if r["id"] == args["d"]), {})
            visual = bool(
                scoped
                or _VISUAL.search(clean)
                or layer
                or dest.get("support")
                in {"multiple_surfaces", "compartments", "region_required"}
            )
            directed = set(rel) - {"inside", "on"}
            if visual:
                relation = (
                    "inside"
                    if "inside" in rel or dest.get("support") == "compartments"
                    else "on"
                )
            elif len(directed) == 1:
                relation = next(iter(directed))
            elif len(set(rel)) == 1:
                relation = rel[0]
            else:
                raise Abstain("relation_unresolved")
            args.update(r=relation, m="visual" if visual else "relation")
            certify(phrase, self.trace, args, None, tokens)
        return args
