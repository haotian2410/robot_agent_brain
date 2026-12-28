"""U-Edit: each participant belongs to an action, never to a free ID list.

Two reference namespaces: use refers to an earlier action in this payload,
fh to an authorised entry from the current request's history.
"""
from __future__ import annotations


def restrict_existing_counts(defs, literals, members):
    """A visible inventory is not permission to edit that many objects.

    Authorize numerals from this step or a bound set, without choosing the
    noun they belong to. 'all' and new assets have separate wire branches.
    """
    allowed = {1, *literals.pools}
    for role, group in (members or {}).items():
        if role != "exclude":
            allowed.update(group.values())
            allowed.add(sum(group.values()))
    for key in ("TaskEntityWire", "ReferenceRole"):
        entity = defs.get(key, {})
        for choice in entity.get("anyOf", [entity]):
            count = choice.get("properties", {}).get("ct", {})
            for mode in count.get("anyOf", [count]):
                if mode.get("type") == "integer" and "const" not in mode:
                    mode["enum"] = sorted(allowed.intersection(mode.get("enum", allowed)))
    _scope_placement_reference(defs, members or {})


def separate_unary_directions(defs):
    """One named role: don't invite a second copy of it on a unary filter.

    Explicit binary predicates (left_of etc.) and placement references are
    independent branches and keep their required landmarks.
    """
    from ..contracts.spatial import HALF_SPATIAL_RELATIONS

    entity = defs.get("TaskEntityWire", {})
    for branch in entity.get("anyOf", [entity]):
        filters = branch.get("properties", {}).get("by", {})
        for option in filters.get("anyOf", [filters]):
            for item in option.get("items", {}).get("anyOf", []):
                props = item.get("properties", {})
                if ("rf" in props and "rf" not in item.get("required", ())
                        and set(props.get("rl", {}).get("enum", ())) == HALF_SPATIAL_RELATIONS):
                    del props["rf"]


def _scope_placement_reference(defs, members):
    """Keep an inherited landmark separate from nouns authorized as subjects."""
    from copy import deepcopy

    landmark = members.get("reference") or members.get("destination")
    if not landmark or sum(landmark.values()) != 1 or "table" in landmark:
        return
    for rule in defs.get("PlacementGoal", {}).get("anyOf", []):
        anchor = rule["properties"]["rf"] = deepcopy(rule["properties"]["rf"])
        # A bound placement landmark belongs to this step's external
        # reference grant. A same-payload action ordinal cannot name it.
        # Preserve reuse in subjects, selectors and unbound placements.
        if "anyOf" in anchor:
            anchor["anyOf"] = [
                option for option in anchor["anyOf"]
                if "use" not in option.get("properties", {})
            ]
        for variant in anchor.get("anyOf", []):
            key = variant.get("$ref", "").rsplit("/", 1)[-1]
            if key not in ("ReferenceRole", "TaskEntityWire"):
                continue
            if "BoundLandmark" not in defs:
                source = deepcopy(defs[key])
                for branch in source.get("anyOf", [source]):
                    noun = branch.get("properties", {}).get("n", {})
                    if noun.get("type") == "string" and "const" not in noun:
                        noun["enum"] = sorted(landmark)
                defs["BoundLandmark"] = source
            variant["$ref"] = "#/$defs/BoundLandmark"


def duplicate_effect(error):
    """Read the failed wire constraint, before generated role IDs hide repetitions."""
    if error.validator == "uniqueItems" and list(error.absolute_path) == ["se", "o"]:
        if all(isinstance(item, dict) and item.get("op") == "add" for item in error.instance):
            return "duplicate_creation_target"
        return "duplicate_edit_effect"
    return next((issue for child in error.context if (issue := duplicate_effect(child))), None)


