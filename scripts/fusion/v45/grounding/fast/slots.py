"""Resolve two roles using the current dependency parse, even in incomplete images."""

import re

from stanza_slots import _UNSUPPORTED, Abstain, Span, _mask, _matches
from transfer.roles import (
    _ACTION,
    _ARM,
    _COMPLEX,
    _OTHER,
    _QUANT,
    _SPATIAL,
    _complete_pair,
)

from grounding.names import name_key, query_vocab
from grounding.policy import TRANSFER, check_speech
from grounding.review.slots import ReviewSlots, mentions
from grounding.slots import GroundedSlots

# Same state-bearing kinds as the v4 vision compiler. Key by canonical
# affordance, never by a test label or an instance ID. Any observed kind
# declaring open_state also opts in independently of this vocabulary.
ACCESS_KINDS = frozenset(
    ("cabinet", "drawer", "microwave", "door", "oven", "fridge", "refrigerator")
)


def role_window(text, tokens, index):
    """A disposal construction has an explicit patient, distinct from the subject.

    Only ignore a preverbal subject that governs neither object nor a modifier,
    precedes an explicit case-marked patient and has no class match. Unknown
    nouns in either argument position must survive for deferred localization.
    """
    by_id = {t.number: t for t in tokens}
    exclude = []
    for case in tokens:
        if case.dep != "case" or case.key not in {"把", "将"}:
            continue
        patient = by_id.get(case.head)
        if (
            not patient
            or patient.start < case.end
            or patient.dep.split(":")[0] not in {"obl", "obj", "nsubj"}
        ):
            continue
        predicate = by_id.get(patient.head)
        if not predicate or predicate.pos != "VERB" or predicate.start < patient.end:
            continue
        for subject in tokens:
            if (
                subject.dep == "nsubj"
                and subject.head == predicate.number
                and subject.pos == "NOUN"
                and subject.end <= case.start
                and not text[subject.end : case.start].strip()
                and not text[: subject.start].strip()
                and subject.key not in index
                and subject.key not in query_vocab()
                and not any(t.head == subject.number for t in tokens)
            ):
                exclude.append(subject)
    return _mask(text, exclude), exclude


def peer_spans(masked, tokens, idx):
    """A peer marker is a reference, not part of an object name or a third object."""
    markers = list(_OTHER.finditer(masked))
    if len(markers) > 1:
        raise Abstain("multiple_alternatives")
    window, ignore = role_window(masked, tokens, idx)
    exclusions = [Span(m.start(), m.end(), "peer") for m in markers]
    clean = _mask(window, exclusions)
    # Keep a terminal locative out of noun chunks even when UD tagged it as NOUN.
    noun_window = re.sub(r"中(?=[吧啊去呢。！!,.\s]*$)", " ", clean)
    nouns = mentions(noun_window, tokens, idx)
    if not markers:
        if len(nouns) != 2:
            raise Abstain("unresolved_operand_roles")
        return nouns, clean, False, ignore
    # Resolve only within this sentence, keeping the class but not the source's
    # color or position. A partial view must never turn one ID into both roles.
    # A fused noun/verb token can hide the first occurrence of a peer's
    # explicit noun. Reuse only an exact, unique, clause-local repetition.
    if len(nouns) == 1 and nouns[0].start >= markers[0].end():
        noun = nouns[0].key
        before = clean[: markers[0].start()]
        if not noun.isascii() and before.count(noun) == 1:
            start = before.index(noun)
            end = start + len(noun)
            if _ACTION.match(before, end) and any(
                t.start == start and t.end > end and t.pos == "VERB" for t in tokens
            ):
                nouns.insert(0, Span(start, end, noun))
    _complete_pair(window, nouns)
    first, second = nouns
    if name_key(first.key) != name_key(second.key):
        raise Abstain("peer_class_conflict")
    return nouns, clean, True, ignore


