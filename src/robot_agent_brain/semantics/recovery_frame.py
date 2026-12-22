"""One semantic view of an accepted step, shared by repair and fresh-U comparison.

A saved turn supplies no execution authority. A repaired turn enters the same
binding, geometry, skill planning and publication path as a newly understood one.
"""
import re

from ..asset_name_normalization import canonical_name
from ..contracts.spatial import EXTREME_SPATIAL_RELATIONS, SpatialRelation
from ..contracts.turn import BrainTurn
from ..scene.colors import PALETTE, color_name, color_name_of
from .recovery_selection import bare_comparison


def text(value):
    return str(value).strip().lower() if value is not None else ""


class StepFields:
    def __init__(self, turn, aliases=None):
        self.aliases = aliases
        self.edit = getattr(turn, "scene_edit", None)
        self.query = getattr(turn, "scene_query", None)
        self.layout = getattr(turn, "arrangement_spec", None)
        self.robot = getattr(turn, "task_intent", None)
        task = self.robot or self.edit or self.query or self.layout
        self.entities = self.layout.members if self.layout else getattr(task, "entities", [])
        self.operations = getattr(task, "operations", [])
        if self.robot:
            self.relations = self.robot.spatial_relations
        elif self.layout:
            self.relations = self.layout.selection_relations
        else:
            self.relations = getattr(task, "relations", [])

    def subjects_for(self, role, *, changed_action=False):
        if self.query:
            if role in {"source", "target"}:
                return {self.query.target}
            if role == "reference":
                return {self.query.reference} - {None}
        if self.layout and role in {"source", "target", "member"}:
            return {e.entity_id for e in self.entities}
        # R speaks about the failed operation. After an explicit action change
        # a transfer's source becomes a grasp's target (and vice versa).
        # Never conflate two distinct roles in the *same* operation, nor
        # select a different action just because it happens to use an alias.
        attribute = "target" if self.edit and role == "source" else role
        if attribute in {"source", "destination", "target", "reference"}:
            direct = {text(getattr(op, attribute, None)) for op in self.operations} - {""}
            if direct or not changed_action or not self.robot or len(self.operations) != 1:
                return direct
            op = self.operations[0]
            if role == "destination":
                return {text(op.destination_entity)} - {""}
            if role in {"source", "target"} and not op.task_type.dual_recipe:
                return {text(op.source or op.target)} - {""}
            return direct
        return {text(e.entity_id) for e in self.entities
                if canonical_name(role, self.aliases) in {canonical_name(e.entity_id, self.aliases),
                                                         canonical_name(e.semantic_name, self.aliases)}}


    def role_of(self, entity_id):
        """Project the missing role to R without disclosing any object ID."""
        if self.robot:
            roles = ("source", "destination", "target", "reference")
        else:
            roles = ("member",) if self.layout else ("target", "reference")
        matches = [role for role in roles if text(entity_id) in self.subjects_for(role)]
        return matches[0] if len(matches) == 1 else None

    def counts(self, role, subjects):
        # A layout's creation list is NOT a set of existing selectors.
        # An item defaults to one even when its group contains many copies.
        if self.layout and role in {"source", "target", "member"}:
            if self.layout.items.count_mode == "exact":
                yield self.layout.items.requested_count
            return
        for entity in self.entities:
            if text(entity.entity_id) in subjects and not getattr(entity, "all_available", False):
                yield getattr(entity, "count", None)

    def colors(self, role, subjects):
        for entity in self.entities:
            if not role or text(entity.entity_id) in subjects:
                yield getattr(entity, "color", None)
        for op in self.operations:
            if not role or role == "operation" or text(getattr(op, "target", None)) in subjects:
                yield (getattr(op, "properties", {}) or {}).get("color")

    def distances(self, role, subjects):
        if self.layout:
            if role in {"source", "target", "member", "operation"}:
                yield self.layout.spacing.value_m
        for op in self.operations:
            if role and role != "operation" and not subjects.intersection(
                    text(getattr(op, attr, None)) for attr in ("source", "target", "destination", "reference")):
                continue
            if role not in {"destination", "reference"}:
                yield getattr(op, "distance_m", None)
            offset = (getattr(op, "placement_offset", None)
                      or getattr(getattr(op, "placement_target", None), "offset", None))
            if offset:
                yield offset.measurement.metres


_SELECTION = "pending_selection.v1"


