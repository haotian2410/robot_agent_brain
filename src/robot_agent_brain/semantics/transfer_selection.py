"""Compatibility for legacy U outputs. Not used with typed fusion roles."""
import re
from dataclasses import dataclass

from ..contracts.task_intent import QuantityMode, TaskEntity
from ..planning.layout_constraints import _number
from ..scene.colors import ALIASES, PALETTE, color_name
from ..scene.component_access import SceneIndex
from .category_aliases import default_category_aliases


def legacy_complement(intent, aliases):
    """Old U could express 'others' as an invented distance comparison.

    Limit this lossy compatibility transform to old single-operation input.
    The typed path retains observed exclusions and never reads the clause here.
    """
    from ..asset_name_normalization import canonical_name

    if len(intent.operations) != 1:
        return intent
    op, = intent.operations
    roles = {e.entity_id: e for e in intent.entities}
    if not op.source or op.source == op.destination or op.destination not in roles:
        return intent
    match = re.fullmatch(r"\s*(?:请)?把(?:其他|其余)(?:的)?([^，。]+?)(?:放到|放在|放进)(.+?)[。！]?\s*", intent.instruction)
    if not match or op.source not in roles:
        return intent
    noun = canonical_name(match.group(1), aliases)
    if any(canonical_name(roles[key].semantic_name, aliases) != noun for key in (op.source, op.destination)):
        return intent
    group = roles[op.source].model_copy(update={
        "scene_object_ids": [], "exclude_scene_object_ids": [], "quantity_mode": QuantityMode.ALL,
        "all_available": True, "select_count_from_candidates": False,
    })
    return intent.model_copy(update={
        "entities": [group if e.entity_id == op.source else e for e in intent.entities],
        "spatial_relations": [r for r in intent.spatial_relations if r.subject != op.source],
    })


def _alternatives(values):
    return "|".join(re.escape(value) for value in sorted(values, key=len, reverse=True))


