"""One-to-one correspondence between bound operations of consecutive plans."""

from collections import defaultdict

from ..semantic_planning.visual_names import name_key


class NeedsClarification(ValueError):
    pass


def _role(role):
    if not role:
        return None
    if role.get("entity_id") is not None:
        return role["entity_id"]
    # A semantic handoff is not an instance. Do not collapse qualified roles.
    return (name_key(role.get("name") or ""), role.get("constraint") or "")


def _signature(op):
    skill = op["skill"]
    # A confirmed grasp changes the lowering, not the intended placement.
    if skill == "PlaceOn":
        skill = "PickAndPlace"
    return (
        skill,
        _role(op.get("item")),
        _role(op.get("target")),
        op.get("relation"),
        op.get("layer"),
    )


def active_index(memory):
    """Follow only an explicit, unbroken clarification chain within this world."""
    if not memory:
        return None
    index = len(memory) - 1
    last = memory[index]
    ref = last.get("revision_of")
    if last.get("question") and ref:
        while (
            index >= 0
            and memory[index].get("question")
            and memory[index].get("revision_of") == ref
        ):
            index -= 1
        if index < 0 or memory[index].get("request_id") != ref:
            return None
    if memory[index].get("completed"):
        return None
    return index


def remember_revision(result, memory, proposal):
    """A rejected draft is not a new plan. Preserve only a link to the
    validated base when the draft referenced one of its measured actions.
    """
    index = active_index(memory)
    if index is None:
        return
    turn = memory[index]
    if not turn.get("request_id") or turn.get("question"):
        return
    keys = {
        _signature(op)[:2]
        for op in turn.get("steps", ())
        if "distance_m" in op or "angle_deg" in op
    }
    if keys and (
        index < len(memory) - 1
        or any(_signature(op)[:2] in keys for op in proposal.get("skills", ()))
    ):
        result["revision_of"] = turn["request_id"]


def offer_links(schema, data, index):
    """Only repeated actions need model-side disambiguation. References are
    scoped to the last plan, never sent to the controller or kept as step IDs.
    """
    turns = list(data["operation_memory"])
    prior = turns[index].get("steps", ())
    keys = [_signature(op)[:2] for op in prior]
    if len(keys) == len(set(keys)):
        return False
    refs = [str(i + 1) for i in range(len(prior))]
    turns[index] = dict(
        turns[index], steps=[dict(op, operation_id=ref) for op, ref in zip(prior, refs)]
    )
    data["operation_memory"] = turns
    ready = next(
        s for s in schema["anyOf"] if s["properties"]["status"]["const"] == "ready"
    )
    for variant in ready["properties"]["skills"]["items"]["anyOf"]:
        variant["properties"]["prior_operation"] = {"enum": refs}
    return True


def _correspondence(prior, steps):
    old = [_signature(op) for op in prior]
    new = [_signature(op) for op in steps]
    links = {}
    used = set()
    for i, op in enumerate(steps):
        if "prior_operation" not in op:
            continue
        j = int(op["prior_operation"]) - 1
        # A model link cannot redirect a distinct, unchanged action to a
        # different member of a repeated group just to justify its number.
        if (
            not 0 <= j < len(old)
            or j in used
            or old[j][:2] != new[i][:2]
            or (new[i] in old and new[i] != old[j])
        ):
            raise NeedsClarification("quantity_unconfirmed")
        links[i] = j
        used.add(j)

    # Resolve distinct repeated actions first. A mutable qualifier can help
    # break ties but never borrow a measure from a different source/skill.
    for fields in ((0, 1, 2, 3, 4), (0, 1, 2, 4), (0, 1, 3, 4), (0, 1)):

        def group(signatures, taken, fields=fields):
            groups = defaultdict(list)
            for idx, sig in enumerate(signatures):
                if idx not in taken:
                    groups[tuple(sig[f] for f in fields)].append(idx)
            return groups

        left = group(old, used)
        right = group(new, links)
        for key in left.keys() & right.keys():
            if len(left[key]) == len(right[key]) == 1:
                i, j = right[key][0], left[key][0]
                links[i] = j
                used.add(j)
    return links


def check_revision(steps, current, memory):
    """Validate inherited parameters after instance resolution, before publication."""
    index = active_index(memory)
    if index is None or memory[index].get("question"):
        return
    prior = memory[index].get("steps", ())
    if not prior or not any(field in op for field in current for op in prior):
        return
    links = _correspondence(prior, steps)
    revising = (
        index < len(memory) - 1
        or len(links) > 1
        or any(current.values())
        or any(
            "prior_operation" in op or any(field in op for field in current)
            for op in steps
        )
    )
    for field, values in current.items():
        applied = False
        inherited = False
        for i, op in enumerate(steps):
            previous = prior[links[i]] if i in links else {}
            if field not in op:
                if (
                    field in previous
                    and op.get("relation") == previous.get("relation")
                    and revising
                ):
                    raise NeedsClarification("quantity_unconfirmed")
                continue
            if op.get("quantity_text") in values:
                applied = True
                continue
            if field not in previous or abs(previous[field] - op[field]) > 1e-8:
                raise NeedsClarification("quantity_unconfirmed")
            inherited = True
        if values and inherited and not applied:
            raise NeedsClarification("quantity_unconfirmed")