def history_slots(context):
    """Keep versioned handles out of generated text and grammar.

    Opening the same task in a new session must not change which tokens
    the model has to copy. Resolve slots against this request alone.
    """
    result = {}
    for i, (key, entry) in enumerate((context.get("focus") or {}).items(), 1):
        names = list(dict.fromkeys(entry["names"]))
        if len(names) == 1:
            result[f"r{i}"] = (key, None)
        elif names:
            # A mixed set may contain both the source and the landmark.
            # Publish its true partitions. No current instruction, name
            # guess or unrelated instance enters these choices.
            result[f"r{i}.all"] = (key, None)
            for name in names:
                result[f"r{i}.of.{name}"] = (key, name)
    return result


def project_references(request):
    context = request.scene_context
    slots = history_slots(context)
    if not slots:
        return request
    entries = {}
    for slot, (key, name) in slots.items():
        item = context["focus"][key]
        if name is not None:
            ids = [oid for term,oid in zip(item["names"],item["ids"],strict=True) if term == name]
            item = {**item, "names":[name] * len(ids), "ids":ids}
            # A derived subset is not the caller's whole active focus.
            item.pop("current", None)
        entries[slot] = item
    return request.model_copy(update={"scene_context": {**context, "focus": entries}})


def expand_references(value, context):
    """Restore only typed references, before checking the original authority."""
    slots = history_slots(context)
    for item in (value.get("scene_edit") or {}).get("entities") or ():
        slot = item.get("focus_handle")
        if slot is not None:
            key, name = slots[slot]
            item["focus_handle"] = key
            if name is not None:
                # A projection cannot silently alter a filtered noun.
                if set(item) == {"entity_id", "focus_handle"}:
                    n = context["focus"][key]["names"].count(name)
                    item.update(semantic_name=name, count=n, category="object",
                                quantity_mode="all" if n > 1 else "single")
                elif item.get("semantic_name") != name:
                    raise ValueError("model_context_reference_unauthorized")


