"""Strict wire models for the isolated failure-context.v1 recovery round.

This module deliberately has no command or permission fields.  The recovery
model may amend a user request, but it cannot authorize execution or bypass a
scene/lease validator.
"""
from __future__ import annotations

from functools import lru_cache
import re
from typing import Any, Literal, Union, get_args
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator
from ..contracts.spatial import (BINARY_SPATIAL_RELATIONS, EXTREME_SPATIAL_RELATIONS,
                                 HALF_SPATIAL_RELATIONS, SpatialRelationType)
from ..contracts.task_intent import TaskType
from ..contracts.measured_length import LENGTH, MeasuredLength, PlacementOffset, quoted_length
from ..contracts.turn import SceneEditIntent
from ..semantics.sequence_text import sequence_text


class FailureContextHistoryItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    turn_id: str
    user: str
    assistant: str | None = None
    outcome: str
    error_code: str | None = None
    effective_instruction: str | None = None
    effects: dict[str, Any] = Field(default_factory=dict)


class _ChooseColor(BaseModel, extra="forbid", strict=True):
    intent: Literal["reselect"]
    color: str = Field(min_length=1)


class _ChooseRank(BaseModel, extra="forbid", strict=True):
    intent: Literal["reselect"]
    rank: Literal[*sorted(EXTREME_SPATIAL_RELATIONS)]
    quote: str = Field(min_length=1)


class _ChooseRegion(BaseModel, extra="forbid", strict=True):
    intent: Literal["reselect"]
    region: Literal[*sorted(HALF_SPATIAL_RELATIONS)]
    quote: str = Field(min_length=1)


_AmendedAction = Literal["transfer", "unchanged", "mechanism"]


def hold_question(english: bool):
    return ("Should I only pick it up, or place it somewhere as well?"
            if english else "请确认是只拿起并保持夹持，还是要放到某处？")


def hold_only_turn(turn):
    """The amended end condition cannot silently become the old transfer."""
    from ..contracts.turn import BrainTurn
    from ..response_language import language
    operations = turn.task_intent.operations if turn.task_intent else ()
    if operations and all(op.task_type == TaskType.GRASP for op in operations):
        return turn
    return BrainTurn(turn_kind="robot_task", instruction=turn.instruction,
                     status="clarification_required", clarification_question=hold_question(language() == "en-US"))


class FollowUp(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    intent: Literal["append", "revise", "follow_up", "new_task", "ask", "cancel", "status"]
    instruction: str = Field(min_length=1)
    member_priority: Literal[*sorted(EXTREME_SPATIAL_RELATIONS)] | None = None
    reuse: bool = False
    permutation: list[int] | None = None
    reselect: _ChooseColor | _ChooseRank | _ChooseRegion | None = None
    spacing: PlacementOffset | None = None
    action: _AmendedAction | Literal["grasp_only"] | None = None
    verb: str = ""


class OrderedRevision(BaseModel):
    """Retain each complete source/action/reference association during reordering."""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)
    original_actions: list[str]
    new_order: list[int]
    question: str

    @model_validator(mode="after")
    def whole_permutation(self):
        if self.question:
            if self.original_actions or self.new_order:
                raise ValueError("ambiguous_revision_cannot_schedule")
        elif (len(self.original_actions) < 2 or any(not s.strip() for s in self.original_actions)
              or sorted(self.new_order) != list(range(1, len(self.original_actions) + 1))):
            raise ValueError("order_must_be_a_complete_permutation")
        return self

    def as_follow_up(self, *, english):
        if self.question:
            return FollowUp(intent="ask", instruction=self.question)
        # A permutation cannot distinguish two copies of the same action.
        # Do not duplicate the original group or silently collapse the list.
        if len({line.strip() for line in self.original_actions}) != len(self.original_actions):
            question = ("Which distinct items or actions should I put first?" if english else
                        "请说明优先处理哪些不同的物体或动作。")
            return FollowUp(intent="ask", instruction=question)
        result = sequence_text((self.original_actions[n - 1].strip() for n in self.new_order), english=english)
        return FollowUp(intent="revise", instruction=result)


