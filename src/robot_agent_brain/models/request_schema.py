"""Request-scoped reference authority for live task-understanding output."""
from copy import deepcopy
from dataclasses import dataclass
import re

_HEX_COLOR = re.compile(r"#[0-9a-f]{6}(?:[0-9a-f]{2})?(?![a-z0-9_])", re.I)
_ID_EXCLUSION = r"排除|除去|不包括|不含|\bexcept\b|\bexcluding\b"
EXCLUSION_CUE = re.compile(
    _ID_EXCLUSION + r"|除了|除外|不要|不算|去掉|不计|(?<![移删])除(?!非)|"
    r"\b(?:besides|other than|without|exclude|but not|apart from)\b", re.I)


def _id_text(instruction):
    """Mask CSS colour literals BEFORE collecting numeric capabilities.

    Redaction never joins a verb to an unrelated number. The prompt, step
    instruction and the renderer still receive the original text.
    """
    return _HEX_COLOR.sub("<color>", instruction)


def explicit_exclusion_ids(instruction):
    ids = set()
    for span in re.finditer(rf'(?:{_ID_EXCLUSION})([^，。；;\n]*)', _id_text(instruction), re.I):
        ids.update(int(value) for value in re.findall(r'(?:#|编号|\bid\s*[:=]?)[ \t]*(\d+)', span[1], re.I))
    return ids


def explicit_scene_ids(instruction):
    instruction = _id_text(instruction)
    ids = {int(value) for value in re.findall(r'(?:#|编号|对象|\b(?:object[_ ]?id|id)\s*[:=]?)[ \t]*(\d+)', instruction, re.I)}
    ids.update(int(value) for value in re.findall(r'(\d+)\s*号', instruction))
    # Bare numeric object references are distinct from counts and distances.
    ids.update(int(value) for value in re.findall(
        r'(?:把|将|删除|移动|抓取|放到|放进|\bmove\b|\bdelete\b|\bto\b)\s*(\d+)(?=\s*(?:$|[，。；,;]|放|移|拿|抓|的|左|右|前|后))', instruction, re.I))
    return ids


def _history_marker(instruction):
    from ..session.dialogue_state import DialogueState
    if re.search(r"刚才|之前|上一次|previous|earlier|last (?:one|object)", instruction, re.I):
        return True
    # Only offer a generic collective a history namespace. The existence
    # of a common noun on its own gives no access to previous subjects.
    if not re.search(r"一起|一同|共同|这批|那批|同一组|\b(?:both|together)\b", instruction, re.I):
        return False
    return any(re.search(rf"\b{n}\b", instruction, re.I) if n.isascii() else n in instruction
               for n in DialogueState.GENERIC_NOUNS)


def constrain_qualitative_scale(schema, instruction):
    """For a single qualitative scale clause, leave the multiplier to SceneScalePolicy."""
    from .understanding_wire import FIELDS
    text = instruction.partition(" [dialogue_")[0].strip()
    if re.search(r"[,，;；%％倍成轴]|\d+(?:[.,]\d+)|百分之|缩小到|放大到|一点到|一点至|\b(?:percent|times|axis|then|and|to)\b|然后|接着|并且", text, re.I):
        return
    verbs = re.findall(r"缩小|放大|\b(?:shrink|enlarge)\b", text, re.I)
    if len(verbs) != 1 or not re.search(
            r"(?:缩小|放大)(?:一点(?:儿)?|一些|很多)|\b(?:a little|a bit|slightly|moderately|a lot)\b", text, re.I):
        return
    branches = schema["$defs"]["SceneEditIntent"]["anyOf"]
    branches[:] = [b for b in branches if b["properties"][FIELDS["operation"]].get("const") != "scale"
                   or FIELDS["scale_amount"] in b["properties"]]


