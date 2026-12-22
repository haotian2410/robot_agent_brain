"""One layout declaration per material. Only the binder supplies instance IDs.

The compact grammar is private. U selects new materials, selectors, or a
reference to an existing set. The public ArrangementSpec retains the two
views needed by geometry (slots) and identity binding (members).
"""
from __future__ import annotations

from collections import Counter
from copy import deepcopy

VERSION = "u.layout.v4"
READABLE_VERSIONS = {"u.layout.v2", "u.layout.v3", VERSION}
LINE_AXES = {"row": "x", "column": "y"}


def typed_layout(pipeline):
    provider = getattr(pipeline, "understanding", None)
    return (getattr(provider, "fusion_router", None) is not None
            and getattr(provider, "understanding_wire_format", None) == "compact_v1")


def _object(fields, *required):
    return {"type": "object", "additionalProperties": False,
            "properties": fields, "required": list(required)}


def _const(name):
    return {"type": "string", "const": name}


def _available(context):
    """Finite references, scoped to the supplied snapshot, never model-provided IDs."""
    groups = {}
    table = context.get("primary_table_object_id")
    current = next((e["ids"] for e in (context.get("focus") or {}).values() if e.get("current")), [])
    previous = {}
    for obj in context.get("objects", []):
        name, kind = obj.get("semantic_name"), obj.get("category")
        oid = obj.get("object_id")
        if (not name or type(oid) is not int or oid == table
                or kind in {"robot", "sensor", "end_effector", "surface", "support"}):
            continue
        scopes = ["scene"]
        if table is not None and obj.get("support") == table:
            scopes.append("table")
        if oid in current:
            previous[oid] = name
            scopes.append("previous")
        for scope in scopes:
            for key in (f"asset:{name}", f"class:{kind}" if kind else None):
                if key:
                    groups.setdefault(f"{scope}:{key}", []).append((name, oid))
    # A named subset cannot expand beyond the confirmed focus. A group
    # with missing members must not silently shrink to the survivors.
    if len(previous) != len(current):
        return {k: v for k, v in groups.items() if not k.startswith("previous:")}
    groups = {k: v for k, v in groups.items()
              if not k.startswith("previous:") or len(v) < len(current)}
    if current:
        groups["previous:all"] = [(previous[i], i) for i in current]
    return groups


def _material_options(defs, literals):
    choices = [_object({"via": _const("missing")}, "via")]
    for branch in defs["ArrangementItems"]["anyOf"]:
        props = branch["properties"]
        mode = props["mo"]["const"]
        label = deepcopy(defs["ArrangementItem"])
        if mode == "counts":
            label["required"] = ["ay", "ct"]
            # A single material already has its own branch, including
            # the delegated minimum. Counts is for multiple material rows.
            props["as"]["minItems"] = 2
        else:
            label["properties"].pop("ct")
        props["as"]["items"] = label
        sources = [("delegated", {**props["rc"], "minimum": 2})]
        if mode != "counts":
            # Both dimensions are already on the pattern. Do not ask a
            # model to repeat their product as a material count.
            sources.insert(0, ("grid", None))
        if literals:
            sources.extend([("given", {**props["rc"], "enum": literals}),
                            ("at_least", {**props["rc"], "enum": literals})])
        if len(literals) >= 2:
            sources.append(("range", props["rc"]))
        for via, quantity in sources:
            fields = {"via": _const(via), "mo": props["mo"], "c": props["c"]}
            if mode != "single":
                fields["nd"] = props["nd"]
            if via == "range":
                fields["ql"] = fields["qu"] = {**props["rc"], "enum": literals}
            fields["as"] = props["as"]
            if mode == "sequence":
                fields["uq"] = props["uq"]
            if mode != "counts" and quantity is not None:
                fields["rc"] = quantity
            choices.append(_object(fields, *fields))
    return {"anyOf": choices}