class _Signal(BaseModel, extra="forbid"):
    intent: Literal["new_task", "cancel", "status"]


class _Restore(BaseModel, extra="forbid"):
    intent: Literal["restore"]


class _Reaffirm(BaseModel, extra="forbid"):
    """Unchanged proposal. There is no authority to name a new target."""
    intent: Literal["keep_choice"]
    confirmation: str = Field(min_length=1, strict=True)


class _Ask(BaseModel, extra="forbid", str_strip_whitespace=True):
    intent: Literal["ask"]
    question: str = Field(min_length=1)


class _UnresolvedGoal(BaseModel, extra="forbid", str_strip_whitespace=True):
    intent: Literal["unresolved_goal"]
    question: str = Field(min_length=1)


class _AfterCompletion(BaseModel, extra="forbid", str_strip_whitespace=True):
    intent: Literal["follow_up"]
    instruction: str = Field(min_length=1)


class _SetSeparation(BaseModel, extra="forbid", strict=True):
    """There is exactly one confirmed pair and one quoted measure."""
    intent: Literal["follow_up"]
    distance_is: Literal["edge_to_edge", "center_to_center", "reference_boundary", "final_default"]

    def offset(self, text):
        measure, = LENGTH.finditer(text)
        value, unit = quoted_length(measure[0])
        distance = MeasuredLength(operation_id="op-1", field="placement_offset",
                                  clause=text, phrase=measure[0], value=value, unit=unit)
        if self.distance_is == "final_default":
            return PlacementOffset(measurement=distance)
        return PlacementOffset(measurement=distance, basis=self.distance_is)


class _OtherMeasure(BaseModel, extra="forbid", str_strip_whitespace=True):
    intent: Literal["follow_up"]
    distance_is: Literal["travel", "increment", "query", "other"]
    instruction: str = Field(min_length=1)


class _CurrentOnly(BaseModel, extra="forbid", str_strip_whitespace=True):
    """Switching the action to an edit, layout or read does not revive a proposal."""
    intent: Literal["revise"]
    verb: str = Field(min_length=1)
    action: Literal["current_only"]


class _Rewrite(BaseModel, extra="forbid", str_strip_whitespace=True):
    intent: Literal["revise"]
    verb: str
    action: _AmendedAction
    instruction: str = Field(min_length=1)


class _HoldOnly(BaseModel, extra="forbid", str_strip_whitespace=True):
    """This change has one participant. No destination can be inherited."""
    intent: Literal["revise"]
    verb: str = Field(min_length=1)
    action: Literal["grasp_only"]
    source: str = Field(min_length=1)


class _Append(BaseModel, extra="forbid", str_strip_whitespace=True):
    intent: Literal["append"]
    instruction: str = Field(min_length=1)


class _Reorder(BaseModel, extra="forbid", strict=True):
    intent: Literal["reorder"]
    original_actions: list[str] = Field(min_length=2, json_schema_extra={"uniqueItems": True})
    new_order: list[int] = Field(min_length=2, json_schema_extra={"uniqueItems": True})


class _Permute(BaseModel, extra="forbid", strict=True):
    intent: Literal["reorder"]
    new_order: list[int] = Field(min_length=2, json_schema_extra={"uniqueItems": True})


class _MemberFirst(BaseModel, extra="forbid", strict=True):
    """This amendment can move one member to the front. Nothing else."""
    intent: Literal["member_first"]
    first: Literal[*sorted(EXTREME_SPATIAL_RELATIONS)]


_AFTER = TypeAdapter(_Signal | _Ask | _AfterCompletion)


@lru_cache(maxsize=32)
def _planned_contract(*options):
    return TypeAdapter(Union[options])


