"""A role carries one quantity, not four separately predicted switches.

Projection is purely structural. No instruction, object catalogue or session is
available to the decoder. Only a validated fusion response can reach it.
"""
from __future__ import annotations

from copy import deepcopy
import re


_WIRE_REVISION = 15
VERSION = f"u.roles.v{_WIRE_REVISION}"
READABLE_VERSIONS = {f"u.roles.v{v}" for v in range(2, _WIRE_REVISION + 1)}
_INLINE_EDITS = {f"u.roles.v{v}" for v in range(11, _WIRE_REVISION + 1)}
_INLINE_QUERIES = _INLINE_EDITS | {"u.roles.v10"}
_ROLE_OPERATIONS = READABLE_VERSIONS - {"u.roles.v2", "u.roles.v3"}
ROLE_DOMAINS = {"scene_query", "scene_edit", "robot_task"}

# Permit a reference to earlier members, without deciding which (if any)
# role uses it. "Other" can refer to members of the current clause instead.
_OTHER = re.compile(
    r"另[一两二三四五六七八九十\d几]|另外|其他|其它|其余|剩下|剩余|余下|别的|"
    r"\b(?:others?|remaining|another|the rest)\b", re.I)

# A capability of this utterance, not an inference of which participant or
# how many instances to move. Implicit groups must be verified as OLS classes
# after U. Plural focus is resolved against the saved ID set.
_COLLECTIVE = re.compile(
    r"所有|全部|都|全体|全[拿抓放搬移删改换选清]|每[一件个只种支]|各[个件只]|一并|全数|剩下|其余|其他|其它|们|这些|那些"
    r"|\b(?:all|every|each|both|remaining|them|these|those|others|[a-z]{3,}s)\b", re.I)


def has_group_reference(text):
    """Grant the group option to the model, without picking a set or count."""
    return bool(_COLLECTIVE.search(text))


def may_change_members(text):
    """Allow a complement of the earlier focus, never freeze the old pair."""
    from .request_schema import EXCLUSION_CUE
    # Explicit subtraction and a reference to the previous turn are
    # distinct privileges. Don't reuse part of the same token for both.
    return bool(_OTHER.search(EXCLUSION_CUE.sub(" ", text)))


def project_focus(context, markers, dialogue, instruction):
    """Positive references and an optional set difference confer distinct rights."""
    from collections import Counter
    if markers:
        context["focus_markers"] = markers
    allowed = markers.get("dialogue_ref_set")
    complement = may_change_members(instruction)
    if not (allowed or complement) or dialogue is None:
        return
    ids = set(dialogue.last_entity_ids or [dialogue.last_entity_id]) - {None}
    members = [obj["semantic_name"] for obj in context.get("objects", ()) if obj["object_id"] in ids]
    if allowed:
        context["focused_member_counts"] = dict(Counter(n for n in members if n in allowed))
    if complement and members and len(members) == len(ids) and not dialogue.incomplete_focus_set:
        # No new positive binding handle, no slot forcing the rest to
        # contain exactly N members. Binding uses the original session IDs.
        context["except_focus"] = {"excluded_counts": dict(Counter(members))}


def _transfer_references(defs):
    """A transfer destination determines the landing reference by contract."""
    landing = deepcopy(defs["PlacementTarget"])
    for variant in landing["anyOf"]:
        variant["properties"].pop("rf")
        variant["required"] = [k for k in variant["required"] if k != "rf"]
    defs["TransferLocation"] = landing
    for branch in defs["RobotOperationWire"]["anyOf"]:
        props = branch["properties"]
        if "ds" not in branch["required"] or "pt" not in props:
            continue
        # pull the duplicate key out of measured and ordinary placements
        target = props["pt"]
        for item in target.get("anyOf", (target,)):
            if item.get("$ref") == "#/$defs/PlacementTarget":
                item["$ref"] = "#/$defs/TransferLocation"
            elif "properties" in item and "rf" in item["properties"]:
                item["properties"].pop("rf")
                item["required"] = [k for k in item.get("required", ()) if k != "rf"]