_EN_COUNTS = {word: i for i, word in enumerate(
    ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"))}
_COLORS = _alternatives({*ALIASES, *PALETTE})
# Require a single transfer clause: an unrelated noun in a destination or
# another action cannot authorize widening the source of this operation.
_ZH_TRANSFER = re.compile(
    r"(?:请|麻烦|先|只|再|帮我|把|将|\s)*(?P<source>.+?)(?:都|全部)?(?:放|放置|装|搬|送|移)"
    r"(?:进|入|到|在|至)(?P<destination>[^，,。；;！？!?]+)[。！？!?]?")
_EN_TRANSFER = re.compile(
    r"(?:please\s+)?(?:put|place|move|transfer)\s+(?P<source>.+?)\s+"
    r"(?:into|inside|onto|in|on|to)\s+(?P<destination>[^,.;!?]+)[.!?]?", re.I)


@dataclass(frozen=True)
class SourceSelection:
    category: str
    count: int | None
    color: str | None = None
    excluded_names: frozenset[str] = frozenset()
    name: str | None = None
    on_table: bool = False


def _named_assets(noun, catalog):
    return [asset for asset in catalog.models if any(
        noun == label.casefold() or (label.isascii() and noun == label.casefold() + "s")
        for label in (asset.name, asset.display_name_chinese, *asset.aliases) if label)]


def _source_evidence(text, catalog, category_aliases, *, table_scope=False):
    text = text.strip().casefold()
    excluded = None
    # An exclusion can precede the entire clause or qualify its source noun.
    suffix = re.fullmatch(r"(.+?)[，,]\s*(?:(?:除了|不包括)(.+?)(?:以外|之外|外)?|(.+?)除外)[。.!]?", text)
    if suffix:
        text, before, after = suffix.groups()
        excluded = before or after
    prefix = re.match(r"^(?:请)?除了(.+?)(?:以外|之外|外)?[，,]\s*", text)
    if prefix:
        excluded, text = prefix[1], text[prefix.end():]
    match = _ZH_TRANSFER.fullmatch(text) or _EN_TRANSFER.fullmatch(text)
    if not match or re.search(r"然后|接着|[把将]|\bthen\b|\band\s+(?:put|place|move)\b", match["destination"]):
        return None
    source = match["source"].strip()
    on_table = False
    if table_scope:
        # "the fruit on the table" belongs to the source. It must not
        # be confused with a destination or authorize moving stored items.
        prefix = re.match(r"^(?:(?:所有|全部)的?)?(?:在|位于)?(?:桌子|桌面|桌|台面)上(?:面)?的?", source)
        qualifier = re.match(r"^(?:the\s+)?(?:table|desk|tabletop)\s+(?:into|inside|onto|in|on|to)\s+", match["destination"])
        if prefix:
            source = source[prefix.end():]
            on_table = True
        elif qualifier and text[match.end("source"):match.start("destination")].strip() == "on":
            on_table = True
        elif source.endswith((" from the table", " from the desk", " from the tabletop")):
            source = source.rsplit(" from the ", 1)[0]
            on_table = True
    exception = re.fullmatch(r"除了(.+?)(?:之外|以外|外)的?(.*)", source)
    if exception:
        excluded, source = exception.groups()
    else:
        exception = re.fullmatch(r"(.+?)\s+(?:except(?: for)?|excluding)\s+(?:the\s+)?(.+)", source)
        if exception:
            source, excluded = exception.groups()

    categories = {a.category for a in catalog.models if a.category}
    labels = {"工具": "tool", "玩具": "toy", "球类": "ball", **default_category_aliases(),
              **category_aliases, **{c: c for c in categories}}
    labels = {k.casefold(): v for k, v in labels.items() if v in categories}
    for label, category in labels.items():
        term = re.escape(label)
        if label.isascii():
            amount = r"\d+|a|an|" + _alternatives(_EN_COUNTS)
            pattern = rf"(?:all\s+)?(?:the\s+)?(?:(?P<count>{amount})\s+)?(?:(?P<color>{_COLORS})\s+)?{term}s?"
        else:
            pattern = (rf"(?:所有的?|全部的?)?(?:(?P<count>[0-9一二两三四五六七八九十]+)[个件只颗根把])?"
                       rf"(?:(?P<color>{_COLORS})的?)?{term}")
        m = re.fullmatch(pattern, source)
        if not m:
            continue
        excluded_names = set()
        if excluded:
            names = {a.name for a in _named_assets(excluded, catalog)}
            if not names:
                raise ValueError("scene_reference_unresolved: " + excluded)
            excluded_names = names
        token = m["count"]
        if token in {"a", "an"}:
            token = "one"
        count = (_EN_COUNTS[token] if token in _EN_COUNTS else int(_number(token))) if token else None
        return SourceSelection(category, count, color_name(m["color"]) if m["color"] else None,
                               frozenset(excluded_names), on_table=on_table)
    if not excluded:
        bare = re.sub(r"^(?:the|an?)\s+", "", source)
        named = {(a.name, a.category) for a in _named_assets(bare, catalog) if a.category}
        if len(named) == 1:
            name, category = named.pop()
            plural = (re.search(r"(?:都|全部)(?:放|装|搬|送|移)", text) is not None
                      or bare.isascii() and bare.endswith("s") and bare != name)
            return SourceSelection(category, None if plural else 1, name=name)
    return None


def bind_transfer_category(intent, scene, catalog, category_aliases, *, table_scope=False):
    """Normalize before grounding; the standard expander and validator check each member's put."""
    if not catalog or not scene or intent.requires_dual or not intent.operations:
        return intent
    if any(op.task_type != "pick_and_place" for op in intent.operations):
        return intent
    evidence = _source_evidence(intent.instruction, catalog, category_aliases, table_scope=table_scope)
    if evidence is None:
        return intent
    category, count = evidence.category, evidence.count
    sources = {op.source for op in intent.operations}
    if evidence.name:
        concrete = {e.semantic_name.casefold() for e in intent.entities
                    if e.entity_id in sources and not e.category_only}
        if concrete == {evidence.name.casefold()} and all(
                not e.category_only for e in intent.entities if e.entity_id in sources):
            return intent
        if concrete and len(sources) == 1:
            # A single concrete selection has no category expansion to correct.
            return intent
    first = intent.operations[0]
    # U sometimes enumerates members as independent transfers. Fold them
    # only when the rest of the operation (including the endpoint) agrees.
    def transfer(op):
        return op.model_dump(exclude={"source", "operation_id", "depends_on"})
    if any(transfer(op) != transfer(first) for op in intent.operations[1:]):
        raise ValueError("grounding_binding_conflict: category transfer destinations")
    if first.destination in sources or any(r.scope == "selection" and r.subject in sources
                                          or r.reference in sources for r in intent.spatial_relations):
        raise ValueError("grounding_binding_conflict: category transfer selection")

    # Retain a neutral source label even if U chose a specific fruit as its ID.
    source_id = evidence.name or category
    taken = {e.entity_id for e in intent.entities if e.entity_id not in sources}
    while source_id in taken:
        source_id += "_source"
    refs = {a.metadata_ref for a in catalog.models if a.name in evidence.excluded_names and a.metadata_ref}
    index = SceneIndex(scene)
    excluded_ids = []
    if evidence.on_table:
        from ..asset_name_normalization import canonical_name
        tables = {obj.object_id_in_scene for obj in index.semantic_objects()
                  if canonical_name(index.semantic(obj.object_id_in_scene).semantic_name)
                  in {"table", "work_table", "desk", "desktop", "桌子", "桌面", "台面"}}
        if not tables:
            raise ValueError("grounding_missing: table")
        excluded_ids.extend(obj.object_id_in_scene for obj in index.semantic_objects()
                            if index.semantic(obj.object_id_in_scene).support not in tables)
    if evidence.excluded_names:
        for obj in index.semantic_objects():
            oid = obj.object_id_in_scene
            if index.metadata_type(oid) == "robot":
                continue
            ref = index.metadata_ref(oid)
            if ref in refs or (not ref and index.semantic(oid).semantic_name in evidence.excluded_names):
                excluded_ids.append(oid)
    member = TaskEntity(entity_id=source_id, semantic_name=evidence.name or "", category=category,
                        category_only=evidence.name is None, color=evidence.color,
                        exclude_scene_object_ids=sorted(set(excluded_ids)), count=count if count is not None else 1,
                        all_available=count is None,
                        quantity_mode=QuantityMode.SINGLE if count == 1 else QuantityMode.ALL)
    relations = [r.model_copy(update={"subject": source_id}) if r.subject in sources else r
                 for r in intent.spatial_relations]
    needed = {first.destination, first.reference, first.target}
    if first.placement_target:
        needed.add(first.placement_target.reference)
    needed.update(r.subject for r in relations)
    needed.update(r.reference for r in relations)
    entities = [member] + [e for e in intent.entities if e.entity_id in needed and e.entity_id not in sources]
    return intent.model_copy(update={"entities": entities, "spatial_relations": relations,
                                     "operations": [first.model_copy(update={"source": source_id})]})