def continuation_contract(previous, *, restorable=False, priority=False, text=""):
    """Lifecycle selects the permissions. Only the model interprets the change."""
    if previous.get("state") != "planned_only":
        if (previous.get("state") == "completed" and previous.get("completed_domain") == "scene_edit"
                and previous.get("relative_placement") and len(list(LENGTH.finditer(text))) == 1):
            from .fusion_roles import may_change_members
            from ..semantics.action_language import evidence
            # A field-only edit cannot change members, answer a question or
            # represent two actions. Retain the normal follow-up path for these.
            cues = evidence(text)
            if not may_change_members(text) and "Q" not in cues and sum(map(len, cues.values())) <= 1:
                return _planned_contract(_Signal, _Ask, _SetSeparation, _OtherMeasure)
        return _AFTER
    options = [_Signal]
    if previous.get("has_bound_choice") and len(previous.get("remaining", ())) == 1:
        options.append(_Reaffirm)
    shared = previous.get("shared_action_member_count", 0) >= 2
    if priority and shared:
        options.append(_MemberFirst)
    scoped = previous.get("answers")
    selector = previous.get("editable_selection") or {}
    if scoped and selector.get("role") in scoped:
        choice = {"color": _ChooseColor, "rank": _ChooseRank, "region": _ChooseRegion}.get(selector.get("criterion"))
        if choice:
            options.append(choice)
    if restorable and not scoped:
        options.append(_Restore)
    options.extend((_UnresolvedGoal, _CurrentOnly, _HoldOnly, _Rewrite))
    # A single group operation owns one binding list. Reordering that list
    # never authorises generating multiple copies of the operation itself.
    if not shared:
        options.append(_Permute if previous.get("bound_actions") else _Reorder)
    if not scoped:  # A bare instruction would drop the answers supplied by role.
        options.append(_Append)
    return _planned_contract(*options)


def read_continuation(contract, raw, text, *, english, previous_clauses=(), active_clauses=()):
    change = contract.validate_python(raw)
    if isinstance(change, _SetSeparation):
        return FollowUp(intent="follow_up", instruction=text, spacing=change.offset(text))
    if isinstance(change, _Signal):
        return FollowUp(intent=change.intent, instruction=text)
    if isinstance(change, _Reaffirm):
        if len(active_clauses) != 1:
            raise ValueError("failure_context_candidate_snapshot_changed")
        if not change.confirmation.strip() or change.confirmation not in text:
            return FollowUp(intent="ask", instruction=hold_question(english))
        return FollowUp(intent="revise", instruction=active_clauses[0], reuse=True)
    if isinstance(change, _CurrentOnly):
        if change.verb.casefold() not in text.casefold():
            raise ValueError("revision_verb_missing")
        return FollowUp(intent="new_task", instruction=text)
    if isinstance(change, _HoldOnly):
        # A selection correction can repeat the verb from a live proposal.
        # Superseded versions are only usable via the explicit restore branch.
        if not any(
                change.verb.casefold() in clause.casefold() for clause in (text, *active_clauses)):
            return FollowUp(intent="ask", instruction=hold_question(english))
        return FollowUp(intent="revise", action=change.action, verb=change.verb,
                        instruction=("Pick up " if english else "拿起") + change.source)
    if isinstance(change, _Rewrite):
        return FollowUp(**change.model_dump())
    if isinstance(change, _MemberFirst):
        return FollowUp(intent="revise", instruction=text, member_priority=change.first)
    if isinstance(change, (_ChooseColor, _ChooseRank, _ChooseRegion)):
        from ..semantics.recovery_frame import selection_color
        quote = change.color if isinstance(change, _ChooseColor) else change.quote
        if not quote.strip() or quote.casefold() not in text.casefold():
            raise ValueError("selection_quote_missing")
        if isinstance(change, _ChooseColor):
            value = selection_color(quote)
            if not value:
                raise ValueError("selection_color_unknown")
            change = change.model_copy(update={"color": value})
        return FollowUp(intent="revise", instruction=text, reselect=change)
    if isinstance(change, _Restore):
        return FollowUp(intent="revise", instruction=sequence_text(previous_clauses, english=english))
    if isinstance(change, (_Ask, _UnresolvedGoal)):
        return FollowUp(intent="ask", instruction=change.question)
    if isinstance(change, _Permute):
        answer = OrderedRevision(original_actions=list(active_clauses),
                                 new_order=change.new_order, question="").as_follow_up(english=english)
        if answer.intent == "revise":
            answer.permutation = change.new_order
        return answer
    if isinstance(change, _Reorder):
        return OrderedRevision(original_actions=change.original_actions,
                               new_order=change.new_order, question="").as_follow_up(english=english)
    return FollowUp(intent=change.intent, instruction=change.instruction)


class FailureContextRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    protocol_version: Literal["failure_context.v1"] = "failure_context.v1"
    current_user_text: str = Field(min_length=1, max_length=20000)
    root_failure_turn_id: str = Field(min_length=1)
    history: list[FailureContextHistoryItem] = Field(default_factory=list, max_length=5)
    latest_task_draft: dict[str, Any] = Field(default_factory=dict)
    step_ledger: list[dict[str, Any]] = Field(default_factory=list)
    unresolved_slots: list[str] = Field(default_factory=list)
    current_scene_context: dict[str, Any] = Field(default_factory=dict)
    catalog_revision: str | None = None
    workspace_semantics: str = "desktop_only"
    policy_summary: dict[str, Any] = Field(default_factory=dict)
    allowed_recovery_actions: list[Literal["continue_task", "revise_task", "new_task", "ask_user",
                                           "cancel_chain", "append_task"]] = Field(
                                               default_factory=lambda: ["ask_user", "cancel_chain"])


class FailureContextAmendment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    subject_role: str = Field(min_length=1)
    field: Literal["selection", "quantity", "goal", "distance", "operation", "target", "reference", "color", "placement"]
    value: Any
    evidence: dict[str, Any] = Field(default_factory=dict)


class FailureContextDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    protocol_version: Literal["failure_context.v1"] = "failure_context.v1"
    decision: Literal["continue_task", "revise_task", "new_task", "ask_user", "cancel_chain"]
    source_turn_id: str = Field(min_length=1)
    scope: Literal["failed_step", "remaining_steps", "new_task"] = "failed_step"
    target_step_id: str | None = None
    resolved_instruction: str | None = None
    amendments: list[FailureContextAmendment] = Field(default_factory=list)
    question: str | None = None
    rationale: str | None = None

    @model_validator(mode="after")
    def valid_shape(self):
        if self.decision == "ask_user":
            if not self.question or self.resolved_instruction is not None or self.amendments:
                raise ValueError("failure_context_ask_user_payload_invalid")
        elif self.decision in {"continue_task", "revise_task", "new_task"}:
            if not self.resolved_instruction:
                raise ValueError("failure_context_resolved_instruction_required")
            if self.question is not None:
                raise ValueError("failure_context_question_forbidden")
        else:
            if self.resolved_instruction is not None or self.amendments or self.question is not None:
                raise ValueError("failure_context_cancel_payload_invalid")
        if self.source_turn_id == "":
            raise ValueError("failure_context_source_turn_invalid")
        return self


class RecoverySpatialSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    relation: SpatialRelationType
    reference: str | None


class _SelectionAmendment(FailureContextAmendment):
    field: Literal["selection"]
    value: RecoverySpatialSelection | str | int


class _OtherAmendment(FailureContextAmendment):
    field: Literal["quantity", "goal", "distance", "operation", "target", "reference", "color", "placement"]


class _WireDecision(FailureContextDecision):
    amendments: list[_SelectionAmendment | _OtherAmendment] = Field(default_factory=list)


# U and the revision protocol use the same operation names and arities.
# A free-form "goal" in the old wire format had no comparable U field.
_ACTIONS = tuple(dict.fromkeys([op.value for op in TaskType] +
    list(get_args(SceneEditIntent.model_fields["operation"].annotation))))


