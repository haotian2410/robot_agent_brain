"""Request-scoped reference authority for live task-understanding output."""
from copy import deepcopy
import re


def explicit_exclusion_ids(instruction):
    ids = set()
    for span in re.finditer(r'(?:排除|除去|不包括|不含|\bexcept\b|\bexcluding\b)([^，。；;\n]*)', instruction, re.I):
        ids.update(int(value) for value in re.findall(r'(?:#|编号|\bid\s*[:=]?)[ \t]*(\d+)', span[1], re.I))
    return ids


def explicit_scene_ids(instruction):
    ids = {int(value) for value in re.findall(r'(?:#|编号|对象|\b(?:object[_ ]?id|id)\s*[:=]?)[ \t]*(\d+)', instruction, re.I)}
    ids.update(int(value) for value in re.findall(r'(\d+)\s*号', instruction))
    # Bare numeric object references are distinct from counts and distances.
    ids.update(int(value) for value in re.findall(
        r'(?:把|将|删除|移动|抓取|放到|放进|\bmove\b|\bdelete\b|\bto\b)\s*(\d+)(?!\d|\s*(?:个|只|件|厘米|毫米|cm|mm|度))', instruction, re.I))
    return ids


def reference_schema(schema, instruction, *, compact):
    """The model may describe candidates; Python owns context exclusion IDs.

    A dialogue flag is admitted only for names actually supplied by the
    trusted dialogue marker, never for an unrelated destination/reference.
    """
    schema = deepcopy(schema)
    def marker(kind):
        return sorted({name.strip() for match in re.finditer(r'\[' + kind + r'=([^\]]+)\]', instruction)
                       for name in match[1].split(',') if name.strip()})
    singular, plural = marker('dialogue_ref'), marker('dialogue_ref_set')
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
        allowed_exclusions = explicit_exclusion_ids(instruction)
        props[keys['exclude']]['maxItems'] = len(allowed_exclusions)
        if allowed_exclusions:
            props[keys['exclude']]['items'] = {'type': 'integer', 'enum': sorted(allowed_exclusions)}
        allowed_ids = explicit_scene_ids(instruction)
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


def validate_reference_authority(value, instruction):
    """Validate full mode too, without tightening its historic null defaults."""
    from .qwen_http import QwenProviderError
    def names(kind):
        return {name.strip() for m in re.finditer(r'\[' + kind + r'=([^\]]+)\]', instruction)
                for name in m[1].split(',')}
    singular, plural = names('dialogue_ref'), names('dialogue_ref_set')
    entities = list(value.get('entities') or [])
    for key in ('scene_edit', 'scene_query'):
        entities.extend((value.get(key) or {}).get('entities') or [])
    entities.extend((value.get('arrangement_spec') or {}).get('members') or [])
    for entity in entities:
        if (not set(entity.get('exclude_scene_object_ids') or []) <= explicit_exclusion_ids(instruction)
                or not set(entity.get('scene_object_ids') or []) <= explicit_scene_ids(instruction)
                or entity.get('dialogue_ref') and entity.get('semantic_name') not in singular
                or entity.get('dialogue_ref_set') and entity.get('semantic_name') not in plural):
            raise QwenProviderError('model_context_reference_unauthorized: ' + str(entity.get('entity_id')),
                                    code='provider_output_schema_invalid')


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
