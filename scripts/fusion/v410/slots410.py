"""Isolated sim_truth extension. Project typed evidence onto the existing transfer binder.

No new route decisions. UD token offsets, the original clause, authorizations and
the frozen compiler are preserved. No mutation of a Scene, model or asset record.
"""

from contextlib import contextmanager
from contextvars import ContextVar
from math import isclose
from unittest.mock import patch

import runtime46
from geometry_r3 import CURRENT
from grounding.fast.slots import TruthSlots
from metrics_r3 import scan
from robot_agent_brain.scene.component_access import SceneIndex
from slots46 import key
from stanza_slots import Abstain, _mask
from transfer import roles

_BASE_TABLE = runtime46.Engine.scene_table
_BASE_PAIR = TruthSlots._bind_pair
_BASE_SELECT = roles._selections
_BASE_VERIFY = runtime46.verify_compiled
_ACTIVE = ContextVar("truth_transfer_evidence", default=None)
_AXES = {"left", "right", "front", "behind"}


def _table(engine, scene):
    obs, mapping, arms = _BASE_TABLE(engine, scene)
    by_ref = {model.metadata_ref: model for model in engine.names.by_key.values()}
    index = SceneIndex(scene)
    for row in obs["objects"]:
        model = by_ref.get(index.metadata_ref(mapping[row["id"]]))
        if not model:
            continue
        # Index only registered secondary nouns. These never become arbitrary
        # substring matches, action cues or color selectors.
        row["_nominal_tags"] = [
            key(tag)
            for tag in model.tags
            if key(tag) in engine.names.tags and key(tag) not in engine.names.terms
        ]
        if model.can_place and not row.get("open"):
            if model.category == "container":
                row["_goal_relation"] = "inside"
            elif model.category == "surface":
                row["_goal_relation"] = "on"
    return obs, mapping, arms


def _nominal_tags(tokens, objects):
    heads = {
        key(t.key)
        for t in tokens
        if t.pos in {"NOUN", "PROPN"}
        and t.dep.split(":")[0] in {"obj", "iobj", "obl", "nsubj", "nmod"}
        and roles.bare_name(t.key) == key(t.key)
    }
    for obj in objects:
        names = heads.intersection(obj.get("_nominal_tags", ()))
        if names:
            yield dict(obj, aliases=[*(obj.get("aliases") or ()), *sorted(names)])
        else:
            yield obj


def _select(clean, tokens, nouns, places, placement):
    modifiers, relations = _BASE_SELECT(clean, tokens, nouns, places, placement)
    ctx = _ACTIVE.get()
    if ctx is None or not placement or len(nouns) != 2:
        return modifiers, relations
    trace, objects = ctx
    last = nouns[-1]
    trace["operand_ranges"] = [(n.start, n.end) for n in nouns]
    # Existing explicit relations always win. A terminal case particle
    # belongs to its UD head, never the prefix of a placement region.
    if not relations and not places:
        by_id = {w.number: w for w in tokens}
        for w in tokens:
            if (
                w.key == "中"
                and w.dep == "case"
                and w.head in by_id
                and last.overlaps(by_id[w.head])
            ):
                if w.start >= last.end and not clean[w.end :].strip(" 。！!,.，"):
                    trace["locative"] = "postposition"
                    return modifiers, ["inside"]
        # A bare goal may omit the postposition. Require an actual goal
        # argument of the transfer predicate, and affordance agreement.
        if clean[last.end :].strip(" 。！!,.，"):
            return modifiers, relations
        for w in tokens:
            head = by_id.get(w.head)
            if not (
                last.overlaps(w)
                and w.dep in {"obj", "iobj", "obl"}
                and head
                and head.pos == "VERB"
                and head.dep == "root"
                and head.key.endswith(("到", "至"))
                and roles._ACTION.search(head.key)
                and nouns[0].end <= head.start < head.end <= last.start
                and not clean[head.end : last.start].strip()
            ):
                continue
            candidates = roles.reference_names(objects).get(last.key, {})
            defaults = {o.get("_goal_relation") for o in candidates.values()}
            if len(defaults) == 1 and None not in defaults:
                trace["locative"] = "goal_affordance"
                return modifiers, list(defaults)
    return modifiers, relations


def _pair(parser, phrase, tokens, objects, arms):
    ledger = CURRENT.get()
    if ledger and ledger.phrase == phrase:
        evidence, source = ledger.metrics, ledger.source.strip()
    else:
        evidence, source = scan(phrase, phrase), phrase
    length = evidence.metric.length
    masked = phrase
    if (
        evidence.issue
        or evidence.metric.touching
        or evidence.metric.point
        or evidence.metric.basis
    ):
        raise Abstain(evidence.issue or "complex_instruction")
    if length:
        (span,) = evidence.marks
        # Consume the complete quantity once. The original offsets survive in
        # the slot trace and are checked by light_truth.measurement again.
        masked = _mask(phrase, [span])
    objects = list(_nominal_tags(tokens, objects))
    handle = _ACTIVE.set((parser.trace, objects))
    try:
        args = _BASE_PAIR(parser, masked, tokens, objects, arms)
    finally:
        _ACTIVE.reset(handle)
    if parser.trace.get("locative") and parser.trace["destination_index"] != 1:
        raise Abstain("unconfirmed_goal")
    if length:
        side = args["r"]
        trace = parser.trace
        touches = [
            cue
            for cue in roles._matches(masked, roles._SPATIAL)
            if cue.key == side
            and (
                cue.end <= span.start
                and not phrase[cue.end : span.start].strip()
                or span.end <= cue.start
                and not phrase[span.end : cue.start].strip()
            )
        ]
        if (
            args["m"] != "relation"
            or side not in _AXES
            or len(touches) != 1
            or trace["relations"] != [side]
            or span.start < trace["predicate"][1]
            or (touches[0].end <= span.start and phrase[span.end :].strip(" 。！!,.，"))
            or any(m.get("direction") for m in trace["modifiers"])
        ):
            raise Abstain("unconfirmed_placement_offset")
        args["distance_m"] = evidence.metric.measured(source, "placement_offset").metres
        trace["offset_evidence"] = [span.start, span.end]
    return args


def _verify(preview, plan):
    _BASE_VERIFY(preview, plan)
    step = plan["skills"][0]
    if "distance_m" in step and step["skill"] == "PickAndPlace":
        actual = preview["parameters"]["PlaceOn"].get("distance_m")
        if actual is None or not isclose(actual, step["distance_m"], abs_tol=1e-9):
            raise ValueError("light_distance_changed")


@contextmanager
def activate():
    with (
        patch.object(runtime46.Engine, "scene_table", _table),
        patch.object(TruthSlots, "_bind_pair", _pair),
        patch.object(roles, "_selections", _select),
        patch.object(runtime46, "verify_compiled", _verify),
    ):
        yield