def constrain_landing_basis(schema, instruction, *, compact):
    """Require the declared basis when a single measured endpoint names it."""
    from ..contracts.measured_length import ALIASES, LENGTH, number
    from ..semantics.motion_evidence import explicit_distance_basis, landing_quantities
    if len(list(LENGTH.finditer(instruction))) != 1:
        return
    for q in landing_quantities(instruction):
        # Restrict only a basis associated with this measurement clause.
        clause = re.split(r"[,，。;；]", instruction[:q.start()])[-1] + q[0]
        basis = explicit_distance_basis(clause)
        if basis is None:
            return
        key = "bs" if compact else "basis"
        definition = schema["$defs"]["PlacementOffset"]
        measure = deepcopy(schema["$defs"]["MeasuredLength"])
        measure["properties"]["fd" if compact else "field"] = {"type": "string", "const": "placement_offset"}
        # A quantity quote is just the number and unit. Its surrounding
        # placement semantics remain available in the separate clause field.
        measure["properties"]["qp" if compact else "phrase"] = {"type": "string", "const": q[0]}
        measure["properties"]["vl" if compact else "value"] = {"type": "number", "const": number(q["number"].lower())}
        measure["properties"]["un" if compact else "unit"] = {"type": "string", "const": ALIASES[q["unit"].lower()]}
        definition["properties"]["me" if compact else "measurement"] = measure
        definition["properties"][key] = {"type": "string", "const": basis}
        definition["required"] = list(dict.fromkeys([*definition.get("required", []), key]))
        # An endpoint followed by a distance-only qualifier is one placement.
        # Restrict just its relative add/move grammar; multi-action requests
        # can still attach separate evidence to the relevant operation.
        parts = [part.strip() for part in re.split(r"[,，;；。]|然后|接着|\bthen\b", instruction, flags=re.I)
                 if part.strip()]
        distance_qualifier = (len(parts) == 2 and q[0] in parts[1] and explicit_distance_basis(parts[1])
                              and re.search(r"左|右|前面|前方|后面|后方|\b(?:left|right|behind|front)\b",
                                            parts[0], re.I))
        if compact and distance_qualifier and not re.search(
                r"加|删|移|放|旋转|改|染|缩放|抓|\b(?:add|delete|move|put|turn|rotate|paint|place)\b", parts[1], re.I):
            branches = schema["$defs"]["SceneEditIntent"]["anyOf"]
            kept = []
            for branch in branches:
                props = branch["properties"]
                if props["op"].get("const") in {"add", "move_relative"}:
                    # Use the flat, paired representation here. Keeping an
                    # unqualified add branch would let the grammar omit the
                    # landing and place its relation on selection by mistake.
                    if "rl" not in props or props["rl"].get("const") == "on":
                        continue
                    props["rl"] = {"type":"string", "enum":["left_of", "right_of", "front_of", "behind"]}
                    branch["required"] = list(dict.fromkeys([*branch["required"], "pe"]))
                    props.pop("pl", None)
                kept.append(branch)
            branches[:] = kept


@dataclass(frozen=True)
class ReferenceGrant:
    """A clause authorizes handles and literal numbers, never a choice of instance.

    Short wire handles differ from the persistent ones. Both projections
    obey the same grant. No scene data or handles are stored here.
    """
    ids: frozenset[int]
    excluded: frozenset[int]
    history: bool
    allow_ellipsis: bool
    singular_only: bool

    @classmethod
    def from_text(cls, text, *, use_relative=False, complement=False):
        from ..session.dialogue_state import DialogueState
        single = bool(DialogueState.PRONOUN_SINGULAR.search(text))
        plural = bool(DialogueState.PRONOUN_PLURAL.search(text))
        # A temporal marker grants a view of earlier results. It says
        # nothing about which activity, role or instance the user meant.
        relative = use_relative and bool(re.search(
            r"刚[^。！？、，,；;]{1,18}的(?:这|那|$)|上(?:轮|回)|"
            r"\b(?:one|object|thing|item)s?\s+(?:(?:you|we|I)\s+)?(?:just|recently|previously)\b", text, re.I))
        return cls(frozenset(explicit_scene_ids(text)), frozenset(explicit_exclusion_ids(text)),
                   single or plural or _history_marker(text) or relative,
                   not complement, single and not plural)

    def available(self, focus):
        if not focus or self.history:
            return focus or {}
        # A complement already has a pool to subtract from. It is not an
        # elided subject, so it grants no implicit use of the last result.
        if not self.allow_ellipsis:
            return {}
        return {key: row for key, row in focus.items() if row.get("step_result") and row.get("current")}


def has_focus_language(instruction):
    return ReferenceGrant.from_text(instruction).history