def inline_edit_roles(defs, keys, catalog=None, *, context=None):
    from .fusion_roles import selector_anchor, support_references
    edit = defs["SceneEditWire"]
    edit["properties"].pop("e")
    edit["required"].remove("e")
    keys.difference_update(("id", "e", "dr", "dz"))

    nouns = defs["TaskEntityWire"]
    options = nouns.get("anyOf", [nouns])
    reuse = {"type": "object", "properties": {"use": {"type": "integer", "minimum": 1}},
             "required": ["use"], "additionalProperties": False}
    subject = {"$ref": "#/$defs/TaskEntityWire"}
    reference = subject.copy()
    anchor = {"anyOf": [{"const": "table", "type": "string"}, reference, reuse]}
    selector = selector_anchor(context, reference, reuse)
    # The first option is always the plain (not focus-bound) role. Creation
    # never has a filter, earlier target, physical ID or an unbounded extent.
    original = options[0]["properties"]
    # A new item is selected once. The literal names BOTH the catalogue
    # entry and the model key, including when several entries share a noun.
    # Emitting the name, ID, and class independently invited conflicts.
    identity = {"type": "string"}
    if catalog and catalog.models:
        identity["enum"] = sorted(f"{item.name}@{item.asset_key}" for item in catalog.models)
    else:
        identity["pattern"] = r"^.+@model:[0-9]+$"
    fields = {"ak": identity,
              "ct": next(a for a in original["ct"]["anyOf"] if a.get("type") == "integer")}
    # A selected OLS variant already fixes its material and style. Passing
    # an additional open-ended description to the instance filter makes the
    # exact same asset go through semantic resolution twice. Colour, unlike
    # an OLS tag, can be applied as an instance override.
    if "cl" in original:
        fields["cl"] = original["cl"]
    defs["NewRole"] = {"type": "object", "required": ["ak","ct"],
                       "properties": fields, "additionalProperties": False}
    fresh = {"$ref": "#/$defs/NewRole"}
    scope_required = "base" in keys or any(
        {"dr", "dz"}.intersection(o["required"]) for o in options)
    for option in options:
        props = option["properties"]
        required = option["required"]
        previous = "previous_set" if "dz" in required else "previous" if "dr" in required else None
        for k in ("id", "dr", "dz"):
            props.pop(k)
            if k in required:
                required.remove(k)
        if context is not None:
            props.pop("c")
            required.remove("c")
            keys.difference_update(("c", "al", "co"))
        for k in ("si", "ex"):
            if props.get(k, {}).get("maxItems") == 0:
                props.pop(k)
        if "cl" in props and "cl" not in required:
            required.append("cl")
        if scope_required:
            if previous:
                props["base"] = {"type": "string", "const": previous}
                keys.add(previous)
            elif "enum" in props.get("base", {}) and "fh" not in required:
                props["base"] = {"type":"string", "enum":["remaining", "including_previous"]}
                keys.add("remaining")
            elif "base" not in props or "fh" in required:
                props["base"] = {"type": "string", "const": "scene"}
            if "base" not in required:
                required.append("base")
            keys.add("base")
        clause = props["by"]["items"]
        props["by"] = {"anyOf": [{"type":"string", "const":"any"}, props["by"]]}
        # Scope and spatial filters are separate. "All other objects" has
        # a different base, but no nearest or inside predicate.
        required.append("by")
        # History scope is chosen independently of colour and selection,
        # before any modifiers. A role with no colour filter has cl = null.
        rank = ("base", "n", "c", "cl", "by", "ct")
        required.sort(key=lambda k: rank.index(k) if k in rank else len(rank))
        option["properties"] = {**{k:props[k] for k in required}, **props}
        if "om" in keys:
            clause = next(b["properties"]["keep"] for b in clause["anyOf"]
                          if "keep" in b["properties"])
        for branch in clause["anyOf"]:
            if "rf" in branch["properties"]:
                branch["properties"]["rf"] = selector
    support_references(defs, reference, context)
    defs["PlacementGoal"] = _landing(defs["PlacementGoal"]["properties"], anchor)
    # Allow a single landing per action. Flat fields remain on the historical
    # contract only. A center is a region, never a separate hint.
    intent = defs["SceneEditIntent"]
    intent["anyOf"] = [b for b in intent["anyOf"] if "rf" not in b["properties"]]
    keys.difference_update(("pe", "rg", "ph", "oi", "dp"))
    for branch in intent["anyOf"]:
        props = branch["properties"]
        props["t"] = fresh if props["op"]["const"] == "add" else {"anyOf": [subject, reuse]}
        # se.o is a sequence. The canonical parser already numbers it in
        # order and the executor processes entries serially. No graph IDs
        # are needed from the model, including for a shared measurement.
        for field in ("pe", "oi", "dp"):
            props.pop(field, None)
        if "touching" in props.pop("ph", {}).get("enum", ()) and props["op"]["const"] == "add":
            props["ph"] = {"type": "string", "const": "touching"}
            keys.add("ph")
        if "rp" in props:
            props["rp"] = fresh
    keys.add("use")


def _landing(fields, anchor):
    """A region belongs to a support, an offset to a direction.

    Factor out these disjoint alternatives before sampling. The same
    direction must never be emitted again as a whole-surface region.
    """
    groups = {}
    for relation in fields["rl"]["enum"]:
        slot = ("re" if relation == "on" else
                "of" if relation in {"left_of","right_of","front_of","behind","above","below"}
                else None)
        groups.setdefault(slot, []).append(relation)
    branches = []
    for slot, relations in groups.items():
        # Choose the landmark before interpreting the direction. Committing
        # to "on" first biased relative references into tabletop regions.
        props = {"rf": anchor, "rl": {"enum": relations, "type": "string"}}
        if slot in fields:
            field = fields[slot]
            props[slot] = next(v for v in field.get("anyOf", [field]) if v.get("type") != "null")
        branches.append({"type": "object", "properties": props, "required": ["rf", "rl"],
                         "additionalProperties": False})
    return {"anyOf": branches}


