"""Explicit material and quantity evidence for a layout's member phrase."""

import re

from ..planning.layout_constraints import _number
from .category_aliases import default_category_aliases

_LAYOUT = re.compile(
    r"摆|排成|排列|拼出|拼成|围成|布置|\b(?:arrange|spell|form|pattern)\b",
    re.IGNORECASE,
)
_AMOUNT = r"[0-9一二两三四五六七八九十]+"
_PLURAL = re.compile(
    r"(?:^|用|增加|生成|添加|摆放|摆|放置|拿)(?:一些|若干)(?=[\u3400-\u9fffA-Za-z])"
    r"|数量(?:由)?你(?:来)?定|\b(?:using|with|arrange|use|place|add) (?:some|several)\b",
    re.IGNORECASE,
)
_COUNT_RANGE = re.compile(
    r"(" + _AMOUNT + r")\s*(?:到|至|[-～~])\s*(" + _AMOUNT + r")\s*个"
)


def selection_evidence(instruction, catalog):
    if not catalog or not _LAYOUT.search(instruction):
        return {}
    categories = {asset.category for asset in catalog.models if asset.category} | set(
        default_category_aliases().values()
    )
    aliases = {**{name: name for name in categories}, **default_category_aliases()}
    # Match a material noun, not a support ("在桌面上") or part of another noun.
    evidence = {}
    for name, category in aliases.items():
        if category not in categories:
            continue
        term = re.escape(name)
        if name.isascii():
            matched = re.search(
                r"\b(?:some|several|existing|all|the|with|using|\d+)\s+"
                + term
                + r"s?\b",
                instruction,
                re.IGNORECASE,
            )
        else:
            matched = re.search(
                r"(?:用|把|将|个|些|若干|现有的|已有的|所有的?)\s*"
                + term
                + r"(?=\s|排|拼|摆|围|组|布|[，,。]|$)",
                instruction,
            )
        if matched:
            scope = (
                r"^(?:请|然后|再|先|\s)*(?:把|将)?(?:桌上|桌面上|桌面|桌子上|场景中|场景里)?"
                r"(?:现有的?|已有的?|所有的?|全部的?|的)?"
                + term
                + r"\s*(?:都|全部)?(?:排|摆|拼|围)"
            )
            if re.search(scope, instruction.strip()) or re.search(
                r"\b(?:arrange|rearrange) (?:all (?:the )?|the existing )"
                + term
                + r"s? (?:into|to form|in)\b",
                instruction,
                re.IGNORECASE,
            ):
                evidence["existing_category_members"] = True
            evidence["category"] = category
            break
    if re.search(
        r"只用|只选|除了|排除|不要|\b(?:except|excluding|only)\b",
        instruction,
        re.IGNORECASE,
    ):
        evidence.pop("existing_category_members", None)
    # Only a single explicitly named material immediately followed by the
    # layout verb establishes exclusivity. A mixture or a modifier stays in U.
    named = {}
    for asset in catalog.models:
        for label in (
            asset.name,
            asset.display_name_chinese,
            asset.display_name,
            *asset.aliases,
        ):
            if label:
                named.setdefault(label.casefold(), set()).add(asset.name)
    for label in sorted(named.keys() | aliases.keys(), key=len, reverse=True):
        match = re.search(
            r"(?:^|用|增加|生成|将|把)\s*(一些|若干|"
            + _AMOUNT
            + r")\s*个?\s*"
            + re.escape(label)
            + r"\s*(?:摆|排|拼|围)",
            instruction,
            re.IGNORECASE,
        )
        if match:
            if label in named and len(named[label]) == 1:
                evidence["single_asset"] = next(iter(named[label]))
            if match[1] not in {"一些", "若干"}:
                evidence["exact_count"] = int(_number(match[1]))
            break
    if _PLURAL.search(instruction):
        evidence["automatic_quantity"] = True
    bounds = _COUNT_RANGE.search(instruction)
    if bounds and "exact_count" not in evidence:
        evidence["count_range"] = [int(_number(value)) for value in bounds.groups()]
    match = re.search(r"至少\s*(" + _AMOUNT + r")\s*种", instruction)
    if match:
        evidence["min_distinct"] = int(_number(match[1]))
    return evidence