def _travel_variants(branches, lengths):
    """Expose one travel slot, with the unit belonging to the user's quote.

    The full wire also supports an independent floating-point distance in
    metres. Compact roles never convey it, not even on the repair path.
    """
    for branch in branches:
        props = branch["properties"]
        kind = props["op"]
        names = set(kind.get("enum", [kind.get("const")]))
        if names == {"translate"} and ("dm" in props or "ms" in props):
            # Start from the unspecialized edit branch. The two legacy
            # variants are reproduced below with a single required field.
            continue
        for key in ("dm", "ms", "me"):
            props.pop(key, None)
        if names <= {"move", "translate"}:
            for key, tag in (("me", "MeasuredLength"), ("ms", "MotionScale")):
                if key == "me" and not lengths:
                    continue
                yield {**branch, "properties": {**props, key: {"$ref": "#/$defs/" + tag}},
                       "required": [*branch["required"], key]}
        elif lengths and names & {"open", "close"}:
            stroke = names & {"open", "close"}
            yield {**branch, "properties": {**props, "op": {"enum": sorted(stroke)},
                                             "me": {"$ref": "#/$defs/MeasuredLength"}}}
            if names - stroke:
                yield {**branch, "properties": {**props, "op": {"enum": sorted(names - stroke)}}}
        else:
            yield branch


def _quote_lengths(defs, keys, literals):
    """One quote, one owner. Neither the unit nor the slot is guessed twice."""
    if "MeasuredLength" not in defs:
        return
    options = list(literals.lengths)
    instruction = literals.text
    keys.difference_update(("fd", "qp", "cs", "un", "vl", "dm"))
    for kind in ("SceneEditIntent", "RobotOperationWire"):
        if kind in defs:
            defs[kind]["anyOf"] = list(_travel_variants(defs[kind]["anyOf"], options))
    if options:
        defs["MeasuredLength"] = {"type": "string", "enum": options}
    else:
        keys.discard("bs")

    def rewrite(node):
        if isinstance(node, list):
            for child in node:
                rewrite(child)
        elif isinstance(node, dict):
            props = node.get("properties", {})
            if "me" in props:
                if "bs" in props:
                    # Provenance is determined by the supplied phrase. Do
                    # not invite an unrequested switch to tool coordinates.
                    props.pop("bz", None)
                    # The model is choosing a convention, not supplying a
                    # computed offset. Make a bare distance a first-class
                    # answer so the constrained decoder needn't infer it
                    # from an optional end-of-object token.
                    if options:
                        basis = props["bs"]
                        basis.pop("default", None)
                        basis["enum"] = ["unspecified", *basis["enum"]]
                        node["required"] = list(dict.fromkeys([*node.get("required", []), "bs"]))
                    # The role owns its own measurement convention. Never
                    # constrain every offset by a single whole-sentence guess.
                    if not re.search(r"局部|坐标系|相对.*朝向|机器人基|底座|local|frame|robot base", instruction, re.I):
                        props.pop("fr", None)
                        keys.discard("fr")
                    keys.discard("bz")
                # A landing with an explicit basis sometimes uses an
                # inline, even narrower definition instead of the $ref.
                quote = props["me"].get("properties", {}).get("qp", {}).get("const")
                if quote is not None:
                    if quote not in options:
                        raise ValueError("measurement_source_mismatch")
                    props["me"] = {"type": "string", "const": quote}
                if not options and "me" not in node.get("required", ()):
                    del props["me"]
            for child in node.values():
                rewrite(child)
    rewrite(defs)


def _materialize_lengths(op, number_in_plan):
    from ..contracts.measured_length import quoted_length
    # Each of these slots has a single meaning in the canonical protocol.
    for owner, field in ((op, "distance_m"), (op.get("pe"), "placement_offset"),
                         ((op.get("pt") or {}).get("of"), "placement_offset"),
                         ((op.get("pl") or {}).get("of"), "placement_offset")):
        if not owner or owner.get("me") is None:
            continue
        quote = owner["me"]
        if owner.get("bs") == "unspecified":
            owner.update(bs="reference_boundary", bz="product_default")
        value, unit = quoted_length(quote)
        owner["me"] = dict(oi=op.get("oi") or f"op-{number_in_plan}", fd=field, cs=quote,
                           qp=quote, vl=value, un=unit)