def reference_schema(schema, instruction, *, compact, focus=None, markers=None, grant=None):
    """The model may describe candidates; Python owns context exclusion IDs.

    A dialogue flag is admitted only for names actually supplied by the
    trusted dialogue marker, never for an unrelated destination/reference.
    """
    schema = deepcopy(schema)
    grant = grant or ReferenceGrant.from_text(instruction)
    singular, plural = (markers or {}).get("dialogue_ref", []), (markers or {}).get("dialogue_ref_set", [])
    keys = {'name': 'n', 'singular': 'dr', 'plural': 'dz', 'exclude': 'ex', 'quantity': 'qm', 'all': 'aa', 'ids': 'si'} if compact else {
        'name': 'semantic_name', 'singular': 'dialogue_ref', 'plural': 'dialogue_ref_set',
        'exclude': 'exclude_scene_object_ids', 'quantity': 'quantity_mode', 'all': 'all_available', 'ids': 'scene_object_ids'}
    for name in ('TaskEntityWire', 'TaskEntity'):
        definition = schema.get('$defs', {}).get(name)
        if not definition or 'properties' not in definition:
            continue
        props = definition['properties']
        definition['required'] = list(dict.fromkeys([*definition.get('required', []), keys['name']]))
        props[keys['name']]['minLength'] = 1
        allowed_exclusions = grant.excluded
        props[keys['exclude']]['maxItems'] = len(allowed_exclusions)
        if allowed_exclusions:
            props[keys['exclude']]['items'] = {'type': 'integer', 'enum': sorted(allowed_exclusions)}
        handle_key = "fh" if compact else "focus_handle"
        if handle_key in props:
            allowed_focus = grant.available(focus)
            props[handle_key] = {"enum": [None, *allowed_focus]} if allowed_focus else {"type":"null"}
        allowed_ids = grant.ids
        props[keys['ids']]['maxItems'] = len(allowed_ids)
        if allowed_ids:
            props[keys['ids']]['items'] = {'type': 'integer', 'enum': sorted(allowed_ids)}
        branches = []
        for kind, allowed in [('plain', None), ('singular', singular), ('plural', plural)]:
            if kind != 'plain' and not allowed:
                continue
            branch = deepcopy(definition)
            properties = branch['properties']
            properties[keys['singular']] = {'type': 'boolean', 'const': kind == 'singular'}
            properties[keys['plural']] = {'type': 'boolean', 'const': kind == 'plural'}
            if allowed:
                properties[keys['name']] = {'type': 'string', 'enum': allowed}
                required = [*branch.get('required', []), keys[kind], keys['name']]
                if kind == 'plural':
                    properties[keys['quantity']] = {'type': 'string', 'const': 'all'}
                    properties[keys['all']] = {'type': 'boolean', 'const': True}
                    required.extend([keys['quantity'], keys['all']])
                branch['required'] = list(dict.fromkeys(required))
            branches.append(branch)
        schema['$defs'][name] = branches[0] if len(branches) == 1 else {'anyOf': branches}
    return schema


def validate_reference_authority(value, instruction, *, markers=None, focus=None, whole_edits=False, grant=None):
    """Validate full mode too, without tightening its historic null defaults."""
    from .qwen_http import QwenProviderError
    singular, plural = (markers or {}).get("dialogue_ref", []), (markers or {}).get("dialogue_ref_set", [])
    value = deepcopy(value)
    entities = [*(value.get("entities") or []), *((value.get("scene_edit") or {}).get("entities") or []),
                *((value.get("scene_query") or {}).get("entities") or []),
                *((value.get("arrangement_spec") or {}).get("members") or [])]
    edit_ops = (value.get("scene_edit") or {}).get("operations") or []
    created = {op["target"] for op in edit_ops if op.get("operation") == "add"} | {
        op.get("replacement_entity") for op in edit_ops if op.get("operation") == "replace"}
    grant = grant or ReferenceGrant.from_text(instruction)
    allowed_focus = grant.available(focus)
    for entity in entities:
        handle = entity.pop("focus_handle", None)
        if handle is not None:
            entry = allowed_focus.get(handle)
            if not entry or entity.get("entity_id") in created:
                raise QwenProviderError("model_context_reference_unauthorized", code="provider_output_schema_invalid")
            if whole_edits and edit_ops and set(entity) == {"entity_id"}:
                ids = entry["ids"]
                names = entry["names"]
                if (not ids or len(ids) != len(set(ids)) or len(ids) != len(names) or not all(names)
                        or len(ids) > 1 and grant.singular_only):
                    raise QwenProviderError("dialogue_reference_count_mismatch", code="provider_output_schema_invalid")
                entity.update(scene_object_ids=list(ids), count=len(ids), category="object",
                              semantic_name=names[0] if len(set(names)) == 1 else "")
                if len(ids) > 1:
                    entity["quantity_mode"] = "all"
                continue
            if (entity.get("scene_object_ids")
                    or entity.get("exclude_scene_object_ids") or entity.get("dialogue_ref")
                    or entity.get("dialogue_ref_set") or entity.get("semantic_name") not in entry["names"]):
                raise QwenProviderError("model_context_reference_unauthorized", code="provider_output_schema_invalid")
        if (not set(entity.get('exclude_scene_object_ids') or []) <= grant.excluded
                or not set(entity.get('scene_object_ids') or []) <= grant.ids
                or entity.get('dialogue_ref') and entity.get('semantic_name') not in singular
                or entity.get('dialogue_ref_set') and entity.get('semantic_name') not in plural):
            raise QwenProviderError('model_context_reference_unauthorized: ' + str(entity.get('entity_id')),
                                    code='provider_output_schema_invalid')
        if handle is not None:
            ids = [i for i, n in zip(entry["ids"], entry["names"], strict=True) if n == entity["semantic_name"]]
            if (not ids or len(ids) != entity.get("count", 1) and not entity.get("all_available")
                    or len(ids) > 1 and grant.singular_only):
                raise QwenProviderError("dialogue_reference_count_mismatch", code="provider_output_schema_invalid")
            entity["scene_object_ids"] = ids
    return value


