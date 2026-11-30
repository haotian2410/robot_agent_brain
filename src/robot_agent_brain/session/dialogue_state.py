import re
from typing import ClassVar
from pydantic import BaseModel, ConfigDict, Field
from ..contracts.scene import SceneId
from ..scene.component_access import SceneIndex
from ..asset_name_normalization import canonical_name, asset_name_for_object

class DialogueState(BaseModel):
    model_config = ConfigDict(extra="forbid")
    last_entity_id: SceneId | None = None
    last_entity_ids: list[SceneId] = Field(default_factory=list)

    # What 「它」 refers to is settled by the previous turn, not by the scene, so the
    # pronouns are matched here rather than left to the model.  他/她 count as 它 because
    # that typo is what people actually type (and what the five-clause sentence used), and
    # the lookbehind keeps 其他/其它 -- "the others" -- out of the match.
    PRONOUN_PLURAL: ClassVar[re.Pattern] = re.compile(r"它们|他们|她们|这些|那些")
    PRONOUN_SINGULAR: ClassVar[re.Pattern] = re.compile(r"(?<!其)(?:它|他|她)(?!们)|刚才那个|这个物体|上一个物体")

    @staticmethod
    def _exclusion_info(instruction):
        for match in re.finditer(r"另一个|其他|其余|剩下", instruction):
            suffix = re.split(r"[，。；;]", instruction[match.end():], maxsplit=1)[0]
            if re.search(r"不动|别动|不变|不修改|不要动|保持原样", suffix):
                continue
            return ("single" if match.group() == "另一个" else "all"), suffix
        return None, ""

    def contextualize(self, instruction, scene, *, aliases=None, assets=None):
        by_id = {o.object_id_in_scene: o for o in scene.objects}
        ids = self.last_entity_ids or ([self.last_entity_id] if self.last_entity_id is not None else [])
        plural = bool(self.PRONOUN_PLURAL.search(instruction))
        exclusion_kind, _ = self._exclusion_info(instruction)
        if exclusion_kind:
            excluded = ([self.last_entity_id] if exclusion_kind == "single" else ids)
            if not excluded or any(i is None or i not in by_id for i in excluded):
                raise ValueError("dialogue_reference_missing")
            names = [asset_name_for_object(by_id[i], SceneIndex(scene), assets, aliases) for i in excluded]
            if not all(names):
                raise ValueError("dialogue_reference_missing")
            return instruction + f" [dialogue_exclude={','.join(dict.fromkeys(names))}]"
        if not (plural or self.PRONOUN_SINGULAR.search(instruction)):
            return instruction
        if not ids or any(i not in by_id for i in ids):
            # Demonstratives on the first turn may describe the visible
            # current scene; only a singular pronoun requires a prior binding.
            if plural:
                return instruction
            raise ValueError("dialogue_reference_missing")
        if not plural and len(ids) != 1:
            raise ValueError("dialogue_reference_ambiguous")
        marker = "dialogue_ref_set" if plural else "dialogue_ref"
        semantics = [SceneIndex(scene).semantic(i) for i in ids]
        if any(value is None for value in semantics):
            raise ValueError("dialogue_reference_missing")
        names = list(dict.fromkeys(canonical_name(value.semantic_name) for value in semantics))
        if plural:
            index = SceneIndex(scene)
            names = list(dict.fromkeys(asset_name_for_object(by_id[i], index, assets, aliases) for i in ids))
            suffix = instruction[self.PRONOUN_PLURAL.search(instruction).end():].lstrip(' 的')
            labels = {**{name: name for name in names}, **(aliases or {})}
            matches = {canonical_name(name, aliases) for label, name in labels.items()
                       if label and suffix.casefold().startswith(label.casefold())}
            if matches:
                names = [name for name in names if name in matches]
                if not names:
                    return instruction
        return instruction + f" [{marker}={','.join(names)}]"

    def apply_exclusions(self, turn, scene, *, aliases=None):
        """Bind 'another' in Python; never ask the model for physical IDs."""
        exclusion_kind, suffix = self._exclusion_info(turn.instruction)
        if not exclusion_kind or turn.status != "accepted":
            return turn
        excluded = ([self.last_entity_id] if exclusion_kind == "single" else
                    self.last_entity_ids or [self.last_entity_id])
        if not excluded or any(i is None for i in excluded):
            raise ValueError("dialogue_reference_missing")
        semantics = [SceneIndex(scene).semantic(i) for i in excluded]
        if any(semantic is None for semantic in semantics):
            raise ValueError("dialogue_reference_missing")
        field = {"robot_task": "task_intent", "scene_edit": "scene_edit",
                 "scene_query": "scene_query", "scene_layout": "arrangement_spec"}.get(turn.turn_kind)
        if field is None:
            return turn
        payload = getattr(turn, field)
        entity_field = "members" if field == "arrangement_spec" else "entities"
        payload_entities = getattr(payload, entity_field)
        aliases = {key.casefold(): value.casefold() for key, value in (aliases or {}).items()}
        def canonical(name):
            return canonical_name(name, aliases)
        candidates = [entity for entity in payload_entities
                      if any(canonical(semantic.semantic_name) in
                      {canonical(name) for name in [entity.semantic_name, *entity.aliases]}
                      or entity.category_only and not entity.semantic_name and entity.category == semantic.category
                      for semantic in semantics)]
        noun_phrase = re.split(r"都|改|换|移|挪|放|删|拿|抓|推|拉|旋|缩|摆|排|在|到|是|有", suffix, maxsplit=1)[0]
        described = set()
        for entity in payload_entities:
            labels = [entity.semantic_name, *entity.aliases,
                      *(label for label, name in aliases.items() if canonical(name) == canonical(entity.semantic_name))]
            if any(label and label.casefold() in noun_phrase.casefold() for label in labels):
                described.add(entity.entity_id)
        if described:
            candidates = [entity for entity in candidates if entity.entity_id in described]
        if len(candidates) != 1:
            raise ValueError("dialogue_reference_ambiguous")
        target = candidates[0]
        data = target.model_dump()
        data["exclude_scene_object_ids"] = list(dict.fromkeys(
            [*target.exclude_scene_object_ids, *excluded]))
        data["dialogue_ref"] = False
        data["dialogue_ref_set"] = False
        if exclusion_kind == "all":
            data.update(quantity_mode="all", all_available=target.all_available or target.count == 1)
        replacement = type(target).model_validate(data)
        entities = [replacement if entity.entity_id == target.entity_id else entity
                    for entity in payload_entities]
        return turn.model_copy(update={field: payload.model_copy(update={entity_field: entities})})

    def apply_references(self, turn, marked_instruction, *, aliases=None):
        """Keep trusted focus scope even if U omits an optional reference flag.

        Only operation subjects use this authority. Explicit destinations and
        new/replacement entities are never rebound to an old focus by name.
        """
        if turn.status != "accepted":
            return turn
        def names(marker):
            return {canonical_name(name.strip(), aliases)
                    for match in re.finditer(r'\[' + marker + r'=([^\]]+)\]', marked_instruction)
                    for name in match[1].split(',')}
        singular, plural = names('dialogue_ref'), names('dialogue_ref_set')
        if not (singular or plural):
            return turn
        field = {"scene_edit": "scene_edit", "robot_task": "task_intent",
                 "scene_query": "scene_query", "scene_layout": "arrangement_spec"}.get(turn.turn_kind)
        if field is None:
            return turn
        payload = getattr(turn, field)
        entity_field = "members" if field == "arrangement_spec" else "entities"
        entities = getattr(payload, entity_field)
        if field == "scene_edit":
            new_ids = {op.target for op in payload.operations if op.operation == "add"}
            new_ids.update(op.replacement_entity for op in payload.operations if op.operation == "replace")
            subjects = {op.target for op in payload.operations if op.operation != "add"} - new_ids
        elif field == "task_intent":
            subjects = {op.source or op.target for op in payload.operations}
        elif field == "scene_query":
            subjects = {payload.target}
        else:
            subjects = {entity.entity_id for entity in entities}
        changed = []
        for entity in entities:
            name = canonical_name(entity.semantic_name, aliases)
            if entity.entity_id in subjects and name in plural:
                entity = type(entity).model_validate({**entity.model_dump(), 'dialogue_ref': False,
                    'dialogue_ref_set': True, 'all_available': True, 'quantity_mode': 'all'})
            elif entity.entity_id in subjects and name in singular:
                entity = type(entity).model_validate({**entity.model_dump(), 'dialogue_ref': True, 'dialogue_ref_set': False})
            changed.append(entity)
        payload = type(payload).model_validate({**payload.model_dump(), entity_field: changed})
        return turn.model_copy(update={field: payload})

    def bindings(self, intent, scene, *, aliases=None, assets=None):
        known = {o.object_id_in_scene for o in scene.objects}
        result = {}
        for entity in intent.entities:
            if entity.dialogue_ref_set:
                ids = self.last_entity_ids
            elif entity.dialogue_ref:
                ids = [self.last_entity_id] if self.last_entity_id is not None else []
            else:
                continue
            if not ids or any(i not in known for i in ids):
                raise ValueError("dialogue_reference_missing")
            # A plural focus can contain several asset kinds. An explicit
            # noun selects its subset; the destination is not that subset.
            if entity.dialogue_ref_set and entity.semantic_name:
                index = SceneIndex(scene)
                names = {canonical_name(name, aliases) for name in
                         [entity.semantic_name, *entity.aliases] if name}
                narrowed = [i for i in ids if asset_name_for_object(index.object(i), index, assets, aliases) in names]
                if narrowed:
                    ids = narrowed
                elif (not entity.category_only or canonical_name(entity.semantic_name, aliases)
                      not in {"object", "objects", "item", "items", "物体", "物品", "东西"}):
                    raise ValueError("dialogue_reference_missing")
                if narrowed:
                    from ..grounding.semantic_entity_selector import discover_candidates
                    eligible = {obj.object_id_in_scene for obj in discover_candidates(entity, scene, aliases=aliases, assets=assets)}
                    ids = [i for i in ids if i in eligible]
                    if not ids:
                        raise ValueError("dialogue_reference_missing")
            if entity.dialogue_ref_set and not entity.all_available and entity.count != len(ids):
                raise ValueError("dialogue_reference_count_mismatch")
            result[entity.entity_id] = list(ids)
        return result

    def observe(self, result):
        if result.status != "accepted":
            return
        deleted = set(result.deleted_object_ids)
        if deleted:
            ids = [i for i in (self.last_entity_ids or ([self.last_entity_id] if self.last_entity_id is not None else [])) if i not in deleted]
            self.last_entity_ids = ids
            self.last_entity_id = ids[0] if len(ids) == 1 else None
        if result.focus_object_ids is not None:
            ids = list(dict.fromkeys(i for i in result.focus_object_ids if i not in deleted))
            self.last_entity_ids = ids
            self.last_entity_id = ids[0] if len(ids) == 1 else None
            return
        if result.grounded_task is None:
            return
        by_id = {e.entity_id: e for e in result.grounded_task.entities}
        ids = list(dict.fromkeys(by_id[op.source or op.target].scene_object_id
                                 for op in result.grounded_task.operations))
        if ids:
            self.last_entity_ids = ids
            self.last_entity_id = ids[0] if len(ids) == 1 else None
