import hashlib
import uuid
import re
from typing import ClassVar
from pydantic import BaseModel, ConfigDict, Field, model_validator
from ..contracts.scene import SceneId
from ..scene.component_access import SceneIndex
from ..asset_name_normalization import canonical_name, asset_name_for_object

class FocusTurn(BaseModel):
    turn_id: str
    scene_id: int
    roles: dict[str, list[SceneId]]


class DialogueState(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # A generic noun can refer to an earlier, heterogeneous set. It
    # describes no particular asset, instance, or number of instances.
    GENERIC_NOUNS: ClassVar[frozenset[str]] = frozenset({
        "object", "objects", "item", "items", "物体", "物品", "东西"})
    # A language projection, separate from all live bindings and object handles.
    accepted_utterances: list[str] = Field(default_factory=list)
    last_entity_id: SceneId | None = None
    last_entity_ids: list[SceneId] = Field(default_factory=list)

    incomplete_focus_set: bool = False
    focus_scope: str | None = None
    recent_focus: list[FocusTurn] = Field(default_factory=list)

    @model_validator(mode="after")
    def scope_restored_focus(self):
        if self.recent_focus and not self.focus_scope:
            self.focus_scope = uuid.uuid4().hex
        return self

    def published_focus(self, scene, *, aliases=None, assets=None):
        if scene is None:
            return {}
        index = SceneIndex(scene)
        known = {obj.object_id_in_scene: obj for obj in scene.objects}
        entries = {}
        for turn in reversed(self.recent_focus):
            if turn.scene_id != scene.scene_id:
                continue
            for role, ids in turn.roles.items():
                if not ids or len(ids) > 32 or not all(i in known for i in ids):
                    continue
                key = tuple(ids)
                if key in entries:
                    continue
                names = [asset_name_for_object(known[i], index, assets, aliases) for i in ids]
                entries[key] = dict(role=role, turn_id=turn.turn_id, ids=ids, names=names)
        published = {}
        active = self.last_entity_ids or ([self.last_entity_id] if self.last_entity_id is not None else [])
        for item in entries.values():
            identity = (self.focus_scope, scene.scene_id, scene.scene_version, scene.scene_sub_version,
                        item["turn_id"], item["role"], tuple(item["ids"]))
            handle = "f" + hashlib.sha256(repr(identity).encode()).hexdigest()[:20]
            if not self.incomplete_focus_set and active and item["ids"] == active:
                item["current"] = True
            published[handle] = item
        return published

    def remember(self, result, scene, turn_id, limit):
        self.observe(result)
        if scene is None or result.status != "accepted":
            return
        roles = {}
        if result.focus_object_ids:
            roles["focus"] = list(result.focus_object_ids)
        if result.grounded_task:
            task = result.grounded_task
            entities = {e.entity_id: e.scene_object_ids for e in task.entities}
            for role in ("source", "destination", "reference", "target"):
                ids = [i for op in task.operations for i in entities.get(getattr(op, role, None), [])]
                if ids:
                    roles[role] = list(dict.fromkeys(ids))
        if not roles:
            return
        if self.focus_scope is None:
            self.focus_scope = uuid.uuid4().hex
        if result.focus_object_ids:
            self.incomplete_focus_set = False
        self.recent_focus = [*self.recent_focus, FocusTurn(
            turn_id=turn_id, scene_id=scene.scene_id, roles=roles)][-limit:]

    # What 「它」 refers to is settled by the previous turn, not by the scene, so the
    # pronouns are matched here rather than left to the model.  他/她 count as 它 because
    # that typo is what people actually type (and what the five-clause sentence used), and
    # the lookbehind keeps 其他/其它 -- "the others" -- out of the match.
    # Grammatical case does not change a focus grant. U decides which
    # participant (including a landmark) uses the granted reference.
    PRONOUN_PLURAL: ClassVar[re.Pattern] = re.compile(
        r"它们|他们|她们|[这那](?:些|俩|几|[二两三四五六七八九十百\d]+(?=[个只支件根把块种枚台辆瓶颗]))"
        r"|\b(?:they|them|theirs?|these|those)\b", re.I)
    PRONOUN_SINGULAR: ClassVar[re.Pattern] = re.compile(
        r"(?<!其)(?:它|他|她)(?!们)|刚才那个|这个物体|上一个物体|\bits?\b"
        r"|\bthe one (?:you |we )?just added\b|\b(?:this|that)(?: (?:one|object)\b|(?=\s*[.!?]?$))", re.I)

    @staticmethod
    def _exclusion_info(instruction):
        for match in re.finditer(r"另一个|其他|其余|剩下|\bthe other\b|\bthe remaining(?: ones)?\b", instruction, re.I):
            suffix = re.split(r"[，。；;]", instruction[match.end():], maxsplit=1)[0]
            if re.search(r"不动|别动|不变|不修改|不要动|保持原样", suffix):
                continue
            return ("single" if match.group() == "另一个" or match.group().lower() == "the other" and not re.match(r"\s+\w+s\b", suffix, re.I) else "all"), suffix
        return None, ""

    def reference_scope(self, instruction, scene, *, aliases=None, assets=None, typed_scope=True):
        """Publish the *available* previous subjects, never select a U role.

        The role protocol carries the requested noun, filter and quantity.
        Keep the whole set available until bindings() intersects each role
        with the confirmed IDs. Only old text-only consumers preselect names.
        """
        by_id = {o.object_id_in_scene: o for o in scene.objects}
        ids = self.last_entity_ids or ([self.last_entity_id] if self.last_entity_id is not None else [])
        plural = bool(self.PRONOUN_PLURAL.search(instruction))
        exclusion_kind = None if typed_scope else self._exclusion_info(instruction)[0]
        if (plural or exclusion_kind == "all") and self.incomplete_focus_set:
            raise ValueError("dialogue_reference_missing")
        if exclusion_kind:
            excluded = ([self.last_entity_id] if exclusion_kind == "single" else ids)
            if not excluded or any(i is None or i not in by_id for i in excluded):
                raise ValueError("dialogue_reference_missing")
            names = [asset_name_for_object(by_id[i], SceneIndex(scene), assets, aliases) for i in excluded]
            if not all(names):
                raise ValueError("dialogue_reference_missing")
            return {"dialogue_exclude": list(dict.fromkeys(names))}
        if not (plural or self.PRONOUN_SINGULAR.search(instruction)):
            return {}
        if not ids or any(i not in by_id for i in ids):
            # Demonstratives on the first turn may describe the visible
            # current scene; only a singular pronoun requires a prior binding.
            if plural and not ids and not re.search(r"\bthem\b", instruction, re.I):
                return {}
            raise ValueError("dialogue_reference_missing")
        if not plural and len(ids) != 1:
            raise ValueError("dialogue_reference_ambiguous")
        marker = "dialogue_ref_set" if plural else "dialogue_ref"
        index = SceneIndex(scene)
        names = list(dict.fromkeys(asset_name_for_object(by_id[i], index, assets, aliases) for i in ids))
        if not all(names):
            raise ValueError("dialogue_reference_missing")
        if plural and not typed_scope:
            suffix = instruction[self.PRONOUN_PLURAL.search(instruction).end():].lstrip(' 的')
            labels = {**{name: name for name in names}, **(aliases or {})}
            matches = {canonical_name(name, aliases) for label, name in labels.items()
                       if label and suffix.casefold().startswith(label.casefold())}
            if matches:
                names = [name for name in names if name in matches]
                if not names:
                    return {}
        return {marker: names}

    def contextualize(self, instruction, scene, *, aliases=None, assets=None, typed_scope=False):
        """Compatibility adapter for text-only providers and archived prompts."""
        scope = self.reference_scope(instruction, scene, aliases=aliases, assets=assets, typed_scope=typed_scope)
        return self.legacy_annotation(instruction, scope)

    @staticmethod
    def legacy_annotation(instruction, scope):
        return instruction + "".join(f" [{key}={','.join(names)}]" for key, names in scope.items())

    def bind_complements(self, turn, scene, *, aliases=None, assets=None, category_aliases=None):
        """Apply the declared scope to just those roles. Never infer quantity.

        Positive membership, sibling roles and instance filters are independent
        of which IDs were in the last confirmed focus.
        """
        from ..grounding.semantic_entity_selector import discover_candidates

        previous = self.last_entity_ids or [self.last_entity_id]
        known = {obj.object_id_in_scene for obj in scene.objects}
        if self.incomplete_focus_set or not previous or not set(previous) <= known:
            raise ValueError("dialogue_reference_missing")
        field = {"robot_task": "task_intent", "scene_edit": "scene_edit", "scene_query": "scene_query"}[turn.turn_kind]
        payload = getattr(turn, field)
        roles = set(turn.focus_complements)
        forbidden = set()
        if turn.scene_edit:
            forbidden = {op.target for op in payload.operations if op.operation == "add"}
            forbidden.update(op.replacement_entity for op in payload.operations if op.operation == "replace")
        if roles & forbidden or not roles <= {e.entity_id for e in payload.entities}:
            raise ValueError("grounding_binding_conflict: focus requires an existing role")
        result = []
        for entity in payload.entities:
            if entity.entity_id not in roles:
                result.append(entity)
                continue
            if entity.dialogue_ref or entity.dialogue_ref_set or entity.scene_object_ids:
                raise ValueError("grounding_binding_conflict: competing instance scopes")
            base = entity.model_copy(update={"color": None, "tags": [], "exclude_scene_object_ids": []})
            pool = discover_candidates(base, scene, category_aliases, aliases=aliases, assets=assets,
                                       strict_category=True)
            exclude = set(previous).intersection(obj.object_id_in_scene for obj in pool)
            if not exclude:
                raise ValueError("dialogue_reference_missing")
            result.append(entity.model_copy(update={
                "exclude_scene_object_ids": sorted(exclude.union(entity.exclude_scene_object_ids))}))
        return turn.model_copy(update={field: payload.model_copy(update={"entities": result})})

    def apply_exclusions(self, turn, scene, *, aliases=None, assets=None):
        """Bind 'another' in Python; never ask the model for physical IDs."""
        exclusion_kind, suffix = self._exclusion_info(turn.instruction)
        if not exclusion_kind or turn.status != "accepted":
            return turn
        excluded = ([self.last_entity_id] if exclusion_kind == "single" else
                    self.last_entity_ids or [self.last_entity_id])
        if not excluded or any(i is None for i in excluded):
            raise ValueError("dialogue_reference_missing")
        index = SceneIndex(scene)
        semantics = [index.semantic(i) for i in excluded]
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
        identities = [asset_name_for_object(index.object(i), index, assets, aliases) for i in excluded]
        candidates = [entity for entity in payload_entities
                      if any(identity in
                      {canonical(name) for name in [entity.semantic_name, *entity.aliases]}
                      or entity.category_only and not entity.semantic_name and entity.category == semantic.category
                      for identity, semantic in zip(identities, semantics))]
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
            # A bare complement denotes the entire remaining set. The size of
            # the previous selection is not a count constraint on its complement.
            quantified = re.search(
                r"(?:[0-9]+|[一二两三四五六七八九十百]+)\s*(?:个|件|根|只|把|本)?"
                r"|\b(?:one|two|three|four|five|six|seven|eight|nine|ten)\b", noun_phrase, re.I)
            if quantified:
                data.update(quantity_mode="all")
            else:
                data.update(quantity_mode="all", count=1, all_available=True, select_count_from_candidates=False)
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
        # If the pronoun supplies the destination, only that slot may inherit focus.
        destination_pronoun = re.search(
            r"(?:beside|inside|onto|into|next to|on top of|(?:left|right|front) of|behind|on)\s+(?:it|them)\b"
            r"|(?:放进|放入|放到|移到|挪到)(?:它|他|她)", turn.instruction, re.I)
        if destination_pronoun:
            if field in {"scene_edit", "task_intent"}:
                subjects = {getattr(o, "destination", None) or getattr(o, "reference", None)
                            for o in payload.operations}
            elif field == "scene_query":
                subjects = {payload.reference}
        changed = []
        for entity in entities:
            name = canonical_name(entity.semantic_name, aliases)
            if entity.scene_object_ids:
                changed.append(entity)
                continue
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
            if entity.dialogue_ref and entity.semantic_name:
                index = SceneIndex(scene)
                name = asset_name_for_object(index.object(ids[0]), index, assets, aliases)
                if canonical_name(entity.semantic_name, aliases) != name:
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
                      not in self.GENERIC_NOUNS):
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
            if deleted.intersection(self.last_entity_ids):
                self.incomplete_focus_set = True
            ids = [i for i in (self.last_entity_ids or ([self.last_entity_id] if self.last_entity_id is not None else [])) if i not in deleted]
            self.last_entity_ids = ids
            self.last_entity_id = ids[0] if len(ids) == 1 else None
        if result.focus_object_ids is not None:
            self.incomplete_focus_set = False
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