def remember_selection(chain, pending, *, scene_digest, catalog_revision):
    """Freeze only an accepted, unexecuted clause, alongside the original ledger.

    A later failed reinterpretation invalidates this checkpoint. Never revive
    the last 'good' parse over a newer unresolved user revision.
    """
    from ..session.fusion_memory import incomplete
    rows = incomplete(chain)
    if not rows:
        return
    row = rows[0]
    if (row.understanding_evidence or {}).get("source") == _SELECTION:
        row.understanding_evidence = row.canonical_turn = None
    if (not pending or row.status != "clarification" or row.control_run_ids
            or row.confirmed_effects or row.receipts or len(row.source_clauses) > 1):
        return
    turn, entity_id, *candidates = pending
    if (row.instruction != turn.instruction or row.route_hint != turn.turn_kind
            or turn.initial_robot_asset or turn.robot_setup_request or turn.robot_asset_switch):
        return
    row.canonical_turn = turn.model_dump(mode="json")
    row.understanding_evidence = {"source": _SELECTION, "entity_id": entity_id,
                                  "role": StepFields(turn).role_of(entity_id),
                                  "candidate_ids": list(candidates[0]) if candidates else [],
                                  "scene_digest": scene_digest, "catalog_revision": catalog_revision}


def selection_role(row):
    origin = getattr(row, "understanding_evidence", None) or {}
    if origin.get("source") == _SELECTION:
        return origin.get("role")


def selection_color(value):
    """Canonicalize a quoted colour or an answer consisting of that colour."""
    if isinstance(value, str):
        token = text(value).strip("。.!？? ")
        key = color_name(token.removeprefix("the ").removesuffix(" one").removesuffix("那个").removesuffix("的"))
        if key in PALETTE:
            return key
        if re.fullmatch(r"#[0-9a-f]{6}", key):
            return color_name_of(key)


def answer_selection(chain, raw, *, scene_digest, catalog_revision):
    """Resolve a closed choice directly in the role that raised the question.

    No noun substitution, new reference or role inference. The staged answer
    must still pass amend_selection against the snapshot *after* lease grant.
    """
    from ..models.failure_context import FailureContextDecision
    from ..session.fusion_memory import incomplete
    rows = incomplete(chain)
    role = selection_role(rows[0]) if rows else None
    if not role or not scene_digest or not catalog_revision:
        return None
    # Only accept an explicit qualifier. A naked word may also name a thing.
    answer = text(raw).rstrip("。.!！ ")
    if not answer.endswith(("的", "那个", " one")):
        return None
    value = selection_color(answer)
    if not value:
        comparison = bare_comparison(answer)
        if not comparison or comparison[1]:
            return None
        value = {"relation": comparison[0], "reference": None}
    row = rows[0]
    change = dict(subject_role=role, field="selection", value=value,
                  evidence=dict(source="current_user_text", text=raw))
    # This step already has a typed amendment. Appending "(role: ...)" to a
    # user's sentence made subsequent turns parse an invented second dialect.
    instruction = row.instruction
    proposal = dict(scope="failed_step", accepted_amendments=[change],
                    effective_instruction=instruction, raw_current_user_text=raw)
    if not amend_selection(chain, proposal, scene_digest=scene_digest, catalog_revision=catalog_revision):
        return None
    return FailureContextDecision(decision="continue_task", source_turn_id=chain.root_failure_turn_id,
        scope="failed_step", target_step_id=row.step_id, resolved_instruction=instruction,
        amendments=[change], rationale="explicit_answer_to_pending_selection")


def amend_selection(chain, evidence, *, scene_digest, catalog_revision, aliases=None, reference_catalog=None,
                    revision=None, asset_catalog=None):
    """Apply one explicitly named selector to a saved step. All other revisions
    go through normal D and U. In particular never use the R paraphrase as a
    source of new operations, object IDs or changed placement instructions.
    """
    from ..session.fusion_memory import incomplete
    rows = incomplete(chain)
    changes = (evidence or {}).get("accepted_amendments", [])
    if not rows or len(changes) != 1 or evidence.get("scope") != "failed_step":
        return None
    row, change = rows[0], changes[0]
    origin = row.understanding_evidence or {}
    if (origin.get("source") != _SELECTION or not scene_digest or not row.canonical_turn
            or origin["scene_digest"] != scene_digest or origin["catalog_revision"] != catalog_revision
            or change["field"] not in {"selection", "color"}
            or change["evidence"].get("source") != "current_user_text"):
        return None
    turn = BrainTurn.model_validate(row.canonical_turn)
    if (row.status != "clarification" or row.confirmed_effects or row.control_run_ids or row.receipts
            or row.instruction != turn.instruction or row.route_hint != turn.turn_kind):
        return None
    frame = StepFields(turn, aliases)
    subjects = frame.subjects_for(change["subject_role"])
    # A fully named correction may revise an earlier choice. A bare answer
    # can only fill the slot that actually caused the ambiguity.
    candidates = [e for e in frame.entities if text(e.entity_id) in subjects]
    if len(candidates) != 1:
        return None
    subject = candidates[0]
    if (subject.count != 1 or subject.scene_object_ids or subject.dialogue_ref
            or subject.dialogue_ref_set or subject.all_available):
        return None
    raw, value = evidence["raw_current_user_text"], change["value"]
    color = selection_color(raw)
    if color and color == selection_color(value) and subject.entity_id == origin["entity_id"] and not subject.color:
        subject.color = color
    elif change["field"] == "selection" and revision in {"refine", "revise"}:
        # In v2 the provider validates a *typed delta*, including an exact
        # text span, role and coordinate frame. Do not interpret the sentence
        # again or feed a paraphrase through a second language model.
        if not _apply_answer(frame, subject, origin, raw, change, reference_catalog,
                             revision=revision, asset_catalog=asset_catalog):
            return None
    elif (change["field"] == "selection" and subject.entity_id == origin["entity_id"]
            and _apply_answer(frame, subject, origin, raw, change, reference_catalog)):
        pass
    elif change["field"] != "selection" or not _apply_comparison(
            frame, subject, origin["entity_id"], raw, value):
        return None
    turn.instruction = evidence["effective_instruction"]
    if turn.task_intent:
        turn.task_intent.instruction = turn.instruction
    return BrainTurn.model_validate(turn.model_dump(mode="json"))