def _region_options(definition, snapshot, evidence):
    """All layout modes share one set of support and landmark references.

    This path never has a Python-inferred create/rearrange hint. Select
    from the snapshot before sampling either operation. Null dimensions
    and omitted margins use the existing ArrangementRegion defaults.
    """
    from .request_schema import layout_landmarks
    names = layout_landmarks(snapshot, evidence.text, typed=True, grant=evidence.references)
    options = []
    for region in definition["anyOf"]:
        fields = region["properties"]
        fields["sv"] = {"type": "string", "enum": ["table", *names]}
        if "ah" in fields:
            if not names:
                continue
            fields["ah"] = {"type": "string", "enum": names}
        if not evidence.lengths:
            for key in ("wm", "wd", "mg"):
                fields.pop(key, None)
        if fields["ki"]["const"] == "surface_region":
            # Unspecified locations allow rigid translation. A user
            # requesting the center explicitly has not granted that.
            region["required"].append("yd")
            fields["yd"].pop("default", None)
            if not evidence.placement[1]:
                fields["yd"]["enum"] = [v for v in fields["yd"]["enum"] if v != "center"]
        options.append(region)
    definition["anyOf"] = options


def _granted_members(counts, filters):
    """The current step owns a set, not the entire same-name inventory."""
    if (not counts or any(not name or type(n) is not int or n < 1 for name, n in counts.items())
            or sum(counts.values()) > 1000):
        raise ValueError("context_reference_count_conflict")
    choices = [_object({"ay": _const(name), "ct": {"type": "integer", "const": n},
                        **filters}, "ay", "ct") for name, n in counts.items()]
    return _object({"via": _const("existing"),
                    "as": {"type": "array", "items": {"anyOf": choices},
                           "minItems": len(counts), "maxItems": len(counts)},
                    "uq": {"type": "array", "items": {"type": "string", "enum": list(counts)},
                           "minItems": sum(counts.values()), "maxItems": sum(counts.values())}},
                   "via", "as")


def specialize_layout(defs, *, whole_group, context, evidence, member_counts=None, allow_unions=False):
    from .fusion_roles import selection_filters

    # The same literal set used by edits. No number is associated with a
    # noun, no assignment is made from the order of mentions, and a user
    # count can never override a decoded item in a later stage.
    literals = sorted({int(n) for n, _ in evidence.quantities if 1 <= n <= 1000})
    spec = defs["ArrangementSpec"]
    existing = deepcopy(spec)
    for branch in (spec, existing):
        branch["properties"]["bs"] = _const("original" if context.get("basis") == "original" else "current")
        for field in ("mb", "ls"):
            branch["properties"].pop(field)
        branch["required"] = [k for k in branch["required"] if k not in {"mb", "ls"}]
    spec["properties"]["op"] = {"type": "string", "enum": ["create", "append", "replace"]}
    _region_options(defs["ArrangementRegion"], context, evidence)
    for pattern in defs["ArrangementPattern"]["anyOf"]:
        props = pattern["properties"]
        kind = props["ki"]["const"]
        if kind in {"grid", "checker"}:
            # A missing dimension may still be automatic. Ask for the two
            # nullable slots explicitly, not a second free-text description.
            props.pop("de", None)
            for dim in ("rw", "cx"):
                if dim in props and dim not in pattern["required"]:
                    pattern["required"].append(dim)
        if kind in {"line", "alternating"} and "ax" in props:
            props["ax"] = {"type": "string", "enum": list(LINE_AXES)}
            if "ax" not in pattern["required"]:
                pattern["required"].append("ax")
    # Each filter is scoped to its own member, just like an edit role.
    # Only actual scene names can anchor a spatial filter.
    entities = defs["TaskEntity"]
    filters = {}
    for entry in entities.get("anyOf", [entities]):
        for key in ("cl", "tg", "si", "ex"):
            field = entry["properties"][key]
            if field != filters.setdefault(key, field):
                raise ValueError("layout_selector_schema_conflict")
    filters = {k: v for k, v in filters.items() if v.get("maxItems") != 0}
    names = {o["semantic_name"] for o in context.get("objects", []) if o.get("semantic_name")}
    filters["by"] = selection_filters(references=names | {"table"})
    existing["properties"]["op"] = _const("rearrange")
    if member_counts is not None:
        existing["properties"]["it"] = _granted_members(member_counts, filters)
        defs["ArrangementSpec"] = {"anyOf": [existing]}
        return {}
    item = defs["ArrangementItem"]["properties"]
    count = {**item["ct"], "enum": sorted({1, *literals})}
    selector = _object({**item, "ct": count, **filters}, "ay", "ct")
    named = _object({"via": _const("existing"),
                     "as": {"type": "array", "items": selector, "minItems": 1},
                     "uq": {"type": "array", "items": item["ay"], "minItems": 1}},
                    "via", "as")
    refs = []
    groups = _available(context)
    if whole_group and "previous:all" not in groups:
        refs.insert(0, _const("previous_group"))
    if any(a.get("members_complete") for a in context.get("arrangements", [])):
        refs.append(_const("registered"))
    if groups:
        refs.append({"type": "string", "enum": sorted(groups)})
        if allow_unions and len(groups) > 1:
            # One disjoint inventory per requested whole set. Do not make U
            # recount the visible instances or infer counts from a noun.
            refs.append({"type": "array", "items": {"type": "string", "enum": sorted(groups)},
                         "minItems": 2, "uniqueItems": True})
    refs.append(named)
    existing["properties"]["it"] = {"anyOf": refs}
    defs["ArrangementItems"] = _material_options(defs, literals)
    defs["ArrangementSpec"] = {"anyOf": [existing, spec]}
    return inventory_summary(groups)