def selection_filters(*, references=None):
    """Selection belongs to the participant. A destination is part of the action."""
    from ..contracts.spatial import (EXTREME_SPATIAL_RELATIONS, HALF_SPATIAL_RELATIONS,
                                     BINARY_SPATIAL_RELATIONS)

    def predicate(types, *, reference=False, optional=False):
        fields = {"rl": {"enum": sorted(str(x) for x in types)}}
        if reference or optional:
            fields["rf"] = {"type": "string", "minLength": 1}
            if references is not None:
                fields["rf"]["enum"] = sorted(set(references))
        return {"type": "object", "properties": fields, "additionalProperties": False,
                "required": ["rl", "rf"] if reference else ["rl"]}

    return {"type": "array", "minItems": 1, "items": {"anyOf": [
        predicate(EXTREME_SPATIAL_RELATIONS),
        predicate(HALF_SPATIAL_RELATIONS, optional=True),
        predicate(BINARY_SPATIAL_RELATIONS, reference=True),
    ]}}





def selector_anchor(context, ref, *local):
    """An implicit default work surface isn't a filter on existing objects."""
    names = (context or {}).get("reference_names", (context or {}).get("query_names"))
    refs = [ref, *local]
    if names is None or ["table"] in names["names"].values():
        refs.insert(0, {"const":"table", "type":"string"})
    return {"anyOf": refs} if len(refs) > 1 else ref


def support_references(defs, ref, context):
    """A translated support can anchor a filter without becoming an edit target.

    Only a named plain role gets the extra surface names. Do not widen an
    issued focus handle or make a surface available for scene creation.
    """
    supports = {obj["semantic_name"] for obj in (context or {}).get("objects", ())
                if obj.get("semantic_name") and obj.get("category") in {"support", "surface"}}
    supports.discard("table")
    if not supports:
        return
    noun = defs["TaskEntityWire"]
    additions = {}
    for index, option in enumerate(noun.get("anyOf", [noun])):
        names = option["properties"]["n"].get("enum")
        if (names and supports.difference(names) and not set(option["required"]) & {"fh","dr","dz"}
                and option["properties"].get("base", {}).get("const") not in {"previous","previous_set"}):
            additions[index] = sorted(supports.union(names))
    if additions:
        ref["$ref"] = "#/$defs/ReferenceRole"
        definition = defs["ReferenceRole"] = deepcopy(noun)
        for index, names in additions.items():
            definition.get("anyOf", [definition])[index]["properties"]["n"]["enum"] = names