def independent_intent(text, tokens):
    """A final discourse particle on a modal is not a perfective on a verb."""
    by_id = {t.number: t for t in tokens}
    for t in tokens:
        # Oblique beneficiary in a directive is not a first-person subject.
        if (
            t.start == 0
            and t.pos == "VERB"
            and t.dep == "advcl"
            and t.key in {"为我", "给我", "替我", "帮我"}
        ):
            text = _mask(text, [t])
        if (
            t.pos == "PART"
            and t.dep == "discourse"
            and t.key == "了"
            and by_id.get(t.head)
            and by_id[t.head].pos == "AUX"
            and all(q.pos == "PUNCT" for q in tokens if q.start >= t.end)
        ):
            text = text[: t.start] + text[t.end :]
    check_speech(text, tokens)


def instrument(text):
    """A stand-alone arm adjunct carries no task (e.g. 'using the left arm,')."""
    if not _ARM.search(text):
        return False
    residue = _ARM.sub("", text).strip()
    return bool(
        re.fullmatch(
            r"(?:请)?(?:用|使用)|(?:with|using|use)(?:\s+(?:the|your))?", residue
        )
    )


def patients(tokens):
    # Classifier 把 is not a case marker. No second parsing pass.
    return [t for t in tokens if t.key in {"把", "将"} and t.dep == "case"]


def check_coverage(task, text, tokens, trace):
    """Check a single action against its selected spans. Never reassign roles.

    If an explicit patient exists, it must be the source before the
    transfer. Verbs on the patient other than acquiring that same item
    represent extra work. This check also runs when an ID was not found.
    """
    if task != TRANSFER:
        names = {name: name for name in trace.get("mentions", ())}
        if _ACTION.search(_mask(text, _matches(text, names))):
            raise Abstain("additional_placement_action")
        return
    marker = patients(tokens)
    begin, end = trace["mention_ranges"][trace["source_index"]]
    pred = trace["predicate"][0]
    if marker and not marker[0].end <= begin < end <= pred:
        raise Abstain("patient_role_mismatch")
    if end > pred:
        return
    # A lexical stem can be the second character of a single compound
    # predicate. Do not treat the beginning of that verb as a second action.
    anchor = next(
        (
            v
            for v in tokens
            if v.pos == "VERB"
            and v.start >= end
            and v.start < pred < v.end
            and pred - v.start == 1
        ),
        None,
    )
    if anchor:
        pred = anchor.start
    # In a head-final construction the locative complement comes before
    # the verb. Account for that complement only if it contains the
    # already selected destination and no intervening independent verb.
    dst_begin, dst_end = trace["mention_ranges"][trace["destination_index"]]
    if end <= dst_begin < dst_end <= pred:
        prep = next(
            (
                t
                for t in tokens
                if t.pos == "ADP"
                and t.dep == "case"
                and end <= t.start
                and t.end <= dst_begin
            ),
            None,
        )
        if prep and not any(
            t.pos == "VERB"
            and prep.end <= t.start < pred
            and not (dst_begin <= t.start and t.end <= dst_end)
            for t in tokens
        ):
            pred = prep.start
    # Serial acquisition followed by placement is one PickAndPlace.
    # No other independent event may intervene before the placement.
    bridge = text[end:pred].strip()
    if not bridge:
        return
    if re.fullmatch(r"(?:拿|取|抓|拾|夹|提|握)(?:起(?:来)?|住|下(?:来)?)?", bridge):
        return
    if marker or any(
        t.pos == "VERB"
        and t.end > end
        and t.start < pred
        and t.dep not in {"aux", "mark", "case"}
        for t in tokens
    ):
        if not re.fullmatch(
            r"(?:请|麻烦|帮忙|帮我|就|给我|劳驾|直接|先|请你|轻轻|慢慢)+", bridge
        ):
            raise Abstain("uncovered_action")


