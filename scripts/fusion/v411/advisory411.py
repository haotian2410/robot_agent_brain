"""Keep the offline V4.5 point-review and truth-preview adapters interoperable.

Only the legacy serializer sees the visual_placement discriminator. The point
request and the exported visual PlaceOn do not contain a spatial relation.
"""

from contextvars import ContextVar
from copy import deepcopy

import live45
import protocol45
import runtime46
from grounding.fast import runner as truth_preview
from grounding.fast import slots as fast
from grounding.review import contract, slots
from grounding.review import runner as review
from jsonschema import Draft202012Validator
from stanza_slots import Abstain

_save = review.save
_partial = slots.ReviewSlots._partial
_level = slots._levels
_assemble = review.assemble
_recommend = truth_preview.recommend
_estimate = truth_preview.estimate
_compile_one = protocol45.compile_one
_in_transfer = ContextVar("partial_visual_transfer", default=False)


def partial(self, task, phrase, tokens, objects, arms):
    if task != "PickAndPlace":
        return _partial(self, task, phrase, tokens, objects, arms)
    token = _in_transfer.set(True)
    try:
        result = _partial(self, task, phrase, tokens, objects, arms)
    finally:
        _in_transfer.reset(token)
    if result.get("m") == "visual":
        result.pop("r", None)
    return result


def assemble(task, text, args, trace, frame, image, call, **options):
    if task != "PickAndPlace" or args.get("m") != "visual":
        return _assemble(task, text, args, trace, frame, image, call, **options)
    dest = next((o for o in frame["objects"] if o["id"] == args["d"]), {})
    goal = trace["operands"]["d"]
    if dest.get("open_state") == "closed":
        raise Abstain("mechanism_prerequisite")
    if dest.get("open_state") != "open" and (
        "open_state" in dest
        or "open_state" in goal
        or dest.get("kind") in fast.ACCESS_KINDS
        or fast.name_key(goal["name"]) in fast.ACCESS_KINDS
    ):
        trace["verify_access"] = True
    entry, info = _assemble(
        task,
        text,
        dict(args, r="visual_placement"),
        trace,
        frame,
        image,
        call,
        **options,
    )
    entry["parameters"]["PlaceOn"].pop("relation")
    return entry, info


def recommendation(text, obs, compiled, folder, call):
    # The frozen helper asks for a relation even when no relation is needed.
    data = dict(compiled, parameters=dict(compiled["parameters"], r="visual_placement"))
    return _recommend(text, obs, data, folder, call)


def estimate(call, image, text, roles, requested, **kwargs):
    roles = dict(roles)
    constraint = roles.pop("constraint", {})
    if constraint.get("relation") == "near":
        roles["constraint"] = {"relation": "near"}
    return _estimate(call, image, text, roles, requested, **kwargs)


def compile_one(task, proposed, obs, arms, text, feedback, *, geometry=False):
    if not proposed or proposed.get("r") != "near":
        return _compile_one(
            task, proposed, obs, arms, text, feedback, geometry=geometry
        )
    protocol45.check_hands(obs, feedback, arms)
    if (
        task != "PickAndPlace"
        or proposed.get("m") != "relation"
        or {"desc", "layer"} & proposed.keys()
    ):
        raise ValueError("ambiguous_near")
    table = {o["id"]: o for o in obs["objects"]}
    ref, src = proposed.get("d"), proposed.get("s")
    if (
        len(table) != len(obs["objects"])
        or src not in table
        or ref not in table
        or ref == src
    ):
        raise ValueError("invalid_reference")
    direction, support = protocol45.near(table, src, ref, geometry)
    if direction:
        resolved = dict(proposed, r=direction)
    else:
        resolved = dict(proposed, d=support, m="visual", desc=text)
        resolved.pop("r")
    result = _compile_one(task, resolved, obs, arms, text, feedback, geometry=geometry)
    result["reference_id"] = ref
    return result


def install_review(install, region, quantity_check):
    def levels(clean, tokens):
        return (
            quantity_check(clean, tokens)
            if _in_transfer.get()
            else _level(clean, tokens)
        )

    install(slots, "_levels", levels)
    install(slots, "_VISUAL", region)
    install(slots.ReviewSlots, "_partial", partial)
    install(review, "assemble", assemble)
    install(truth_preview, "recommend", recommendation)
    install(truth_preview, "estimate", estimate)
    for module in (protocol45, runtime46, live45):
        install(module, "compile_one", compile_one)
    # Strict v1 readers require relation. A new review bundle must opt in to v2.
    schema = deepcopy(contract.SCHEMA_DOC)
    place = schema["$defs"]["place"]
    place["required"].remove("relation")
    place["properties"]["target_semantics"]["properties"].pop("layer")
    choice = place["allOf"][0]
    choice["then"]["required"] = ["relation"]
    choice["else"]["properties"] = {"relation": {"const": "near"}}
    version = "visual_task_review/2"
    schema["properties"]["schema_version"] = {"const": version}

    # Version only point-bearing review files. Open/Close and ordinary
    # placements stay wire-identical to their v1 receipts.
    def save(path, data):
        if path.name == "task.review.json" and data.get("commands"):
            dest = data["commands"][0]["parameters"].get("PlaceOn", {})
            if dest.get("placement_mode") == "visual" and "relation" not in dest:
                data["schema_version"] = version
                Draft202012Validator(schema).validate(data)
        return _save(path, data)

    install(review, "save", save)
    # Shared references in the two versioned schemas must resolve at each root.
    legacy = contract.CHECK
    current = Draft202012Validator(schema)

    class Check:
        @staticmethod
        def validate(data):
            return (
                current if data.get("schema_version") == version else legacy
            ).validate(data)

    install(contract, "CHECK", Check())
