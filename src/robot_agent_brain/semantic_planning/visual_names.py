"""Frame-scoped class normalization. No simulation catalog, task text or test labels in the index."""

from __future__ import annotations

import re
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

from .parser import (
    _COLORS,
    _VISUAL,
    Abstain,
    _mask,
    _matches,
)
from .roles import _ACTION, _ARM, _SPATIAL, bare_name


@lru_cache(maxsize=1)
def dictionary():
    groups = {}
    by_term = defaultdict(set)
    for line in Path(__file__).with_name("terms.tsv").read_text().splitlines():
        key, *words = line.split()
        if key in groups:
            raise ValueError("duplicate_class_key")
        group = frozenset(words + [key])
        groups[key] = group
        for name in group:
            by_term[name].add(key)
    return groups, dict(by_term)


def normalized(term):
    """Case/punctuation, display edge attributes, optional noun suffix and class head."""
    word = bare_name(term)
    if word.isascii():
        words = word.replace("-", " ").split()
        while len(words) > 1 and words[0] in _COLORS:
            words.pop(0)
        word = " ".join(words)
    return word


def name_key(name):
    name = normalized(name)
    candidates = dictionary()[1].get(name, ())
    if len(candidates) == 1:
        return next(iter(candidates))
    return name


def forms(word):
    if not word:
        return set()
    group = set(dictionary()[0].get(name_key(word), []))
    group.add(word)
    group.update(
        w[:-1]
        for w in tuple(group)
        if re.fullmatch("[一-鿿]{1,3}子", w)
        and w[:-1] not in _SPATIAL
        and w[:-1] not in _COLORS
        and not any(k.endswith(w[:-1]) and len(k) > len(w) - 1 for k in _COLORS)
    )
    return group


def object_words(row):
    kind = normalized(row["kind"])
    words = set()
    for k in ("kind", "label", "name"):
        value = normalized(row.get(k) or "")
        if not value:
            continue
        # Explicit class is stronger than an inconsistent display translation.
        # Do not translate the latter into additional classes.
        if (
            name_key(value) != name_key(kind)
            and name_key(value) in dictionary()[0]
            and name_key(kind) in dictionary()[0]
        ):
            words.add(value)
        else:
            words.update(forms(value))
        if " " in value and value.isascii():
            head = value.split()[-1]
            if head in dictionary()[0]:
                words.update(forms(head))
    return words


def index_frame(objects, confirmed=None):
    """Known same-class words take priority over a loose alias of another object."""
    primary = defaultdict(set)
    confirmed = confirmed or {}
    strong = {}
    for o in objects:
        oid = o["id"]
        words = object_words(o)
        for name in confirmed.get(oid, ()):
            words.update(forms(name))
        for word in words:
            primary[word].add(oid)
        strong[oid] = words
    records = []
    for o in objects:
        oid = o["id"]
        loose = o.get("aliases") or []
        loose = [loose] if isinstance(loose, str) else loose
        extra = {normalized(w) for w in loose if w}
        extra = {w for w in extra if len(w) > 1 and w not in primary}
        # Never mutate observed fields or use a free-form alias as a new instance.
        records.append(dict(o, aliases=sorted(strong[oid] | extra)))
    # Independent agreement across all visible peers can confirm an unlisted
    # name inside one class. Never let one noisy alias split identical peers.
    peers = defaultdict(set)
    evidence = defaultdict(set)
    for item in records:
        peers[name_key(item["kind"])].add(item["id"])
        for term in item["aliases"]:
            if term not in primary:
                evidence[term].add(item["id"])
    for ids in peers.values():
        if len(ids) > 1:
            consistent = {term for term, seen in evidence.items() if seen == ids}
            for oid in ids:
                strong[oid].update(consistent)
    return records, strong


@lru_cache(maxsize=1)
def query_vocab():
    return {
        w: k
        for k, v in dictionary()[0].items()
        for w in v
        if w not in _COLORS and w not in _SPATIAL and len(dictionary()[1][w]) == 1
    }