class _Quote(BaseModel, extra="forbid", strict=True):
    source: Literal["current_user_text"]
    text: str = Field(min_length=1)


class _SpokenChange(FailureContextAmendment):
    # A field without a quote cannot be bound to the answering user.
    evidence: _Quote = Field(...)
    subject_role: Literal["source", "target", "destination", "reference", "operation", "member"]


class _ActionChange(_SpokenChange):
    field: Literal["operation"]
    value: Literal[*_ACTIONS]


class _Ranking(BaseModel, extra="forbid"):
    relation: Literal[*sorted(EXTREME_SPATIAL_RELATIONS)]
    reference: None


class _Half(BaseModel, extra="forbid"):
    # A half-space needs an explicit frame. It is not a ranking of members.
    reference: Literal["table"]
    relation: Literal[*sorted(HALF_SPATIAL_RELATIONS)]


class _Relative(BaseModel, extra="forbid"):
    relation: Literal[*sorted(BINARY_SPATIAL_RELATIONS)]
    reference: str = Field(min_length=1)


class _FilterChange(_SpokenChange):
    field: Literal["selection"]
    value: _Ranking | _Half | _Relative | Literal["all"] | int


class _CountChange(_SpokenChange):
    field: Literal["quantity"]
    value: int = Field(ge=1, strict=True)


class _LengthChange(_SpokenChange):
    field: Literal["distance"]
    value: str = Field(min_length=1)


class _SlotChange(_SpokenChange):
    field: Literal["target", "reference", "color", "placement"]
    value: str = Field(min_length=1)


_Change = _FilterChange | _ActionChange | _SlotChange | _CountChange | _LengthChange


class FusionRevision(FailureContextDecision):
    amendments: list[_Change] = Field(default_factory=list)


class PendingAddition(FailureContextDecision):
    """A quote to enqueue, with no authority to change or execute the blocked step."""
    decision: Literal["append_task"]
    scope: Literal["remaining_steps"] = "remaining_steps"
    instruction: str = Field(min_length=1)


def addition_choices(text: str) -> list[str]:
    """The complete message, or everything after a single introductory clause.

    This is a quotation boundary, not a test of intention. Never allow an
    arbitrary substring which could lose a negation, unit, or later clause.
    """
    value = text.strip()
    if not value:
        return []
    first = re.split(r"[,，;；。!！?？\n]+", value, maxsplit=1)
    if len(first) == 2 and first[0].strip() and first[1].strip():
        return [value, first[1].strip()]
    return [value]