def check_clause(text, tokens):
    """Do not let object matching reduce a multi-clause command to two nouns.

    The same parser can emit nominal conjunctions for pieces of a direction
    or a noun fused to its predicate. Count only complete conjuncts. Keep
    serial verbs within one action, as in taking an item to a destination.
    """
    if len(patients(tokens)) > 1:
        raise Abstain("multiple_patients")
    verbs = [
        t
        for t in tokens
        if t.pos == "VERB" and t.dep not in {"case", "mark", "aux", "cop"}
    ]
    spatial = _matches(text, _SPATIAL)
    for t in tokens:
        if (
            t.pos == "PUNCT"
            and any(v.end <= t.start for v in verbs)
            and any(v.start >= t.end for v in verbs)
            and not instrument(text[: t.start])
            and not instrument(text[t.end :].rstrip(" .。!?！"))
        ):
            raise Abstain("multiple_action_clauses")
        if t.dep in {"conj", "parataxis"}:
            if t.pos == "VERB":
                raise Abstain("multiple_predicates_or_objects")
            if t.pos in {"NOUN", "PROPN"} and not (
                any(s.start <= t.start and t.end <= s.end for s in spatial)
                or (not t.key.isascii() and _ACTION.search(t.key))
            ):
                raise Abstain("multiple_predicates_or_objects")
        # Relative/possessive markers also carry a subordinating POS tag.
        # Only a clause-introducing marker on a verbal predicate qualifies.
        if (
            t.dep == "advcl"
            and t.pos == "VERB"
            and any(
                w.head == t.number and w.pos == "SCONJ" and w.end <= t.start
                for w in tokens
            )
        ):
            raise Abstain("conditional_predicate")


class SingleChecks:
    check_intent = staticmethod(independent_intent)

    def spatial_mentions(self, clean, nouns):
        places = super().spatial_mentions(clean, nouns)
        # A stand-alone locative suffix requires an actual nominal argument.
        # Do not reinterpret the prefix of a region or of an asset name.
        for n in nouns:
            if re.fullmatch(r"中[吧啊去呢。！!,.\s]*", clean[n.end :]):
                places.append(Span(n.end, n.end + 1, "inside"))
        return places

    def _ground(self, task, phrase, tokens, objects, arms):
        # Singular/plural belongs to the argument, not the number of distinct
        # mentions. Use morphology from the same parse, not English suffixes.
        if any(
            t.pos in {"NOUN", "PROPN", "PRON"}
            and "Number=Plur" in t.features.split("|")
            and t.dep not in {"compound", "case"}
            for t in tokens
        ):
            raise Abstain("non_single_number")
        check_clause(phrase, tokens)
        if task != TRANSFER:
            check_speech(phrase, tokens)
            if (
                _UNSUPPORTED.search(phrase)
                or _COMPLEX.search(phrase)
                or _QUANT.search(phrase)
            ):
                raise Abstain("complex_instruction")
        args = super()._ground(task, phrase, tokens, objects, arms)
        check_coverage(task, phrase, tokens, self.trace)
        if task == TRANSFER:
            # Reject an entry with a known closed/uncertain access mechanism
            # before either mode can make a one-skill handoff.
            if args.get("r") == "inside":
                dest = next((o for o in objects if o["id"] == args.get("d")), {})
                if dest.get("open_state") == "closed" or (
                    not self.visual and dest.get("open_state") == "unknown"
                ):
                    raise Abstain("mechanism_prerequisite")
                if self.visual:
                    goal = self.trace["operands"]["d"]
                    kind = name_key(goal["name"])
                    access = (
                        kind in ACCESS_KINDS
                        or dest.get("kind") in ACCESS_KINDS
                        or dest.get("open_state") == "unknown"
                        or "open_state" in goal
                    )
                    if access and dest.get("open_state") != "open":
                        if not self.frame or not self.frame.get("observation_id"):
                            raise Abstain("mechanism_access_unconfirmed")
                        # This is an unresolved precondition, never a predicted open.
                        self.trace["verify_access"] = True
                        goal["open_state"] = "open"
            if self.visual and _OTHER.search(phrase):
                self.trace["operands"]["d"]["different_from"] = "source"
        return args


class TruthSlots(SingleChecks, GroundedSlots):
    def configure(self, visual, frame=None, verifier=None):
        if visual:
            raise ValueError("truth_slots_only")
        return super().configure(visual, frame, verifier)


class CameraSlots(SingleChecks, ReviewSlots):
    def _operand_spans(self, masked, tokens, idx, transfer):
        if not transfer:
            return super()._operand_spans(masked, tokens, idx, transfer)
        nouns, window, peer, ignore = peer_spans(masked, tokens, idx)
        if ignore:
            self.trace["outside_argument_span"] = [(s.start, s.end) for s in ignore]
        return nouns, window, peer
