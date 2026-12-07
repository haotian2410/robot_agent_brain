"""Preserve explicit instance attributes without choosing assets or objects.

Only an unambiguous colour immediately modifying a known catalog noun is
normalised. No default colour, vision inference, or asset substitution occurs.
"""
from __future__ import annotations
import re
from ..errors import BrainError
from ..scene.colors import ALIASES, PALETTE, ColorResolver


def noun_colors(instruction, catalog):
    if catalog is None:
        return {}
    labels = {}
    for asset in catalog.models:
        for label in (asset.name, *asset.aliases):
            if label:
                labels.setdefault(label.casefold(), set()).add(asset.name.casefold())
    if not labels:
        return {}
    colors = r"#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?|" + "|".join(
        re.escape(label) for label in sorted({*ALIASES, *PALETTE}, key=len, reverse=True))
    nouns = "|".join(re.escape(label) for label in sorted(labels, key=len, reverse=True))
    # English word boundaries prevent e.g. 'red' from matching 'hundred'.
    pattern = re.compile(r"(?<![a-zA-Z])(?P<color>" + colors + r")(?:\s|的)*(?P<noun>" + nouns + r")(?:s)?(?![a-zA-Z])", re.I)
    result = {}
    for match in pattern.finditer(instruction):
        names = labels[match['noun'].casefold()]
        if len(names) != 1:
            continue
        name = next(iter(names))
        result.setdefault(name, []).append({'color': ColorResolver.resolve(match['color']),
            'modifier': match['color'], 'text': match.group(), 'start': match.start(), 'end': match.end()})
    return result