def specialize_items(schema, evidence, compact):
    if not evidence:
        return
    if evidence.get("existing_category_members"):
        # The user selected the whole class. Instance IDs are resolved from
        # the requested scene basis, never enumerated by the model.
        from ..models.understanding_wire import FIELDS

        arrangement = schema["$defs"]["ArrangementSpec"]
        member_key = FIELDS["members"] if compact else "members"
        fields = {
            key: {"type": kind, "const": value}
            for key, kind, value in (
                ("entity_id", "string", "layout_members"),
                ("category", "string", evidence["category"]),
                ("category_only", "boolean", True),
                ("quantity_mode", "string", "all"),
                ("all_available", "boolean", True),
            )
        }
        if compact:
            fields = {FIELDS[key]: field for key, field in fields.items()}
        arrangement["properties"][member_key] = {
            "type": "array",
            "minItems": 1,
            "maxItems": 1,
            "items": {
                "type": "object",
                "properties": fields,
                "required": list(fields),
                "additionalProperties": False,
            },
        }
        arrangement["required"] = list(
            dict.fromkeys([*arrangement.get("required", []), member_key])
        )
    defs = schema["$defs"]["ArrangementItems"]
    for branch in defs.get("anyOf", [defs]):
        props = branch["properties"]
        required = list(branch.get("required", []))
        for field, key, kind in (
            ("category", "c", "string"),
            ("min_distinct", "nd", "integer"),
        ):
            if field in evidence:
                key = key if compact else field
                props[key] = {"type": kind, "const": evidence[field]}
                required.append(key)
        if "count_range" not in evidence and (
            evidence.get("existing_category_members")
            or "exact_count" in evidence
            or evidence.get("automatic_quantity")
        ):
            for key in ("ql", "qu") if compact else ("min_count", "max_count"):
                props[key] = {"type": "null"}
        if evidence.get("existing_category_members"):
            for key, kind, value in (
                ("cm" if compact else "count_mode", "string", "exact"),
                ("af" if compact else "auto_count", "boolean", False),
            ):
                props[key] = {"type": kind, "const": value}
        if "exact_count" in evidence:
            for key, kind, value in (
                (
                    "rc" if compact else "requested_count",
                    "integer",
                    evidence["exact_count"],
                ),
                ("cm" if compact else "count_mode", "string", "exact"),
            ):
                props[key] = {"type": kind, "const": value}
                required.append(key)
        elif evidence.get("automatic_quantity") or "count_range" in evidence:
            for key, kind, value in (
                ("cm" if compact else "count_mode", "string", "auto"),
                ("af" if compact else "auto_count", "boolean", True),
            ):
                props[key] = {"type": kind, "const": value}
                required.append(key)
            count = props["rc" if compact else "requested_count"]
            if bounds := evidence.get("count_range"):
                count.update(minimum=bounds[0], maximum=bounds[1])
                for key, value in zip(
                    ("ql", "qu") if compact else ("min_count", "max_count"), bounds
                ):
                    props[key] = {"type": "integer", "const": value}
                    required.append(key)
            else:
                count["minimum"] = 2
        branch["required"] = list(dict.fromkeys(required))


def bind_existing_category(turn, scene, pipeline):
    """Expand an explicitly unrestricted category on the actual scene branch."""
    from ..models.layout_roles import typed_layout
    if typed_layout(pipeline):
        # Snapshot references were expanded by the sealed layout decoder.
        # ArrangementIndex still checks the actual scene and slot membership.
        return turn
    from ..contracts.arrangement import ArrangementItem
    from ..contracts.task_intent import TaskEntity
    from ..scene.component_access import SceneIndex

    spec = turn.arrangement_spec
    evidence = selection_evidence(turn.instruction, pipeline.asset_catalog)
    category = (
        evidence.get("category") if evidence.get("existing_category_members") else None
    )
    if not category:
        if spec.operation != "rearrange" or len(spec.members) != 1:
            return turn
        member = spec.members[0]
        if not (
            member.category_only
            and member.all_available
            and not member.scene_object_ids
        ):
            return turn
        category = member.category

    if spec.selection_relations or any(
        m.color
        or m.tags
        or m.exclude_scene_object_ids
        or m.dialogue_ref
        or m.dialogue_ref_set
        for m in spec.members
    ):
        return turn
    if spec.operation != "rearrange":
        raise ValueError("scene_layout_member_scope_conflict")
    editor = pipeline.scene_editor
    index = SceneIndex(scene)
    facts = editor._facts()
    table = None
    if re.search(
        r"桌上|桌面|桌子上|on (?:the )?(?:table|tabletop)\b",
        turn.instruction,
        re.IGNORECASE,
    ):
        table = editor.selector.reference_resolver.resolve(
            "table", scene=scene
        ).object_id
    ids = []
    names = []
    for obj in index.semantic_objects():
        try:
            model = facts.asset(obj, scene)
        except (ValueError, LookupError):
            continue
        if model.asset_type != "model" or model.category != category:
            continue
        if table is not None and facts.infer_support(obj, scene) != table:
            continue
        ids.append(obj.object_id_in_scene)
        names.append(model.semantic_name)
    if not ids:
        raise ValueError("grounding_missing: " + category)
    member = TaskEntity(
        entity_id="layout_members",
        category=category,
        category_only=True,
        quantity_mode="all",
        all_available=True,
        scene_object_ids=ids,
    )
    items = spec.items.model_copy(
        update={
            "mode": "sequence",
            "sequence": names,
            "assets": [
                ArrangementItem(alias=name, count=names.count(name))
                for name in dict.fromkeys(names)
            ],
            "category": category,
            "requested_count": len(ids),
            "count_mode": "exact",
            "auto_count": False,
            "min_count": None,
            "max_count": None,
        }
    )
    return turn.model_copy(
        update={
            "arrangement_spec": spec.model_copy(
                update={"items": items, "members": [member], "selection_relations": []}
            )
        }
    )
