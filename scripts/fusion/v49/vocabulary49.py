"""Scoped OLS spelling equivalence and single-use attribute evidence for sim edits."""

from contextlib import contextmanager
from unittest.mock import patch

from geometry_r3 import CURRENT
from roles_r3 import PREDICATES, ColorClaim, hex_of
from slots46 import key

from robot_agent_brain.contracts.turn import SceneEditPlan
from robot_agent_brain.semantics import attribute_evidence, noun_index

_REFERENCE = noun_index.reference_vocabulary
_REGISTERED = noun_index.registered_terms
_VERIFY = attribute_evidence.verify_attributes


def _spellings(words):
    """Expand compound keys before longest-term matching, never replace a registered literal."""
    extra = {}
    for term, names in words.items():
        if not term.isascii() or "_" not in term:
            continue
        normalized = key(term)
        if " " not in normalized:
            continue
        for spelling in (normalized, normalized.replace(" ", "-")):
            if spelling not in words:
                extra.setdefault(spelling, set()).update(names)
    return {**words, **extra}


def _vocabulary(catalog, scene=None, assets=None):
    labels, terms = _REFERENCE(catalog, scene, assets)
    return labels, _spellings(terms)


def _registered(text, words):
    # Apply the same lookup to manifest citations and asset creation.
    return _REGISTERED(text, _spellings(words))


def _paint_claim(payload, ledger):
    """A single compound predicate can own one result colour before the noun.

    Require the original token boundary, the edit predicate, the declared
    property and the *only* colour to agree. Do not infer a missing property.
    """
    if (
        len(payload.operations) != 1
        or len(payload.entities) != 1
        or payload.relations
        or len(ledger.nouns) != 1
        or len(ledger.colors) != 1
        or ledger.color_claims
        or ledger.exclusions
        or ledger.others
    ):
        return None
    op, entity = payload.operations[0], payload.entities[0]
    noun, color = ledger.nouns[0], ledger.colors[0]
    if (
        op.operation != "update_properties"
        or op.target != entity.entity_id
        or op.reference
        or entity.color
        or entity.count != 1
        or entity.exclude_scene_object_ids
        or set(op.properties) != {"color"}
        or color.end != noun.start
        or ledger.phrase[noun.end :].strip(" 。.!！")
    ):
        return None
    verb = PREDICATES[op.operation].fullmatch(ledger.gaps[: color.start].lstrip())
    if not verb:
        return None
    start = color.start - len(verb[0])
    tokens = ledger.trace.get("ud", {}).get("tokens", ())
    if not any(t["start"] == start and t["end"] == color.end for t in tokens):
        return None
    if hex_of(color.key) != hex_of(op.properties["color"]):
        return None
    return ColorClaim("paint", noun.key, color.key)


def _verify(payload, request, exclusions=None):
    problem = _VERIFY(payload, request, exclusions)
    ledger = CURRENT.get()
    if (
        problem == "task_understanding_attribute_unbound"
        and request.route_hint == "scene_edit"
        and isinstance(payload, SceneEditPlan)
        and not exclusions
        and ledger is not None
        and ledger.source == request.instruction
    ):
        claim = _paint_claim(payload, ledger)
        if claim:
            # R3 independently verifies the actual bound ID and post-edit colour.
            ledger.attributed_operation = "update_properties"
            ledger.color_claims = (claim,)
            return None
    return problem


@contextmanager
def activate():
    with (
        patch.object(noun_index, "reference_vocabulary", _vocabulary),
        patch.object(noun_index, "registered_terms", _registered),
        patch.object(attribute_evidence, "verify_attributes", _verify),
    ):
        yield