def constrain_layout_count_bounds(schema, *, compact, layout_evidence=None):
    """Expose numeric bounds only as an authorized pair on automatic counts."""
    if layout_evidence:
        from ..semantics.layout_selection import specialize_items
        specialize_items(schema, layout_evidence, compact)
    low, high, mode, auto = (("ql", "qu", "cm", "af") if compact else
                             ("min_count", "max_count", "count_mode", "auto_count"))
    definition = schema["$defs"]["ArrangementItems"]
    choices = []
    for original in definition.get("anyOf", [definition]):
        props = original["properties"]
        # Keep stronger request-specific constraints such as an explicit range.
        if not any(props[k].get("type") == "integer" for k in (low, high)):
            unbounded = deepcopy(original)
            for key in (low, high):
                unbounded["properties"][key] = {"type": "null"}
            choices.append(unbounded)
        if (props[mode].get("const", "auto") != "auto" or props[auto].get("const") is False
                or any(props[k].get("type") == "null" for k in (low, high))):
            continue
        bounded = deepcopy(original)
        fields = bounded["properties"]
        for key in (low, high):
            field = fields[key]
            fields[key] = next((v for v in field.get("anyOf", []) if v.get("type") == "integer"), field)
        fields[mode] = {"type": "string", "const": "auto"}
        fields[auto] = {"type": "boolean", "const": True}
        bounded["required"] = list(dict.fromkeys([*bounded.get("required", []), mode, auto, low, high]))
        choices.append(bounded)
    schema["$defs"]["ArrangementItems"] = {"anyOf": choices}


def cooperative_operation_schema(schema, *, compact):
    """Encode required object roles in the grammar before asking Qwen for U."""
    from ..contracts.task_intent import TaskType
    from .understanding_wire import FIELDS
    schema = deepcopy(schema)
    definition = schema["$defs"]["RobotOperationWire"]
    key = (lambda field: FIELDS[field]) if compact else (lambda field: field)
    kind = key("operation")
    ordinary = deepcopy(definition)
    ordinary["properties"][kind] = {"enum": [item.value for item in TaskType if not item.dual_recipe]}
    branches = [ordinary]
    for task in (item for item in TaskType if item.dual_recipe):
        required = ["source"]
        optional = ["reference", "arm", "assignment_mode"]
        if task in {TaskType.PUT_TRANSMIT, TaskType.POUR_WATER}:
            required.append("destination")
        if task == TaskType.POUR_WATER:
            optional.insert(0, "target")
        elif task == TaskType.PUT_TRANSMIT:
            optional.append("placement_target")
        props = {kind: {"const": task.value}, key("depends_on"): definition["properties"][key("depends_on")]}
        props.update({key(role): {"type": "string", "minLength": 1} for role in required})
        props.update({key(role): definition["properties"][key(role)] for role in optional})
        props[key("arm")] = {"enum": ["left", "right"]}
        branches.append({"type": "object", "additionalProperties": False, "properties": props,
                         "required": [kind, key("depends_on"), *(key(role) for role in required)]})
    schema["$defs"]["RobotOperationWire"] = {"anyOf": branches}
    return schema