def inventory_summary(groups):
    """Reveal the contents of mixed sets without sending IDs a second time."""
    summary = {}
    for name, members in sorted(groups.items()):
        by_asset = Counter(asset for asset, _ in members)
        summary[name] = (len(members) if len(by_asset) == 1 else
                         {"count": len(members), "by_asset": dict(sorted(by_asset.items()))})
    return summary


def _named(spec, items):
    materials, members, slots = [], [], []
    predicates = list(items.get("ls", []))  # earlier v3 captures
    for index, selection in enumerate(items["as"], 1):
        name, n = selection["ay"], selection["ct"]
        materials.append({"ay": name, "ct": n})
        if len(slots) + n > 1000:
            raise ValueError("scene_layout_count_limit_exceeded")
        slots.extend([name] * n)
        role = {"id": f"m{index}", "n": name, "c": "object", "ct": n}
        if n > 1:
            role["qm"] = "all"
        for condition in selection.get("by", ()):
            predicates.append({"su": role["id"], "sc": "selection", **condition})
        members.append({**role, **{k: v for k, v in selection.items() if k not in {"ay", "ct", "by"}}})
    spec["mb"] = members
    spec["ls"] = predicates
    spec["it"] = {"mo": "counts", "as": materials, "rc": len(slots), "cm": "exact"}
    if order := items.get("uq"):
        if Counter(order) != Counter(slots):
            raise ValueError("scene_layout_instance_count_mismatch")
        spec["it"].update(mo="sequence", uq=order)