def project_grammar(schema, keys, route, literals, names=(), *, reference_context=None, catalog=None,
                    scoped_counts=False, step_references=None):
    """Reduce entities AFTER access restrictions; never widen an ID grant."""
    if route not in ROLE_DOMAINS:
        return
    instruction = literals.text
    from .request_schema import EXCLUSION_CUE
    # Match the same permission used for an explicit ID exclusion. U alone
    # decides which participant and nouns the exclusion belongs to.
    allow_exclusion = EXCLUSION_CUE.search(instruction)
    # With typed context, only C+D can grant a complement. Words describing
    # other attributes or dimensions are not references to previous objects.
    allow_other = ("exclude" in step_references if step_references is not None
                   else may_change_members(instruction))
    for branch in schema["anyOf"]:
        branch["properties"]["v"]["const"] = VERSION
        if route == "robot_task":
            branch["properties"].pop("r", None)
    if route == "robot_task":
        _transfer_references(schema["$defs"])
        for key in ("ParseRelation", "RelationScope", "SpatialRelationType"):
            schema["$defs"].pop(key, None)
    if route == "scene_edit":
        defs = schema["$defs"]
        edit = defs["SceneEditWire"]["properties"]
        # D owns temporal repetition. Within one goal each distinct edit
        # (including its inline participants) describes one effect.
        edit["o"]["uniqueItems"] = True
        edit.pop("r")
        edit.pop("ch")
        keys.discard("ch")
        defs.pop("AssetChoiceWire")
        for key in ("SpatialRelation", "RelationScope", "SpatialRelationType"):
            defs.pop(key, None)
        # Duplicating creation colour on both the entity and add gave
        # conflicting instructions. Updates still own their own value.
        for op in defs["SceneEditIntent"]["anyOf"]:
            if op["properties"]["op"].get("const") == "add":
                op["properties"].pop("p", None)
    _quote_lengths(schema["$defs"], keys, literals)
    colors = list(literals.colors)
    if colors and route == "scene_edit":
        for variant in schema["$defs"]["SceneEditIntent"]["anyOf"]:
            fields = variant["properties"].get("p", {}).get("properties", {})
            if "color" in fields:
                fields["color"]["enum"] = colors
    pools = literals.pools
    keys.difference_update(("su", "sc", "r"))
    keys.add("by")
    entity = schema["$defs"]["TaskEntityWire"]
    for choice in entity.get("anyOf", (entity,)):
        props = choice["properties"]
        if colors and "cl" in props:
            for entry in props["cl"].get("anyOf", (props["cl"],)):
                if entry.get("type") == "string":
                    entry["enum"] = colors
        all_flag = props.pop("aa").get("const")
        props.pop("qm")
        props.pop("sf")
        required = [k for k in choice["required"] if k not in {"aa", "qm", "sf"}]
        # No branch can express "all" and an exact number at once. A
        # published plural focus is the entire authorised subset.
        all_members = {"type": "string", "const": "all"}
        if all_flag is True:
            props["ct"] = all_members
            if "ct" not in required:
                required.append("ct")
        else:
            number = props["ct"]
            modes = [number]
            if pools:
                sizes = {"pool": {**number, "enum": pools}}
                if scoped_counts:
                    sizes["take"] = {"type":"integer", "enum":sorted({1, *pools})}
                modes.append({"type":"object", "required":list(sizes),
                              "properties":sizes, "additionalProperties":False})
            if all_flag is not False:
                # A colour, region or style describes a candidate set. That
                # description by itself never authorises changing the entire
                # set. Keep reading a set possible for ordinary questions.
                if route == "scene_query" or has_group_reference(instruction) or allow_exclusion:
                    modes.append(all_members)
                if route == "robot_task":
                    modes.append({"type":"string", "const":"auto"})
            props["ct"] = {"anyOf": modes}
        choice["required"] = required
        if route == "robot_task":
            # U-Robot has no knowledge of OLS. Class membership and
            # exact asset aliases are resolved only by the later binder.
            props.pop("co")
            keys.discard("co")
            props["al"] = {"type":"array", "minItems":1, "maxItems":1,
                           "items":{"type":"string", "minLength":1}}
            required.append("al")
            if literals.mentions_holding:
                # A held object can itself be named. A naked held_item
                # would erase the noun before we could verify the hand.
                props["n"] = {"anyOf": [
                    {"type":"object", "additionalProperties":False, "required":["held"],
                     "properties":{"held":{"type":"string","minLength":1}}},
                    props["n"]]}
                keys.add("held")
        if allow_other:
            props["base"] = {"type": "string", "enum": ["except_focus", "scene"]}
            required.append("base")
            keys.update(("base", "except_focus"))
        props["by"] = selection_filters()
        # llama.cpp emits fields in definition order. Let the model
        # choose a role and its filters BEFORE stating its extent.
        props["ct"] = props.pop("ct")
        if "ct" not in required and route in {"scene_edit", "robot_task"}:
            required.append("ct")
        if allow_exclusion:
            from ..contracts.turn import ExcludedColor, ExcludedMember
            label = {"type": "string", "minLength": 1}
            if names:
                label["enum"] = sorted(names)
            member = ExcludedMember.model_json_schema()
            if pools:
                member["properties"]["pool"] = {"type": "integer", "enum": pools}
            else:
                member["properties"].pop("pool")
            choices = [member]
            if literals.allows_color:
                omitted = ExcludedColor.model_json_schema()
                if colors:
                    omitted["properties"]["cl"]["enum"] = colors
                choices.append(omitted)
            if names or route == "robot_task":
                choices.append(label)
            # Choose the polarity BEFORE describing a predicate. Otherwise
            # constrained decoding tends to turn a negated superlative into
            # an ordinary selection, or emit it twice on separate paths.
            positive = props["by"]["items"]
            props["by"]["items"] = {"anyOf": [
                {"type": "object", "required": [key], "additionalProperties": False,
                 "properties": {key: definition}}
                for key, definition in (("om", {"anyOf": choices}), ("keep", positive))
            ]}
            keys.add("om")
    keys.difference_update(("aa", "qm", "sf"))
    if route == "scene_edit":
        from .edit_roles import inline_edit_roles
        inline_edit_roles(schema["$defs"], keys, catalog, context=reference_context)
    if route == "scene_query":
        # Listing members does not imply a spatial relation. An attribute,
        # class or exclusion is a perfectly good filter on its own.
        query = schema["$defs"]["SceneQueryWire"]
        for key in ("SpatialRelation", "RelationScope", "SpatialRelationType"):
            schema["$defs"].pop(key, None)
        for branch in query.get("anyOf", (query,)):
            branch["properties"].pop("r", None)
            types = branch["properties"]["qt"]["enum"]
            if "selection" in types:
                types[types.index("selection")] = "members"
        from .query_roles import inline_query_roles
        inline_query_roles(schema["$defs"], keys, context=reference_context)
    if reference_context is not None and route in {"scene_edit","scene_query"}:
        # A lexicon only covers recognised terms. "A relative to B" can
        # mention an unknown A even if B has an exact match. Leave a
        # non-executable alternative *at the point of choosing the role*.
        unresolved = {"type": "object", "required": ["unlisted"],
                      "properties": {"unlisted": {"type":"string","minLength":1,"maxLength":96}},
                      "additionalProperties":False}
        defs = schema["$defs"]
        for key in ("TaskEntityWire", "ReferenceRole", "NewRole"):
            if key in defs:
                definition = defs[key]
                defs[key] = {"anyOf":[*definition.get("anyOf",[definition]), unresolved]}
        keys.add("unlisted")