def project_history(defs, view):
    """Expose one list of previously confirmed sets, most recent first.

    An operation may refer to a set as a unit, even if its members have
    different names. The only permitted sets are those already granted by
    reference_schema. IDs and counts are recovered from the original snapshot
    by the same authority check as an ordinary, filtered focus reference.
    """
    focus = view.get("focus")
    if not focus:
        return False
    entity = defs["TaskEntityWire"]
    options = entity.get("anyOf", [entity])
    permitted = {v for b in options if "fh" in b["required"]
                 for v in b["properties"]["fh"].get("enum", ())}
    choices = {k: {"names": item["names"], "size": len(item["ids"]), "role": item.get("role","focus"),
                   **({"step_result":True} if item.get("step_result") else {}),
                   **({"current":True} if item.get("current") else {})}
               for k, item in focus.items() if k in permitted}
    if not choices:
        return False
    whole = {"type": "object", "additionalProperties": False, "required": ["fh"],
             "properties": {"fh": {"type": "string", "enum": list(choices)}}}
    defs["TaskEntityWire"] = {"anyOf": [whole, *options]}
    if "ReferenceRole" in defs:
        anchor = defs["ReferenceRole"]
        defs["ReferenceRole"] = {"anyOf": [whole, *anchor.get("anyOf", [anchor])]}
    # One landing always requires one landmark. A role referring to a
    # multi-instance group must first be narrowed by name or a selector.
    if any(item["size"] > 1 for item in choices.values()):
        one = [key for key,item in choices.items() if item["size"] == 1]
        for rule in defs["PlacementGoal"]["anyOf"]:
            anchors = rule["properties"]["rf"]["anyOf"]
            for alternative in anchors:
                if "$ref" not in alternative:
                    continue
                base = alternative["$ref"].split("/")[-1]
                if "LandingReference" not in defs:
                    allowed = [o for o in defs[base]["anyOf"] if o is not whole]
                    if one:
                        allowed.insert(0, {**whole, "properties":{"fh":{"type":"string","enum":one}}})
                    defs["LandingReference"] = {"anyOf":allowed}
                alternative["$ref"] = "#/$defs/LandingReference"
    # A previous singleton is not a plural group. Do not present a second
    # conflicting statement about which group "them" must mean.
    view["focus"] = choices
    for derived in ("focused_member_counts", "focus_markers", "dialogue_annotation"):
        view.pop(derived, None)
    return True


def materialize_edit_roles(body):
    """Assign deterministic local keys to the validated, private response."""
    roles = body["e"] = []
    results = []

    def bind(role):
        if role == "table":
            return role
        if "unlisted" in role:
            from .fusion_roles import UnlistedNoun
            raise UnlistedNoun(role["unlisted"])
        if "use" in role:
            earlier = role["use"]
            if not 1 <= earlier <= len(results) or results[earlier - 1] is None:
                raise ValueError("edit_reference_unavailable")
            return results[earlier - 1]
        key = role["id"] = f"e{len(roles)+1}"
        if "ak" in role:
            # The catalog grant belongs to this role. Write the choice
            # exactly once while interning it, including for replacements.
            name, asset_key = role.pop("ak").rsplit("@", 1)
            role.update(n=name, c="object")
            body.setdefault("ch", []).append({"id": key, "ak": asset_key})
        if "n" in role:
            role.setdefault("c", "object")
        roles.append(role)
        scope = role.get("base")
        if scope in ("remaining", "including_previous"):
            role["base"] = "except_focus" if scope == "remaining" else "scene"
        if scope in ("previous", "previous_set"):
            role["dr" if scope == "previous" else "dz"] = True
            del role["base"]
        if role.get("by") == "any":
            role.pop("by")
        for clause in role.get("by", ()):
            predicate = clause.get("keep", clause)
            if "rf" in predicate:
                predicate["rf"] = bind(predicate["rf"])
        return key

    for op in body["o"]:
        op["t"] = bind(op["t"])
        if "rp" in op:
            op["rp"] = bind(op["rp"])
        if "pl" in op:
            op["pl"]["rf"] = bind(op["pl"]["rf"])
        results.append(None if op["op"] == "remove" else op.get("rp", op["t"]))