def preserve_edit_colors(turn, request):
    """Preserve explicit source filters and new-instance colours.

    Original selection colour and replacement rendering colour are different
    roles. In particular a red source does not colour its blue replacement.
    All changes are validated by the existing typed scene-edit contracts.
    """
    if turn.status != 'accepted' or turn.scene_edit is None:
        return turn, []
    evidence = noun_colors(request.instruction, request.asset_catalog)
    edit = turn.scene_edit
    entities = {entity.entity_id: entity for entity in edit.entities}
    # A colour demonstrative can qualify the only edit subject without a catalog noun.
    subjects = {op.target for op in edit.operations if op.operation not in {"add", "replace"}}
    if len(subjects) == 1:
        subject = entities.get(next(iter(subjects)))
        if subject and not evidence.get(subject.semantic_name.casefold()):
            palette = "|".join(re.escape(k) for k in sorted({*ALIASES, *PALETTE}, key=len, reverse=True))
            marks = list(re.finditer(r"(?<![a-z])(?P<c>" + palette + r")(?:的(?:那|这)(?:一)?个|\s+one\b)", request.instruction, re.I))
            if len(marks) == 1 and not any(op.reference for op in edit.operations):
                m = marks[0]
                evidence[subject.semantic_name.casefold()] = [dict(modifier=m["c"], color=ColorResolver.resolve(m["c"]), text=m[0], start=m.start(), end=m.end())]
    operations = []
    applied = []
    # Bind a noun modifier to an existing entity only when both its semantic
    # role and its colour are unique. Repeated names (including a replacement
    # of the same kind) require the model to distinguish the mentions.
    existing = {op.target for op in edit.operations if op.operation != 'add'}
    existing.update(op.reference for op in edit.operations if op.reference)
    created = {op.target for op in edit.operations if op.operation == 'add'}
    created.update(op.replacement_entity for op in edit.operations if op.replacement_entity)
    for identifier in sorted(existing - created):
        entity = entities.get(identifier)
        if entity is None:
            continue
        name = entity.semantic_name.casefold()
        mentions = evidence.get(name, [])
        if not mentions or sum(e.semantic_name.casefold() == name for e in entities.values()) != 1:
            continue
        if len({item['color'] for item in mentions}) != 1:
            continue
        # Keep named colour vs exact HEX semantics for OLS metadata evidence.
        modifier = mentions[0]['modifier']
        if entity.color is not None:
            if ColorResolver.resolve(entity.color) != mentions[0]['color']:
                raise BrainError('task_understanding_attribute_conflict', 'understanding',
                                 '筛选颜色与用户描述不符', category='semantic_protocol')
            continue
        entities[identifier] = type(entity).model_validate({**entity.model_dump(), 'color': modifier})
        applied.append({'entity_id': identifier, 'field': 'selection_color', 'value': modifier,
                        'source': 'explicit_noun_modifier', 'evidence': mentions})
    for index, operation in enumerate(edit.operations):
        identifier = operation.replacement_entity if operation.operation == 'replace' else operation.target
        entity = entities.get(identifier)
        if operation.operation not in {'add', 'replace'} or entity is None:
            operations.append(operation)
            continue
        mentions = evidence.get(entity.semantic_name.casefold(), [])
        colors = {item['color'] for item in mentions}
        if not colors:
            operations.append(operation)
            continue
        if operation.operation == 'add' and len(colors) > 1 and len(edit.operations) == 1:
            # In a relative add, only noun modifiers in the object of the add verb
            # can describe the created instance. Earlier mentions qualify its anchor.
            verb = list(re.finditer(r'添加|增加|新增|加|\b(?:add|create)\b', request.instruction, re.I))
            if len(verb) == 1 and operation.reference and operation.reference != identifier:
                following = [item for item in mentions if item['start'] >= verb[0].end()]
                preceding = [item for item in mentions if item['end'] <= verb[0].start()]
                ref = entities.get(operation.reference)
                if len(following) == 2 and not preceding:
                    connective = request.instruction[following[0]['end']:following[1]['start']]
                    if re.fullmatch(r"\s*(?:(?:to|on) the (?:left|right) of|beside|near|next to|behind|in front of)\s+(?:the\s+)?", connective, re.I):
                        following, preceding = following[:1], following[1:]
                if len(following) == len(preceding) == 1 and ref and ref.semantic_name == entity.semantic_name:
                    mentions, colors = following, {following[0]['color']}
                    if ref.color and ColorResolver.resolve(ref.color) != preceding[0]['color']:
                        raise BrainError('task_understanding_attribute_conflict', 'understanding', '参照物颜色冲突')
                    entities[ref.entity_id] = type(ref).model_validate({**ref.model_dump(), 'color':preceding[0]['modifier']})
                    applied.append({'entity_id':ref.entity_id,'field':'selection_color','source':'reference_noun_modifier','evidence':preceding})
        current = operation.properties.get('color') if operation.operation == 'add' else entity.color
        if current is None and operation.operation == 'add':
            current = entity.color
        if current is not None:
            if ColorResolver.resolve(current) not in colors:
                raise BrainError('task_understanding_attribute_conflict', 'understanding',
                    '模型颜色与用户明确颜色不一致', path=f'scene_edit.operations[{index}]',
                    category='semantic_protocol', value=current)
            operations.append(operation)
            continue
        if len(colors) != 1:
            raise BrainError('task_understanding_attribute_unbound', 'understanding',
                '同类物体的多个颜色尚未绑定到具体操作', category='semantic_protocol',
                path=f'scene_edit.operations[{index}]')
        color = next(iter(colors))
        if operation.operation == 'add':
            operation = type(operation).model_validate({**operation.model_dump(),
                'properties': {**operation.properties, 'color': color}})
        else:
            entity = type(entity).model_validate({**entity.model_dump(), 'color': color})
            entities[identifier] = entity
        operations.append(operation)
        applied.append({'operation_index': index, 'entity_id': identifier, 'field': 'color',
                        'value': color, 'source': 'explicit_noun_modifier', 'evidence': mentions})
    if not applied:
        return turn, []
    edit = type(edit).model_validate({**edit.model_dump(), 'operations': operations,
                                    'entities': [entities[e.entity_id] for e in edit.entities]})
    return turn.model_copy(update={'scene_edit': edit}), applied