def _role_mentioned(frame, subject, raw, asset_catalog):
    """Require a name for out-of-order answers. Never infer a role from it."""
    from .noun_index import registered_terms, reference_vocabulary, term_spans
    _, vocabulary = reference_vocabulary(asset_catalog)
    # A stored variant set may no longer carry the original surface label.
    # Compare its identities using the same OLS tags as the first binding.
    mentioned = {name for names in registered_terms(raw, vocabulary).values() for name in names}

    def matches(entity):
        names = {entity.semantic_name, *entity.aliases, *entity.tags} - {"", None}
        names |= {k for k, v in (frame.aliases or {}).items() if v in names}
        return bool(names & mentioned or term_spans(raw, names))

    return matches(subject) and not any(matches(e) for e in frame.entities if e.entity_id != subject.entity_id)


def _apply_answer(frame, subject, origin, raw, change, catalog, *, revision=None, asset_catalog=None):
    """R has already interpreted the user's selector. Bind its anchor once.

    Current R supplies one typed selector. Historical answers only granted
    full utterances. A new role or a compound revision needs fresh U.
    """
    from ..models.request_schema import explicit_scene_ids
    from .recovery_selection import existing_anchor

    def phrase(s):
        return text(s).rstrip("。！.!？? ")

    quote = change["evidence"].get("text")
    if (not quote or not phrase(quote) or phrase(quote) not in phrase(raw)
            or (not revision and phrase(quote) != phrase(raw))):
        return False
    asked = subject.entity_id == origin["entity_id"]
    if not asked and not _role_mentioned(frame, subject, raw, asset_catalog):
        return False
    value = change["value"]
    if type(value) is int or isinstance(value, str) and value.isdecimal():
        choice = int(value)
        if (not asked or choice not in origin.get("candidate_ids", []) or
                explicit_scene_ids(raw) != {choice} or choice in subject.exclude_scene_object_ids):
            return False
        subject.scene_object_ids = [choice]
        return True
    if not isinstance(value, dict) or set(value) != {"relation", "reference"}:
        return False
    relation = value["relation"]
    if revision and relation in EXTREME_SPATIAL_RELATIONS and value["reference"] is None:
        reference = None
    else:
        reference = existing_anchor(value, raw if revision else quote, frame.entities, frame.aliases, catalog)
        if not reference or reference == subject.entity_id:
            return False
    return _put_filter(frame, SpatialRelation(subject=subject.entity_id,
                       relation=relation, reference=reference), replace=revision == "revise")


# The selection frame can contain several independent predicates for the
# same anchor: on(surface) + left(surface) + front(surface) is valid.
_FILTER_AXIS = {name: group for group in (
    EXTREME_SPATIAL_RELATIONS, ("left", "right", "left_of", "right_of"),
    ("front", "back", "front_of", "behind"), ("up", "down", "above", "below"),
    ("nearest", "near", "farthest"),
) for name in group}


def _put_filter(frame, condition, *, replace):
    axis = _FILTER_AXIS.get(condition.relation, (condition.relation,))
    prior = [r for r in frame.relations if r.scope == "selection"
             and r.subject == condition.subject and r.reference == condition.reference
             and r.relation in axis]
    if len(prior) > 1:
        return False
    if prior:
        if prior[0] == condition:
            return True
        if not replace:
            return False
        frame.relations[frame.relations.index(prior[0])] = condition
    else:
        frame.relations.append(condition)
    return True