class UnlistedNoun(ValueError):
    """Qwen was able to quote a noun but could not assign a catalogue role."""

    def clarification(self, instruction, route):
        from ..response_language import language
        term = self.args[0].strip()
        if not term or term not in instruction:
            raise ValueError("unlisted_noun_not_quoted")
        question = (f'I could not match “{term}”. Which object do you mean?'
                    if language() == "en-US" else f'未能匹配“{term}”。请说明你指的是哪个物体。')
        return {"protocol_version":"task_understanding.v3.1", "turn_kind":route,
                "status":"clarification_required", "clarification_question":question}


def _local_references(entities):
    """A selection anchor is local to this response. Never look at the scene.

    An entity ID always refers to itself. A noun is a valid shorthand only
    when it identifies exactly one declared role. Environment references and
    operation slots retain the usual protocol, including missing-ID errors.
    """
    ids = {e["id"] for e in entities}
    owners = {}
    for role in entities:
        name = role.get("n")
        if name and name not in ids and name != "table":
            owners.setdefault(name, set()).add(role["id"])
    return {name: next(iter(matches)) for name, matches in owners.items() if len(matches) == 1}


def _environment_anchors(body):
    """Intern an unqualified local alias of a registered environment reference.

    An anchor is never a request to create another support. A subject,
    filtered role, explicitly chosen asset or ID collision stays an entity.
    Rewrite only typed edges, never arbitrary strings in user data.
    """
    from ..semantics.scene_references import SceneReferenceCatalog
    catalog = SceneReferenceCatalog()
    roles = body["e"]
    ids = {role["id"] for role in roles}
    if len(ids) != len(roles):  # Let protocol validation report duplicates.
        return
    targets = {op[k] for op in body["o"] for k in ("t", "rp") if k in op}
    edges = [edge for op in body["o"] for edge in (op, op.get("pl")) if edge and edge.get("rf")]
    edges.extend(x.get("keep", x) for item in roles for x in item.get("by", [])
                 if x.get("keep", x).get("rf"))
    anchors = {edge["rf"] for edge in edges} - targets
    resolved = {}
    for role in roles:
        key = role["id"]
        if key not in anchors or role.get("ct", 1) != 1:
            continue
        if role.get("base", "scene") != "scene" or role.get("by"):
            continue
        if role.keys() - {"id", "n", "c", "ct", "by", "base"}:
            continue
        name = catalog.canonical(role.get("n"))
        if name and (name == key or name not in ids):
            resolved[key] = name
    if resolved:
        for edge in edges:
            edge["rf"] = resolved.get(edge["rf"], edge["rf"])
        body["e"] = [e for e in roles if e["id"] not in resolved]