def layout_landmarks(snapshot, instruction, *, typed=False, grant=None):
    """Project the request snapshot into the vocabulary of SceneReferenceResolver.

    A metadata path identifies an asset, not a reference to an instance.
    Choosing a name grants no authority to pick one of several matches.
    """
    from ..semantics.spatial_phrases import TABLE_REFERENCE_TOKENS
    table_id = snapshot.get("primary_table_object_id")
    allowed_ids = grant.ids if grant else explicit_scene_ids(instruction)
    names = set()
    reserved = set(TABLE_REFERENCE_TOKENS)
    for obj in snapshot.get("objects", ()):
        labels = {obj.get("semantic_name"), obj.get("object_name")}
        if table_id is not None and obj.get("object_id") == table_id:
            reserved.update(s.strip().casefold() for s in labels if s)
        else:
            if typed:
                if not obj.get("semantic_name") or obj.get("category") in {"robot", "sensor", "end_effector"}:
                    continue
                labels = {s for s in labels if s and not s.strip().isdigit()
                          and "/" not in s and "\\" not in s}
            names.update(s for s in labels if s)
            if obj.get("object_id") in allowed_ids:
                names.add(str(obj["object_id"]))
    return sorted(s for s in names if s.strip().casefold() not in reserved)


def constrain_tabletop_anchors(schema, scene_context, instruction, *, compact):
    """Constrain anchors on the historical wire, retaining its original snapshot rules."""
    from .understanding_wire import FIELDS
    from ..semantics.spatial_phrases import requests_original_scene

    snapshot = scene_context
    if requests_original_scene(instruction):
        snapshot = scene_context.get("original_snapshot") or scene_context
    if snapshot.get("primary_table_object_id") is None or not snapshot.get("objects"):
        return
    names = layout_landmarks(snapshot, instruction)
    key = FIELDS["anchor_ref"] if compact else "anchor_ref"
    region = schema["$defs"]["ArrangementRegion"]
    for branch in region.get("anyOf", [region]):
        props = branch["properties"]
        if key not in props:
            continue
        choices = names if key in branch.get("required", []) and compact else [None, *names]
        props[key] = {"enum": choices} if choices else {"type": "null"}