def missing_name(phrase, tokens, mentions, reason):
    """Request the missing nominal category, not a task or a desired answer.

    If more than one unknown class remains, this isn't a targeted verification.
    Classifier + complement stays together as a single restrictive noun.
    """
    if reason == "unverified_classifier_content":
        for t in tokens:
            if t.dep != "clf":
                continue
            h = next(
                (
                    x
                    for x in tokens
                    if x.number == t.head
                    and x.pos in ("NOUN", "PROPN")
                    and x.start == t.end
                ),
                None,
            )
            if h and len(t.key + h.key) <= 10:
                return (t.key + h.key, h.key + t.key)
        return None
    masked = _ARM.sub(lambda x: " " * len(x[0]), phrase)
    masked = _mask(masked, _matches(masked, {a: a for a in mentions}))
    masked = _mask(masked, _matches(masked, _SPATIAL))
    masked = _ACTION.sub(lambda x: " " * len(x[0]), masked)
    # Reconstruct compounds across parser boundaries. Nominal heads can
    # consist of a single Han character or be followed by a split suffix.
    terms = set()
    spans = _matches(masked, query_vocab())
    for i, tok in enumerate(tokens):
        if tok.pos not in ("NOUN", "PROPN") or tok.dep in ("clf", "case"):
            continue
        segment = masked[tok.start : tok.end].strip()
        if not segment or segment in _COLORS or segment in _SPATIAL:
            continue
        if any(tok.overlaps(s) for s in spans):
            continue
        if re.fullmatch("[一-鿿]", segment) and i + 1 < len(tokens):
            tail = tokens[i + 1]
            if (
                tail.start == tok.end
                and tail.end - tail.start == 1
                and tail.pos in ("PART", "NOUN", "VERB")
            ):
                segment += masked[tail.start : tail.end].strip()
        if not re.fullmatch(r"[a-z]{3,26}|[一-鿿]{1,8}", segment):
            continue
        noun = normalized(segment)
        if not noun or noun in _COLORS or noun in _SPATIAL:
            continue
        if len(noun) == 1 and tok.dep not in ("obj", "iobj", "obl", "nsubj", "root"):
            continue
        terms.add(noun)
    known = {s.key for s in spans}
    if len(known) == 1:
        return (next(iter(known)),)
    if known:
        return None
    return (next(iter(terms)),) if len(terms) == 1 else None


_DIRECTION_AXES = (frozenset(("left", "right")), frozenset(("front", "behind")))


def composed_region(relations, mode, tokens):
    """Two different axes can locate one area. Never discard an axis to fit a relation."""
    directions = set(relations) - {"on", "inside"}
    if len(directions) <= 1:
        return False
    independent = len(directions) == len(_DIRECTION_AXES) and all(
        len(directions & axis) == 1 for axis in _DIRECTION_AXES
    )
    if not independent or mode != "visual":
        raise Abstain("conflicting_spatial_roles")
    if any(
        token.dep.split(":", 1)[0] in {"cc", "conj", "parataxis"}
        or token.pos == "CCONJ"
        or token.key.casefold() in {"或", "或者", "还是", "或是", "or", "either"}
        for token in tokens
    ):
        raise Abstain("multiple_spatial_choices")
    return True


def region_scope(tokens):
    """Return directional modifiers of a region and that region's supporting noun.

    A region can itself be the head of a noun phrase. A directional modifier
    attached to that head cannot also select among instances of the dependent
    support noun. Require an explicit dependency, never mere adjacency.
    """
    by_id = {w.number: w for w in tokens}
    selected = []
    owners = {}
    for t in tokens:
        if t.dep.split(":", 1)[0] not in {"amod", "compound"} or not any(
            _SPATIAL.get(t.key) in axis for axis in _DIRECTION_AXES
        ):
            continue
        h = by_id.get(t.head)
        if h is None or h.pos != "NOUN" or not _VISUAL.fullmatch(h.lemma or h.key):
            continue
        nouns = [
            w
            for w in tokens
            if w.head == h.number
            and w.dep.split(":", 1)[0] == "nmod"
            and w.pos in {"NOUN", "PROPN"}
        ]
        if not nouns:
            continue
        if len(nouns) != 1 or (owners and h.number not in owners):
            raise Abstain("ambiguous_region_anchor")
        selected.append(t)
        owners[h.number] = nouns[0]
    return selected, next(iter(owners.values()), None)