def _apply_comparison(frame, subject, unresolved, raw, value):
    names = [subject.semantic_name, *subject.aliases, *subject.tags]
    if frame.aliases:
        names.extend(alias for alias, name in frame.aliases.items() if name == subject.semantic_name)
    comparison = bare_comparison(raw, asset_names=names)
    if not comparison:
        return False
    predicate, noun = comparison
    if (not noun and subject.entity_id != unresolved
            or value not in (predicate, {"relation": predicate, "reference": None})):
        return False
    # Keep placement predicates, other entities and independent filters intact.
    # An explicit revision of an earlier extremum replaces that extremum only.
    return _put_filter(frame, SpatialRelation(subject=subject.entity_id, relation=predicate),
                       replace=subject.entity_id != unresolved)


def validate_reinterpreted_step(turn, evidence, *, aliases=None, reference_catalog=None):
    """When a revision needed fresh U, ensure it did not drop accepted R fields."""
    amendments = (evidence or {}).get("accepted_amendments") or []
    if not amendments:
        return
    frame = StepFields(turn, aliases)
    operations, entities, relations = frame.operations, frame.entities, frame.relations
    def entity_matches(entity, value):
        names = [entity.entity_id, entity.semantic_name, *getattr(entity, "aliases", []),
                 *getattr(entity, "tags", [])]
        return canonical_name(value, aliases) in {canonical_name(n, aliases) for n in names}
    changed_action = any(a.get("field") == "operation" for a in amendments)
    for amendment in amendments:
        field, value = text(amendment.get("field")), amendment.get("value")
        role = text(amendment.get("subject_role"))
        subjects = frame.subjects_for(role, changed_action=changed_action) if role else set()
        wanted = text(value)
        found = False
        if field == "initial_robot_asset":
            found = text(getattr(turn, "initial_robot_asset", None)) == wanted
        elif field == "color":
            wanted = selection_color(value) or wanted
            colors = frame.colors(role, subjects)
            found = any((selection_color(c) or text(c)) == wanted for c in colors if c)
        elif field == "quantity":
            # R's value is an Any wire field: JSON "2" and 2 denote the
            # same positive integral quantity, not an arbitrary phrase.
            count = value if type(value) is int else (
                int(value) if isinstance(value, str) and value.isascii()
                and value.isdigit() and len(value) < 10 else None)
            found = count is not None and count > 0 and count in frame.counts(role, subjects)
        elif field == "distance":
            found = type(value) in {int, float} and any(
                d is not None and abs(d - value) <= 1e-9 for d in frame.distances(role, subjects))
        elif field in {"target", "reference", "selection"}:
            if field == "selection":
                # A fresh U may have understood an entire noun phrase. Only
                # direct patching of a saved turn requires a bare answer.
                # Here compare the accepted semantic value on its own role.
                color = selection_color(value)
                if color and any(text(e.entity_id) in subjects
                                 and selection_color(getattr(e, "color", None)) == color for e in entities):
                    continue
                from .recovery_selection import spatial_selection_matches
                spatial = spatial_selection_matches(amendment, relations, subjects, entities,
                                                    aliases, reference_catalog)
                if spatial is False:
                    raise ValueError("failure_context_u_condition_lost:selection")
                if spatial is True:
                    continue
            found = wanted in subjects or any(text(e.entity_id) in subjects and entity_matches(e, value)
                                              for e in entities)
            if frame.layout and role in {"source", "target", "member"} and field != "reference":
                found = found or any(canonical_name(value, aliases) == canonical_name(item.alias, aliases)
                                     for item in frame.layout.items.assets)
            if field == "selection":
                if wanted == "all":
                    found = found or any(text(e.entity_id) in subjects and (
                        text(getattr(e, "quantity_mode", None)) == "all"
                        or getattr(e, "all_available", False) is True) for e in entities)
                id_match = re.fullmatch(r"(?:(?:object_?id|instance_?id|ID|对象编号)\s*[:=]?\s*)?([0-9]{1,9})", value.strip(), re.IGNORECASE) if isinstance(value, str) else None
                explicit_id = value if type(value) is int else (int(id_match.group(1)) if id_match else None)
                if explicit_id is not None:
                    # This verifies that U preserved an explicit ID. Normal
                    # grounding still verifies existence and admissibility.
                    found = found or any(text(e.entity_id) in subjects
                        and getattr(e, "scene_object_ids", []) == [explicit_id] for e in entities)
        elif field == "operation":
            found = any(text(getattr(op, "task_type", None)) == wanted
                        or text(getattr(op, "operation", None)) == wanted for op in operations)
        elif field == "placement":
            found = any(text(getattr(getattr(op, "placement_target", None), "kind", None)) == wanted
                        or text(getattr(getattr(op, "placement_target", None), "relation", None)) == wanted
                        or text(getattr(op, "relation", None)) == wanted
                        for op in operations)
        if not found:
            raise ValueError(f"failure_context_u_condition_lost:{field}")