def require_robot_targets(schema, *, compact, instruction="", actors=None):
    """Use the operation's declared target roles in both live wire dialects."""
    from .understanding_wire import FIELDS
    from ..contracts.task_intent import TaskType
    key = (lambda s: FIELDS[s]) if compact else (lambda s: s)
    from ..contracts.measured_length import LENGTH
    quantities = list(dict.fromkeys(m.group(0) for m in LENGTH.finditer(instruction)))
    if quantities:
        schema["$defs"]["MeasuredLength"]["properties"][key("phrase")] = {"type":"string","enum":quantities}
    root = schema["$defs"]["RobotOperationWire"]
    branches = []
    explicit_arms = set(actors or ())
    if actors is None and not re.search(r"[,，;；]|然后|接着|随后|\b(?:then|and then)\b", instruction, re.I):
        for side, expression in (("left", r"用左臂|让左臂|^左臂|\b(?:use|using|with) (?:the )?left arm\b"),
                                 ("right", r"用右臂|让右臂|^右臂|\b(?:use|using|with) (?:the )?right arm\b")):
            if re.search(expression, instruction, re.I):
                explicit_arms.add(side)
    unary = {"grasp", "release", "press", "locate", "search", "open", "close"}
    for original in root.get("anyOf", [root]):
        props = original["properties"]
        allowed = props[key("operation")]
        if "const" in allowed:
            branches.append(original)
            continue
        kinds = set(allowed.get("enum", [t.value for t in TaskType]))
        for subset, roles in ((kinds & unary, ["target"]), (kinds & {"pick_and_place"}, ["source","destination","placement_target"]),
                              (kinds & {"move"}, ["target", "motion_direction"]),
                              (kinds-unary-{"pick_and_place", "move"}, [])):
            if not subset:
                continue
            node = deepcopy(original)
            node["properties"][key("operation")] = {"enum": sorted(subset)}
            for role in roles:
                field = key(role)
                value = node["properties"][field]
                node["properties"][field] = next((s for s in value.get("anyOf", []) if s.get("type") != "null"), value)
                if field not in node.setdefault("required", []):
                    node["required"].append(field)
            if len(explicit_arms) == 1 or (actors and explicit_arms):
                arm_key = key("arm")
                node["properties"][arm_key] = ({"type":"string", "const":next(iter(explicit_arms))}
                                               if len(explicit_arms) == 1 else
                                               {"type":"string", "enum":sorted(explicit_arms)})
                node["required"] = list(dict.fromkeys([*node["required"], arm_key]))
            if subset == {"move"}:
                from ..semantics.motion_evidence import single_landing
                if single_landing(instruction):
                    name = key("measurement")
                    field = node["properties"][name]
                    node["properties"][name] = next((v for v in field.get("anyOf", [])
                                                     if v.get("type") != "null"), field)
                    node["required"] = list(dict.fromkeys([*node["required"], name]))
            if subset == {"pick_and_place"}:
                # The move measurement belongs only to MOVE. A placement has its
                # own endpoint, so never let a number migrate to the wrong slot.
                for field in ("measurement", "distance_m", "motion_scale", "motion_direction"):
                    name = key(field)
                    if name in node["properties"]:
                        if compact:
                            node["properties"].pop(name)
                            if name in node["required"]:
                                node["required"].remove(name)
                        else:
                            node["properties"][name] = {"type": "null"}
                from ..semantics.motion_evidence import single_landing
                if single_landing(instruction):
                    placement = deepcopy(schema["$defs"]["PlacementTarget"])
                    offset = key("offset")
                    field = placement["properties"][offset]
                    placement["properties"][offset] = next(
                        (v for v in field.get("anyOf", []) if v.get("type") != "null"), field)
                    placement["required"] = list(dict.fromkeys([*placement.get("required", []), offset]))
                    node["properties"][key("placement_target")] = placement
            branches.append(node)
    schema["$defs"]["RobotOperationWire"] = {"anyOf":branches}


def legacy_layout_schema(schema, request, payload, evidence, *, compact):
    """Historic full and non-router requests retain their original layout hints."""
    if evidence:
        payload["layout_member_evidence"] = evidence
    if request.layout_operation_hint == "rearrange":
        constrain_tabletop_anchors(schema, request.scene_context, request.instruction, compact=compact)
    if request.layout_operation_hint:
        definition = schema["$defs"]["ArrangementSpec"]
        op_key, member_key = ("op", "mb") if compact else ("operation", "members")
        definition["properties"][op_key] = {"type": "string", "const": request.layout_operation_hint}
        if request.layout_operation_hint == "rearrange" and (not request.scene_context.get("arrangements")
                or "[dialogue_" in request.instruction):
            definition["properties"][member_key]["minItems"] = 1
            definition["required"] = list(dict.fromkeys([*definition.get("required", []), member_key]))
    # A bare plural focus binds the whole previously selected set.
    # Explicit spatial qualifiers still belong to the current clause.
    from ..semantics.layout_membership import whole_focus_layout
    whole_group = whole_focus_layout(request)
    if request.layout_order_only or whole_group:
        relation_key = "ls" if compact else "selection_relations"
        schema["$defs"]["ArrangementSpec"]["properties"][relation_key] = {"type": "array", "const": [], "maxItems": 0}
    counts = request.scene_context.get("focused_member_counts") or {}
    if whole_group and counts:
        # Use the actual selected instances, including mixed asset types.
        items = {"mode": "counts", "assets": [{"alias": name, "count": count} for name,count in counts.items()],
                 "requested_count": sum(counts.values()), "count_mode": "exact"}
        if compact:
            from .understanding_wire import FIELDS
            items = {FIELDS[k]: ([{FIELDS[a]: b for a,b in member.items()} for member in val]
                                  if k == "assets" else val) for k,val in items.items()}
        schema["$defs"]["ArrangementSpec"]["properties"]["it" if compact else "items"] = {"const": items}
    if request.layout_order_hint and compact:
        for branch in schema["$defs"]["ArrangementPattern"].get("anyOf", []):
            if branch.get("properties", {}).get("ki", {}).get("const") in {"line", "alternating"}:
                branch["properties"]["ax"] = {"type": "string", "const": request.layout_order_hint}
                branch["required"] = list(dict.fromkeys([*branch.get("required", []), "ax"]))