def check_anchor(phrase, trace, args, modifiers, anchor):
    """The untouched instruction is still required for placement. Refuse lossy binding."""
    target = trace["mentions"][trace["destination_index"]]
    if args["m"] != "visual" or not any(
        span.overlaps(anchor) for span in _matches(phrase, {target: target})
    ):
        raise Abstain("ambiguous_region_anchor")
    trace["region_modifiers"] = [_SPATIAL.get(t.key) for t in modifiers]
    trace["region_anchor"] = [anchor.start, anchor.end]


def certify(phrase, trace, args, strong, tokens):
    """Use the slot grammar once to establish that the action is outside object names."""
    nouns = trace["mentions"]
    stripped = _mask(phrase, _matches(phrase, {k: k for k in nouns}))
    predicate = _ACTION.search(stripped)
    if predicate is None:
        # A verbal head governing an explicit directional complement is
        # already action evidence. Don't require a second verb dictionary.
        head = next((t for t in tokens if t.pos == "VERB" and t.dep == "root"), None)
        if not head:
            raise Abstain("missing_independent_action")
        goal = re.match(r"[^\s]+[入进至到]", stripped[head.start : head.end + 1])
        if not goal:
            raise Abstain("missing_independent_action")
        trace["predicate"] = [head.start, head.start + goal.end()]
        trace["action_evidence"] = "verb_with_goal"
    else:
        trace["predicate"] = [predicate.start(), predicate.end()]
    directions = trace["relations"]
    if trace.get("region_modifiers"):
        if any(
            t.dep.split(":", 1)[0] in {"conj", "cc", "parataxis"} or t.pos == "CCONJ"
            for t in tokens
        ):
            raise Abstain("multiple_spatial_choices")
        directions = [r for r in directions if r != "near"] + trace["region_modifiers"]
    region = composed_region(directions, args["m"], tokens)

    if not strong:
        return
    for role, key in (("s", "source_index"), ("d", "destination_index")):
        pos = trace[key]
        word = nouns[pos]
        idx = args[role]
        # A long alias can hide other in-frame alternatives for a direction.
        if word not in strong[idx] and (
            region or trace["modifiers"][pos].get("direction")
        ):
            trace["check_term"] = word
            raise Abstain("unverified_directional_alias")


def reconcile(row, objects, words):
    """Preserve all ids. New instances need fresh, nonoverlapping evidence, never recycled ids."""
    result = row["result"]
    if result["unsure"]:
        raise Abstain("uncertain_local_competitor")
    if not result["matches"]:
        raise Abstain("no_local_match")
    additions = []
    confirmed = {}
    current = {x["id"]: x for x in objects}
    start = max(current, default=0) + 1
    for hit in result["matches"]:
        if (
            name_key(hit["label"]) in dictionary()[0]
            and row["term"] in dictionary()[0]
            and name_key(hit["label"]) != row["term"]
        ):
            raise Abstain("conflicting_local_label")
        if not normalized(hit["label"]):
            raise Abstain("absent_local_class")
        region = row["regions"][hit["index"] - 1]
        oid = region["id"]
        if oid is None:
            oid = start + len(additions)
            additions.append(
                {
                    "id": oid,
                    "label": hit["label"],
                    "kind": row["term"],
                    "color": hit["color"].casefold(),
                    "aliases": [],
                    "bbox_2d": region["box"],
                }
            )
        elif oid not in current or current[oid]["bbox_2d"] != region["box"]:
            raise Abstain("candidate_moved")
        confirmed[oid] = tuple(words)
    return confirmed, additions