class _Reply(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    decision: Literal["new_task", "cancel_chain"]


class _Question(_Reply):
    decision: Literal["ask_user"]
    question: str = Field(min_length=1)


class _Revision(_Reply):
    decision: Literal["continue_task", "revise_task"]
    amendments: list[_Change]
    resolved_instruction: str = Field(min_length=1)


_REPLY = TypeAdapter(_Reply | _Question | _Revision)


def expand_revision(value, request: FailureContextRequest, *, schema=None) -> FailureContextDecision:
    """Check the exact grant used for generation, then project once.

    R owns the semantics of the amendment. Only the ledger supplies the step
    identity and scope. A model cannot change an independent goal's wording.
    """
    from jsonschema import Draft202012Validator
    from jsonschema.exceptions import ValidationError
    text = request.current_user_text
    schema = schema or failure_context_wire_schema(fusion=True, current_text=text,
        allow_append="append_task" in request.allowed_recovery_actions)
    try:
        Draft202012Validator(schema).validate(value)
    except ValidationError as exc:
        raise ValueError("failure_context_wire_invalid") from exc
    fields = dict(value)
    if value["decision"] == "append_task":
        if ("append_task" not in request.allowed_recovery_actions
                or fields["instruction"] not in addition_choices(text)):
            raise ValueError("failure_context_append_not_authorized")
        return PendingAddition(source_turn_id=request.root_failure_turn_id, **fields)
    if value["decision"] == "new_task":
        fields.update(scope="new_task", resolved_instruction=text)
    elif "amendments" in value:
        if request.step_ledger:
            fields["target_step_id"] = request.step_ledger[0].get("step_id")
        fields["amendments"] = [_materialize_edit(edit, text) for edit in value["amendments"]]
    return FailureContextDecision(source_turn_id=request.root_failure_turn_id, **fields)


def _materialize_edit(edit, text):
    quote = edit["evidence"]["text"].strip()
    if not quote or quote.casefold() not in text.casefold():
        raise ValueError("failure_context_evidence_not_in_answer")
    field, literal = edit["field"], edit["value"]
    if field == "selection" and isinstance(literal, dict) and literal["relation"] in BINARY_SPATIAL_RELATIONS:
        anchor = literal["reference"].strip()
        if not anchor or anchor.casefold() not in text.casefold():
            raise ValueError("failure_context_reference_not_in_answer")
    if field == "distance":
        from ..contracts.measured_length import UNITS, quoted_length
        if literal.casefold() not in quote.casefold():
            raise ValueError("failure_context_evidence_not_in_answer")
        number, unit = quoted_length(literal)
        return {**edit, "value": number * UNITS[unit][0]}
    return edit


def _answer_spans(text):
    """Extractive decoding without guessing a noun or a predicate.

    Bound grammar construction on long messages. Quotation is enforced in
    both cases, independently of structured generation support.
    """
    tokens = list(re.finditer(r"[\u3400-\u9fff]|[^\W\u3400-\u9fff]+", text))
    if not 0 < len(tokens) <= 16 or len(text) > 128:
        return []
    return list(dict.fromkeys(text[first.start():last.end()]
                             for i, first in enumerate(tokens) for last in tokens[i:]))


def failure_context_wire_schema(*, fusion=False, current_text=None, allow_append=False) -> dict[str, Any]:
    if not fusion:
        return _WireDecision.model_json_schema()
    schema = _REPLY.json_schema()
    if allow_append and (quotes := addition_choices(current_text or "")):
        schema["anyOf"].append({
            "type": "object", "additionalProperties": False,
            "properties": {"decision": {"type": "string", "const": "append_task"},
                           "instruction": {"type": "string", "enum": quotes}},
            "required": ["decision", "instruction"]})
    if current_text is not None:
        from ..contracts.measured_length import LENGTH
        lengths = [m[0] for m in LENGTH.finditer(current_text)]
        if lengths:
            schema["$defs"]["_LengthChange"]["properties"]["value"]["enum"] = lengths
        else:
            schema["$defs"].pop("_LengthChange")
            schema["$defs"]["_Revision"]["properties"]["amendments"]["items"]["anyOf"].remove(
                {"$ref": "#/$defs/_LengthChange"})
        # Grant the coordinate frame on the answer, not on words copied
        # from a previous turn. The model chooses the predicate.
        from ..semantics.scene_references import SceneReferenceCatalog
        from ..semantics.noun_index import term_spans
        from .fusion_roles import has_group_reference
        from .request_schema import explicit_scene_ids
        defs = schema["$defs"]
        spans = _answer_spans(current_text)
        if spans:
            defs["_Relative"]["properties"]["reference"]["enum"] = spans
        choices = defs["_FilterChange"]["properties"]["value"]["anyOf"]
        # Evidence grants the same references in R and U. Bare cardinal
        # numbers can answer a count question; they do not grant object IDs.
        ids = sorted(explicit_scene_ids(current_text))
        for option in choices[:]:
            if option.get("const") == "all" and not has_group_reference(current_text):
                choices.remove(option)
            if option.get("type") == "integer":
                if ids:
                    option["enum"] = ids
                else:
                    choices.remove(option)
        surface = SceneReferenceCatalog().lookup("table")
        if not term_spans(current_text, (surface.canonical_id, *surface.aliases)):
            defs.pop("_Half")
            choices.remove({"$ref": "#/$defs/_Half"})
    return schema