def _read_archived_edit(body, version, table_default):
    """Bring earlier asset declarations to the public form on replay only."""
    if version == "u.roles.v10":
        _environment_anchors(body)
    if version == "u.roles.v4":
        for entity in body["e"]:
            if "ak" in entity:
                body.setdefault("ch", []).append({"id": entity["id"], "ak": entity.pop("ak")})
    for op in body["o"]:
        if (version in _ROLE_OPERATIONS - _INLINE_EDITS and table_default and op["op"] == "add"
                and len(body["o"]) == len(body["e"]) == 1 and not (op.keys() & {"ph", "rg", "pe"})):
            if op.get("pl") == {"rl": "on", "rf": "table"}:
                op["pl"]["re"] = table_default
            elif op.get("rl") == "on" and op.get("rf") == "table" and "pl" not in op:
                op["ph" if table_default == "center" else "rg"] = table_default
        if op["op"] in {"add", "replace"} and "ak" in op:
            owner = op["t"] if op["op"] == "add" else op["rp"]
            choice = {"id": owner, "ak": op.pop("ak")}
            if choice not in body.setdefault("ch", []):
                body["ch"].append(choice)


def expand_roles(raw, exclusions, implicit, complements, *, table_default=None, held_roles=None,
                 preserve_omissions=False, operation_steps=None, selection_pools=None):
    """Map each occurrence to the current Brain contract, never by noun."""
    data = deepcopy(raw)
    if data["s"] != "accepted":
        return data
    domain = data["k"]
    body = data.get({"scene_query": "sq", "scene_edit": "se"}.get(domain), data)
    if domain == "scene_query" and raw["v"] in _INLINE_QUERIES:
        from .query_roles import materialize_query_roles
        materialize_query_roles(body)
    if domain == "scene_edit" and raw["v"] in _INLINE_EDITS:
        from .edit_roles import materialize_edit_roles
        materialize_edit_roles(body)
    if domain == "scene_edit" and raw["v"] != VERSION:
        _read_archived_edit(body, raw["v"], table_default)
    current = raw["v"] in _ROLE_OPERATIONS
    if domain == "robot_task" and held_roles is not None:
        for entity in body["e"]:
            if isinstance(entity.get("n"), dict):
                held_roles.append(entity["id"])
                entity["n"] = entity["n"]["held"]
    references = _local_references(body["e"]) if current else {}
    if current:
        for index, op in enumerate(body.get("o", []), 1):
            if operation_steps is not None and "si" in op:
                operation_steps[f"op-{index}"] = op.pop("si")
            _materialize_lengths(op, index)
            if domain == "robot_task" and op["op"] == "pour_water":
                if isinstance(op.get("sr"), dict):
                    source, receiver = op["sr"], op["ds"]
                    if source["hand"] == receiver["hand"]:
                        raise ValueError("dual_arm_target_conflict")
                    op["sr"], op["ds"], op["ar"] = source["id"], receiver["id"], source["hand"]
    if domain == "robot_task" and raw["v"] != "u.roles.v2":
        for op in body["o"]:
            if op["op"] in {"pick_and_place","put_transmit"} and op.get("pt"):
                op["pt"]["rf"] = op["ds"]
    for entity in body["e"]:
        if entity.pop("base", "scene") == "except_focus":
            complements.append(entity["id"])
        if current or (raw["v"] == "u.roles.v3" and domain in {"robot_task", "scene_query"}):
            for selector in entity.pop("by", []):
                if "om" in selector:
                    exclusions.setdefault(entity["id"], []).append(selector["om"])
                    continue
                selector = selector.get("keep", selector)
                if selector.get("rf") in references:
                    selector["rf"] = references[selector["rf"]]
                body.setdefault("r", []).append(dict(su=entity["id"], sc="selection", **selector))
        if raw["v"] not in _INLINE_QUERIES and raw["v"] != "u.roles.v9" and (omitted := entity.pop("om", None)):
            exclusions[entity["id"]] = omitted
        if preserve_omissions and "ct" not in entity:
            implicit.append(entity["id"])
        count = entity.get("ct", 1)
        if isinstance(count, dict) and "take" in count:
            if selection_pools is None or count["take"] > count["pool"]:
                raise ValueError("context_reference_count_conflict")
            selection_pools[entity["id"]] = count["pool"]
            count = entity["ct"] = count["take"]
        if count == "all":
            entity.update(ct=1, qm="all", aa=True)
        elif count == "auto":
            implicit.append(entity["id"])
            entity.pop("ct")
        elif isinstance(count, dict):
            entity.update(ct=count["pool"], qm="candidate_pool")
        elif count > 1:
            entity["qm"] = "all"
            if domain == "scene_edit":
                entity["sf"] = True
    if domain == "scene_query" and body["qt"] == "members":
        spatial = any(r["su"] == body["t"] for r in body.get("r", ()))
        body["qt"] = "selection" if spatial else "state"
    return data