def _inventory(spec, ref, context, bindings):
    if spec["bs"] == "original" and context.get("basis") != "original":
        context = context.get("original_snapshot") or {}
    if ref == "registered":
        record = next((a for a in context.get("arrangements", [])
                       if a["arrangement_id"] == spec["ai"] and a["members_complete"]), None)
        if not record:
            raise ValueError("scene_layout_arrangement_missing")
        pairs = [(s["asset_alias"], s["object_id"]) for s in record["slots"]]
    elif isinstance(ref, list):
        groups = _available(context)
        if len(ref) < 2 or any(not groups.get(key) for key in ref):
            raise ValueError("scene_layout_inventory_unavailable")
        pairs = [p for key in ref for p in groups[key]]
        if len({oid for _, oid in pairs}) != len(pairs):
            raise ValueError("scene_layout_inventory_overlap")
    else:
        pairs = _available(context).get(ref, [])
    if not pairs or not all(name for name, _ in pairs):
        raise ValueError("scene_layout_inventory_unavailable")
    by_name = {}
    for name, oid in pairs:
        by_name.setdefault(name, []).append(oid)
    _named(spec, {"as": [{"ay": name, "ct": len(ids)} for name, ids in by_name.items()],
                  "uq": [name for name, _ in pairs]})
    if ref == "registered":
        spec.pop("mb")  # The registered slot record is authoritative.
        return
    if isinstance(ref, str) and ":class:" in ref:
        spec["it"]["c"] = ref.split(":", 2)[2]
    for member in spec["mb"]:
        if bindings is None:
            member["si"] = by_name[member["n"]]
        else:
            bindings[member["id"]] = by_name[member["n"]]


def _history_members(spec, counts):
    if (spec.get("op") != "rearrange" or not counts or
            any(not key or type(n) is not int or n < 1 for key,n in counts.items())):
        raise ValueError("layout_previous_group_unavailable")
    spec["it"] = {"mo":"counts", "as":[{"ay":name,"ct":n} for name,n in counts.items()],
                  "rc":sum(counts.values()), "cm":"exact"}
    # These are local role identifiers. The existing authority and session
    # checks still bind the confirmed subset and reject missing instances.
    spec["mb"] = [{"id":f"member{i}", "n":name, "c":"object", "ct":n, "qm":"all",
                   "dz":True, "aa":True}
                  for i,(name,n) in enumerate(counts.items(),1)]


def expand_layout(raw, counts, context=None, bindings=None):
    if raw.get("s") != "accepted":
        return raw
    value = deepcopy(raw)
    spec = value["at"]
    pattern = spec["pn"]
    if pattern.get("ax") in LINE_AXES:
        pattern["ax"] = LINE_AXES[pattern["ax"]]
    items = spec["it"]
    if items == "previous_group":
        _history_members(spec, counts)
        return value
    current = value["v"] != "u.layout.v2"
    if current and spec["op"] == "rearrange":
        if isinstance(items, (str, list)):
            _inventory(spec, items, context or {}, bindings)
        elif items["via"] == "inventory":
            _inventory(spec, items["group"], context or {}, bindings)
        else:
            _named(spec, items)
        return value
    source = items.pop("via")
    if source == "missing":
        from ..response_language import language
        question = ("How many objects should I arrange, or should I choose the number?"
                    if language() == "en-US" else "要用多少个物体来摆？也可以让我决定数量。")
        return {"v":value["v"], "s":"clarification_required", "k":"scene_layout","q":question}
    if source == "existing" and spec.get("op") != "rearrange":
        raise ValueError("scene_layout_member_scope_conflict")
    if source == "grid":
        if not (pattern.get("rw") and pattern.get("cx")):
            raise ValueError("scene_layout_grid_dimensions_required")
        if "rc" not in items and items["mo"] != "counts":
            items["rc"] = pattern["rw"] * pattern["cx"]
    if source == "range":
        source = "delegated"
    items["cm"] = {"delegated":"auto", "at_least":"at_least"}.get(source, "exact")
    if source == "delegated":
        items["af"] = True
    if items["mo"] == "counts":
        items["rc"] = sum(a["ct"] for a in items["as"])
    if items["mo"] == "single":
        items["as"][0]["ct"] = items["rc"]
    if current and source == "delegated" and "ql" not in items and items["rc"] < 2:
        raise ValueError("scene_layout_auto_quantity_invalid")
    return value