def parse_turn(value, instruction, *, explicit_roles=False):
    """Preserve role evidence outside the backward-compatible U envelope."""
    from .task_understanding import parse_qwen_turn
    fields = dict(value)
    exclusions = fields.pop("role_exclusions", {})
    implicit = fields.pop("implicit_quantities", [])
    operation_steps = fields.pop("operation_steps", {})
    pools = fields.pop("selection_pools", {})
    complements = fields.pop("focus_complements", [])
    held = fields.pop("held_roles", [])
    turn = parse_qwen_turn(fields, instruction, explicit_roles=explicit_roles)
    if pools:
        if not turn.task_intent or not pools.keys() <= {e.entity_id for e in turn.task_intent.entities}:
            raise ValueError("context_reference_role_missing")
        turn = turn.model_copy(update={"selection_pools":pools})
    if operation_steps:
        if not turn.task_intent or set(operation_steps) != {o.operation_id for o in turn.task_intent.operations}:
            raise ValueError("context_operation_origin_invalid")
        turn = turn.model_copy(update={"operation_steps":operation_steps})
    if not explicit_roles and turn.scene_edit and not any(op.measurement for op in turn.scene_edit.operations):
        from ..semantics.motion_evidence import normalize_scene_motion
        turn = turn.model_copy(update={"scene_edit": normalize_scene_motion(instruction, turn.scene_edit)})
    if exclusions:
        task = turn.scene_query or turn.scene_edit or turn.task_intent
        if task is None or not exclusions.keys() <= {e.entity_id for e in task.entities}:
            raise ValueError("exclusion_target_missing")
        from pydantic import TypeAdapter
        from ..contracts.turn import ExcludedTerm
        terms = TypeAdapter(dict[str, list[ExcludedTerm]]).validate_python(exclusions)
        turn = turn.model_copy(update={"role_exclusions": terms})
    if implicit:
        turn = turn.model_copy(update={"implicit_quantities": implicit})
    if complements:
        turn = turn.model_copy(update={"focus_complements": complements})
    if held:
        turn = turn.model_copy(update={"held_roles": held})
    return turn
