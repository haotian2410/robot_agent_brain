"""A session-owned goal history with a strict proposal / confirmation boundary.

The simulation already has transactional state, so only the dialogue lifecycle
from the real planner belongs here. No private image identifiers or invented
physical observations enter the simulator.
"""
from __future__ import annotations

from copy import deepcopy
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ..contracts.spatial import DIRECTIONAL_LANDINGS
from ..semantics.sequence_text import sequence_text
from .pending_proposal import PendingSelection, PendingSequence, PendingTransfer


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Revision(_Strict):
    turn: str
    intent: Literal["new_task", "refine", "revise", "append", "cancel", "follow_up", "ask", "status"]
    utterance: str
    before: str
    after: str
    changes: list[dict] = Field(default_factory=list)
    replaced: list[dict] = Field(default_factory=list)


class Confirmed(_Strict):
    source_turn: str
    scene_id: int
    version: int
    sub_version: int
    digest: str
    focus: list[int]
    hands: dict[str, int | None]
    unknown_hands: list[str] = Field(default_factory=list)
    transaction_ids: list[str]
    completed_steps: list[str]
    control_run_id: str | None = None
    control_run_ids: list[str] = Field(default_factory=list)
    objects: list[dict] = Field(default_factory=list)


def predicted_effects(commands):
    """Project only effects declared by the command, never poses or execution success."""
    effects = []
    for command in commands or ():
        if not isinstance(command, dict):
            continue
        op = command.get("skill_name")
        params = command.get("parameters")
        if not isinstance(params, dict):
            continue
        effect = {"command_id": command.get("command_id"), "arm": command.get("arm")}
        if op == "PickAndPlace":
            source, dest = params.get("PickUp") or {}, params.get("PlaceOn") or {}
            effect.update(source=source.get("target"), destination=dest.get("target"),
                          placement=deepcopy(dest), holding_after=None)
        elif op == "PickUp":
            effect.update(source=params.get("target"), holding_after=params.get("target"))
        elif op == "PlaceOn":
            effect.update(destination=params.get("target"), placement=deepcopy(params), holding_after=None)
        elif op == "Pour":
            effect.update(source=params.get("source"), destination=params.get("target"),
                          pouring_arm=command.get("pouring_arm"), receiving_arm=command.get("receiving_arm"),
                          grip_change=False)
        elif op in {"Open", "Close"}:
            effect.update(mechanism=params.get("target"), link=params.get("link"),
                          opening="open" if op == "Open" else "closed")
        else:
            continue
        effects.append(effect)
    return effects


def _observations(scene, ids):
    """Small evidence snapshot, taken *only* from the committed Scene."""
    rows = []
    for obj in scene.objects:
        if obj.object_id_in_scene not in ids:
            continue
        fields = {"Semantic": ("semantic_name", "support"),
                  "Transform": ("position", "quaternion_xyzw", "scale"),
                  "RobotDriver": ("now_joint_positions_rad",),
                  "MeshRenderer": ("forceOverrideColor",)}
        record = {"id": obj.object_id_in_scene}
        for c in obj.components:
            for key in fields.get(c.component_type, ()):
                if key in c.properties:
                    record[key] = deepcopy(c.properties[key])
        rows.append(record)
    return rows


class ProposedPlacement(_Strict):
    """Requested landing, never a measured scene pose or a choice of object."""
    relation: Literal[*DIRECTIONAL_LANDINGS]
    distance: str | None = None

    @classmethod
    def from_intent(cls, intent):
        if not intent or len(intent.operations) != 1:
            return None
        op, = intent.operations
        target = op.placement_target
        if (not target or target.kind != "relative_object"
                or target.relation not in DIRECTIONAL_LANDINGS):
            return None
        return cls(relation=target.relation,
                   distance=target.offset.measurement.phrase if target.offset else None)


class PendingWording(_Strict):
    """Only words and role answers from an unexecuted proposal may be restored."""
    remaining: list[str]
    answers: dict[str, str] = Field(default_factory=dict)


class RelativeEdit(_Strict):
    """Confirmed pair only. Never store or replay the previous edit program."""
    target: int
    reference: int
    relation: Literal["left_of", "right_of", "front_of", "behind"]
    catalog_revision: str

    @classmethod
    def from_result(cls, turn, result):
        edit = turn.scene_edit
        if (edit.scene_basis != "current" or len(edit.operations) != 1
                or not turn.asset_catalog_revision or not result.scene_patch):
            return None
        op = edit.operations[0]
        if (op.operation != "move_relative" or not op.reference
                or op.relation not in {"left_of", "right_of", "front_of", "behind"}
                or op.placement_offset and op.placement_offset.frame != "table"
                or op.reference not in {e.entity_id for e in edit.entities}):
            return None
        target, reference = (result.edit_bindings.get(k, []) for k in (op.target, op.reference))
        if len(target) == len(reference) == 1 and target != reference and result.focus_object_ids == target:
            return cls(target=target[0], reference=reference[0], relation=op.relation,
                       catalog_revision=turn.asset_catalog_revision)

    def with_spacing(self, instruction, offset):
        from ..contracts.turn import BrainTurn, SceneEditIntent, SceneEditPlan
        from ..contracts.task_intent import TaskEntity
        offset.measurement.verify_binding(instruction, "op-1", "placement_offset")
        # The two IDs were resolved against the committed Scene. In particular
        # do not re-run a spatial superlative after moving its former winner.
        roles = [TaskEntity(entity_id=role, category="object", scene_object_ids=[identifier])
                 for role, identifier in (("item", self.target), ("anchor", self.reference))]
        edit = SceneEditIntent(operation_id="op-1", operation="move_relative",
                               target="item", reference="anchor", relation=self.relation,
                               placement_offset=offset)
        return BrainTurn(status="accepted", turn_kind="scene_edit", instruction=instruction,
                         scene_edit=SceneEditPlan(entities=roles, operations=[edit]),
                         asset_catalog_revision=self.catalog_revision)


class GoalMemory(_Strict):
    version: Literal["sim-goals/2"] = "sim-goals/2"
    goal_id: str = ""
    original_goal: str = ""
    current_goal: str = ""
    completed_domain: Literal["scene_edit", "scene_layout", "scene_query", "robot_task"] | None = None
    remaining: list[str] = Field(default_factory=list)
    prior_wording: list[PendingWording] = Field(default_factory=list)
    shared_transfer: PendingTransfer | None = None
    bound_choice: PendingSequence | None = None
    reorderable: PendingSequence | None = None
    proposed_placement: ProposedPlacement | None = None
    pending_selection: PendingSelection | None = None
    placement: RelativeEdit | None = None
    lifecycle: Literal["empty", "waiting", "planned", "completed", "cancelled",
                       "failed", "needs_verification"] = "empty"
    changes: dict[str, dict] = Field(default_factory=dict)
    revisions: list[Revision] = Field(default_factory=list)
    predictions: list[dict] = Field(default_factory=list)
    confirmed: Confirmed | None = None
    queued_goals: list[str] = Field(default_factory=list)
    pending_questions: list[dict[str, str]] = Field(default_factory=list)
    # A direct answer can complete a typed step without a natural-language
    # rewrite. Keep the user's words and their scope separate until revised.
    selection_answers: dict[str, str] = Field(default_factory=dict)

    @property
    def has_proposal(self):
        return self.lifecycle == "planned" or (self.lifecycle == "waiting" and bool(self.pending_questions))

    def language_goal(self):
        """After partial completion never present already-committed instructions as pending."""
        if self.has_proposal:
            previous = {"state": "planned_only", "remaining": list(self.remaining)}
            if self.proposed_placement:
                previous["proposed_placement"] = self.proposed_placement.model_dump(exclude_none=True)
            if self.shared_transfer:
                previous["shared_action_member_count"] = len(self.shared_transfer.members)
            if self.reorderable:
                previous["bound_actions"] = len(self.remaining)
            if self.bound_choice and self.lifecycle == "planned" and not self.pending_questions:
                previous["has_bound_choice"] = True
            if self.selection_answers:
                previous["answers"] = dict(self.selection_answers)
                if self.pending_selection and not self.pending_questions:
                    previous["editable_selection"] = self.pending_selection.model_dump(
                        include={"role", "criterion"})
            if self.pending_questions:
                previous["unresolved_revision"] = deepcopy(self.pending_questions)
            if self.prior_wording:
                previous["prior_wording"] = [
                    v.model_dump(exclude_defaults=True) for v in self.prior_wording]
            return previous
        previous = {"state": self.lifecycle, "last_instruction": self.current_goal}
        if self.completed_domain:
            previous["completed_domain"] = self.completed_domain
        if self.placement and self.completed_domain == "scene_edit":
            previous["relative_placement"] = self.placement.relation
        return previous

    def record(self, session, turn, result, *, uncertain):
        """Idempotent; only committed scene/feedback can supply confirmed facts."""
        if any(item.turn == turn.turn_id for item in self.revisions):
            return
        ctx = getattr(session, "fusion_context", {})
        evidence = turn.recovery_evidence
        operation = ctx.get("intent") or ("refine" if evidence else "new_task")
        if turn.final_error_code == "failure_chain_cancelled":
            operation = "cancel"
        previous = (PendingWording(remaining=self.remaining, answers=self.selection_answers)
                    if self.has_proposal and self.remaining else None)
        if operation == "new_task" or not self.goal_id:
            self.goal_id = turn.turn_id
            self.original_goal = turn.raw_user_text
            self.current_goal = ""
            self.changes.clear()
            self.queued_goals.clear()
            self.revisions.clear()
            self.prior_wording.clear()
        changes = evidence.accepted_amendments if evidence else ctx.get("edits", [])
        if ctx.get("member_priority"):
            self.selection_answers["source_priority"] = turn.raw_user_text
        elif ctx.get("amended_turn") and (ctx.get("direct_answer") or
                (ctx.get("amendment_scope") or {}).get("field") in {"selection", "color"}):
            role = ctx["amendment_scope"]["subject_role"]
            self.selection_answers[role] = turn.raw_user_text
        elif operation not in {"ask", "status"} and not ctx.get("queued"):
            # A full reinterpretation already includes the accepted changes.
            self.selection_answers.clear()
        revision = Revision(turn=turn.turn_id, intent=operation, utterance=turn.raw_user_text,
            before=self.current_goal, after=turn.effective_instruction or turn.raw_user_text,
            changes=deepcopy(changes))
        for item in changes:
            key = str(item.get("subject_role", "task")) + "." + item["field"]
            if key in self.changes:
                revision.replaced.append(self.changes[key])
            self.changes[key] = {**item, "turn": turn.turn_id}
        self.revisions.append(revision)
        # The journal archives every revision. Bound only the live projection.
        self.revisions = self.revisions[-32:]
        if operation == "status":
            revision.after = self.current_goal
            return
        self.completed_domain = None
        self.placement = None
        if ctx.get("proposal_question"):
            # Questions about amending a proposal are not themselves a new
            # task. Keep the last unambiguous proposal intact across restarts.
            self.pending_questions.append({"utterance": turn.raw_user_text,
                                           "question": ctx["proposal_question"]})
            self.pending_questions = self.pending_questions[-5:]
        elif operation != "ask":
            self.pending_questions.clear()
        if operation != "ask" and not ctx.get("queued"):
            self.predictions = deepcopy(ctx.get("predictions", []))
            for prediction in self.predictions:
                prediction["expected_effects"] = predicted_effects(prediction.get("planned_commands"))
        if operation == "cancel":
            self.current_goal = revision.after = ""
            self.queued_goals.clear()
            self.remaining.clear()
            self.changes.clear()
            self.lifecycle = "cancelled"
        elif operation == "ask" or ctx.get("queued"):
            revision.after = self.current_goal
            self.lifecycle = "waiting"
            if not self.remaining:
                self.remaining = [turn.raw_user_text]
        else:
            self.current_goal = revision.after
            if ctx.get("resume") and turn.step_ledger:
                self.current_goal = revision.after = " → ".join(item.instruction for item in turn.step_ledger)
            self.remaining = [clause for item in turn.step_ledger if not item.completed_outcome
                              for clause in (item.source_clauses or [item.instruction])]
            if turn.final_outcome == "clarification_required":
                self.lifecycle = "waiting"
            elif turn.final_outcome == "plan_ready":
                self.lifecycle = "planned"
            elif turn.final_outcome == "failed" or turn.final_error_code:
                self.lifecycle = "failed"
            else:
                self.lifecycle = "completed"
            if not self.remaining and self.lifecycle in {"waiting", "failed", "planned"}:
                self.remaining = [self.current_goal]
            if self.lifecycle == "completed":
                self.remaining.clear()
                # Store the accepted domain, never infer an action from the
                # wording of a previous instruction. A mixed plan has no
                # single inheritable domain.
                domains = {s.route_hint for s in turn.step_ledger} or {result.get("turn_kind")}
                if len(domains) == 1 and domains <= {"scene_edit", "scene_layout", "scene_query", "robot_task"}:
                    self.completed_domain = domains.pop()
            if ctx.get("consumed_queue"):
                self.queued_goals.clear()
        if operation != "ask":
            proposal = (self.lifecycle == "planned" and not turn.executed and not uncertain
                        and not result.get("execution") and session.sync_state == "synchronized"
                        and not session.pending_execution_request)
            reusable = proposal and len(self.remaining) == 1 and not turn.step_ledger
            self.shared_transfer = ctx.get("planned_group") if reusable else None
            self.proposed_placement = ctx.get("proposed_placement") if reusable else None
            self.pending_selection = ctx.get("pending_selection") if reusable else None
            saved = ctx.get("planned_sequence")
            self.bound_choice = (saved if reusable and saved and not self.selection_answers
                                 and len(saved.turn.task_intent.operations) == 1 else None)
            self.reorderable = None
            if proposal and saved and len(saved.turn.task_intent.operations) > 1:
                # The first plan has one unexecuted segment. A revised plan
                # uses the same clauses from the verified permutation.
                row = turn.step_ledger[0] if len(turn.step_ledger) == 1 else None
                clauses = (row.source_clauses if row and row.status == "plan_ready_unexecuted"
                           and not row.confirmed_effects else
                           ctx.get("ordered_clauses") if not turn.step_ledger else None)
                if clauses and len(clauses) == len(saved.turn.task_intent.operations):
                    self.reorderable = saved
                    self.remaining = list(clauses)
        # The revision journal is for audit. It can contain whole tasks,
        # committed prefixes, and unaccepted questions. Never reconstruct a
        # runnable proposal from its before/after text.
        if (uncertain or session.sync_state != "synchronized" or session.pending_execution_request
                or turn.executed or any(step.completed_outcome for step in turn.step_ledger)
                or self.lifecycle in {"completed", "cancelled"}):
            self.prior_wording.clear()
        elif (previous and self.lifecycle == "planned" and operation in {"refine", "revise", "append"}
              and (self.remaining != previous.remaining or self.selection_answers != previous.answers)):
            self.prior_wording = [*self.prior_wording[-3:], previous]
        if uncertain or session.sync_state != "synchronized" or session.pending_execution_request:
            self.lifecycle = "needs_verification"
            return
        scene = session.scene
        if scene is None:
            return
        known = {o.object_id_in_scene for o in scene.objects}
        hands, unknown = {}, []
        if session.arm_states:
            for side, state in session.arm_states.arms.items():
                if state.state_known:
                    hands[str(side)] = state.holding_object
                else:
                    unknown.append(str(side))
        else:
            hands = dict(session.holding_by_arm or {"single": session.holding_object})
        for side in list(hands):
            if hands[side] is not None and hands[side] not in known:
                unknown.append(side)
                del hands[side]
        if unknown:
            self.lifecycle = "needs_verification"
        # A rejected Gateway receipt also has a transactionID. Only use
        # positive confirmations (older gateways used accepted=true).
        receipts = [r for r in result.get("commitReceipts") or []
                    if isinstance(r, dict) and r.get("accepted") is not False
                    and (r.get("status") == "committed" or
                         ("status" not in r and r.get("accepted") is True))]
        records = (result.get("metrics") or {}).get("steps") or [result]
        executions = [s.get("execution") for s in records if s.get("executed") is True and not s.get("reused")]
        runs = list(dict.fromkeys(str(e["request_id"]) for e in executions if e and e.get("request_id")
                                 and e.get("writeback_status") == "committed"))
        focus = [i for i in session.dialogue.last_entity_ids if i in known]
        selected = set(focus) | {v for v in hands.values() if v is not None}
        placement = ctx.get("placement")
        if (placement and self.completed_domain == "scene_edit" and not turn.step_ledger
                and not turn.executed and len(receipts) == 1 and receipts[0].get("transactionID")
                and {placement.target, placement.reference} <= known):
            self.placement = placement
            selected.update((placement.target, placement.reference))
        for prediction in self.predictions:
            for effect in prediction.get("expected_effects", []):
                selected.update(value for key, value in effect.items()
                                if key in {"source", "destination", "mechanism"} and isinstance(value, int))
        self.confirmed = Confirmed(source_turn=turn.turn_id,
            scene_id=scene.scene_id, version=scene.scene_version, sub_version=scene.scene_sub_version,
            digest=turn.scene_after["digest"], hands=hands, unknown_hands=unknown, focus=focus,
            objects=_observations(scene, selected),
            completed_steps=[item.step_id for item in turn.step_ledger if item.completed_outcome],
            transaction_ids=list(dict.fromkeys(str(r["transactionID"]) for r in receipts if r.get("transactionID"))),
            control_run_ids=runs, control_run_id=runs[-1] if runs else None)


_CANCEL = re.compile(r"^(?:算了|取消(?:吧|了|任务|当前任务|这个任务|刚才的任务)?|(?:这|上)(?:个|次)(?:任务)?取消(?:吧|掉)?|不(?:要|用|做)了|停止|cancel(?: it| that| this task| the plan)?|never mind|forget it)[。！.! ]*$", re.I)
_ELLIPSIS = re.compile(
    r"^(?:还[有要是]|另[外一]|接着|那就|也把|算了[,，]|再来|继续|刚才那|不对|改[为成到]|换[为成到]|不要.+换|"
    r"repeat\b|do (?:that|it) again\b|one more\b|instead\b|actually\b|and (?:the )?|also\b|same (?:for|with)\b)", re.I)


def is_cancel(text):
    # Restating a complete session control does not narrow its scope.
    # A partial withdrawal, a question or an additional action must still
    # go through C+D. Each non-empty clause must qualify on its own.
    parts = [s.strip() for s in re.split(r"[,，。.!！;；\n]+", text) if s.strip()]
    return bool(parts) and all(_CANCEL.fullmatch(s) for s in parts)


def ellipsis(text):
    return bool(_ELLIPSIS.match(text.strip()))


def needs_follow_up(goals, text):
    if not goals.current_goal or goals.lifecycle in {"empty", "cancelled", "needs_verification"}:
        return False
    # Any reply to an unexecuted proposal can be a revision. Deciding with the
    # previous *remaining* goal also covers negations, reordering and English.
    if goals.lifecycle != "completed":
        return goals.has_proposal
    if ellipsis(text):
        return True
    from ..contracts.measured_length import LENGTH
    if not goals.completed_domain or not LENGTH.search(text):
        return False
    # A length is a slot, not a request to rewrite a finished task. In
    # particular "move them 5 cm" must reach U with its plural focus intact.
    # Keep bare answers and the confirmed two-object spacing contract.
    from ..semantics.action_language import evidence
    return bool(goals.placement) or not evidence(text)


def independent_inventory_read(text):
    """A present inventory question is not an amendment to an unsent plan.

    Reuse the router's language evidence; never decide a route here. Keep
    status questions, future/past results and pronouns with the memory path.
    """
    text = text.strip()
    # Identifying an item by a present property is also an inventory query.
    # Neither a bare "which one?" nor a question about a prior action
    # specifies such a property.
    identifying = re.search(
        r"哪[^。？?，,]{0,12}(?:是|位于|靠近|离|在|最|有)[^。？?，,\s]|"
        r"\bwhich\s+(?:[\w-]+\s+){0,4}(?:is|are|has|have)\s+\w", text, re.I)
    if not re.search(
            r"(?:有|剩|剩下|共|是)(?:哪些|多少|几)|多少|数一数|数数|统计|列出|是否存在|"
            r"(?:桌[面上]|场景|台面|这里|旁边|里面|左侧|右侧).{0,8}有没有|"
            r"\b(?:count|list|how many|(?:is|are) there|do we have)\s+\w+", text, re.I) and not identifying:
        return False
    if identifying:
        if re.search(r"你|我|要|应该|该|需要|打算|选|用|"
                     r"\b(?:you|me|we|I|my|your|chosen|going|supposed|selected|needed)\b", text, re.I):
            return False
        text = re.sub(r"\bwhich\s+ones?\b", "which item", text, flags=re.I)
    if re.search(
            r"之前|之后|刚才|完成|已经|放完|以后|如果|计划|步骤|命令|任务|是不是|它|这些|那些|那个|这个|"
            r"动作|操作|执行|还需|做完|几步|多少步|几[秒分]|多久|多少[秒分]|"
            r"过[几多]|了[几多]|还没|了没|还要|然后|最后|顺便|再|"
            r"\b(?:before|after|did|done|completed|will|would|plan|commands?|steps?|tasks?|already|then|also|"
            r"it|them|those|these|ones?|more|instead)\b", text, re.I):
        return False
    from ..semantics.action_language import evidence
    return set(evidence(text)) == {"Q"}


def explicit_new_goal(text):
    """A self-contained imperative can supersede even an unanswered revision.

    Bare corrections and relative time phrasing must still be routed with
    memory. In particular, a model deciding to append is not authority to
    execute an unconfirmed earlier plan alongside a new independent goal.
    """
    text = text.strip()
    if independent_inventory_read(text):
        return True
    if re.search(r"先后|然后|顺序|之前|刚才|不[用做要]|别|改[为成到]|换[成为]|一起|追加|再|也|还|"
                 r"同样|照旧|另|接着|最后|放完|完了|之后|重复|继续|它|[那这]个|"
                 r"\b(?:instead|also|another|after|then|next|too|as well|when|same|again|it|them)\b",
                 text, re.I):
        return False
    if named_transitive_command(text):
        return True
    match = re.fullmatch(
        r"(?:(?:现在|新任务|请|帮我|请帮我)[，, ]*)*(?:拿起|抓起|捡起|夹起|打开|拉开|关闭|关上|删除|移除|查询)"
        r"([^，。；,;?!！？]+?)[.。!！]*|"
        r"(?:(?:now|please)[, ]+)*(?:pick up|grab|grasp|open|close|delete|remove)\s+"
        r"([^,;.!?]+?)[.!]*", text, re.I)
    if not match:
        return False
    subject = (match[1] or match[2]).strip()
    return not re.fullmatch(
        r"(?:最|[左右前后]|面|侧|边|的|第|[几一二两三四五六七八九十\d]|个|件|东西|物体|目标)+|"
        r"(?:(?:a|the|this|that|first|second|left|right|leftmost|rightmost|one|other|object|item)\s*)+",
        subject, re.I)


def append_proposal(remaining, addition, *, english=False):
    """Compose only uncommitted language, tolerating a model that echoed it.

    Treat a complete, verbatim prefix followed by a sequencing connective
    as a full proposal. Do not deduplicate similar utterances or repeated
    commands requested as a separate action.
    """
    base = sequence_text(remaining, english=english)
    prefix = base.rstrip("。.!！ ")
    if prefix and addition.startswith(prefix) and re.match(
            r"^(?:[，。；,;.]\s*(?:然后|再|最后|并|then\b|and\b)|\s+(?:then|and)\b|(?:之?后|以?后)[，,])",
            addition[len(prefix):], re.I):
        return addition
    return sequence_text([base, addition], english=english) if base else addition





def named_transitive_command(text):
    """Recognize an explicit source and a complete new action without a scene.

    Limited to standalone syntax. Slot completions, pronouns, negations,
    relative clauses and explicit revisions remain eligible for R.
    """
    match = re.fullmatch(
        r"(?:我是说|新任务|现在|那就|直接|请|请帮我|帮我)?[,，\s]*(?:把|将)"
        r"(?P<subject>[^，,。;；]{1,40}?)"
        r"(?:拿起来?|抓起来?|拿走|放下|移除|删除|删掉|打开|拉开|关上|关闭|推回去?|"
        r"(?:移到|移动到|挪到|放进|放到|放在|放入|摆在|放回)[^，,；。]{1,54}|"
        r"(?:放|摆|挪|移)[^，,；。]{1,44}(?:里|上|内|中|旁边|[左右前后][方边面侧]))"
        r"(?:吧|就行|即可)?[!！。.\s]*", text.strip())
    if not match or re.search(r"放(?:进去|回去|到?[这那](?:儿|里|边))|挪到[那这](?:儿|里)", text):
        return False
    subject = match["subject"].strip()
    generic = re.fullmatch(
        r"(?:刚才|之前|这|那|另|前面|后面|左边|右边|上面|下面|最|的|[一二两三四五六七八九十\d]|个|只|件|它|他|她|们|这些|那些|东西)+",
        subject)
    return not generic and not re.search(r"别|不要|取消|改[为成]|换[成为]|不对", text)





def incomplete(chain):
    return [item for item in chain.step_ledger if not item.completed_outcome]


def _rejected_language_step(chain):
    """A pre-dispatch translation error is not a missing object selection."""
    pending = incomplete(chain)
    if not pending:
        return None
    first = pending[0]
    if (first.status != "rejected" or first.receipts or first.control_run_ids
            or first.confirmed_effects or not first.attempts):
        return None
    for attempt in first.attempts:
        error = attempt.get("error") or {}
        if (attempt.get("executed") is not False or attempt.get("outcome") != "failed"
                or error.get("stage") not in {"understanding", "semantic_validation"}
                or error.get("clarification_question")):
            return None
    return first


def retry_rejected_step(chain, memory, text, current_digest):
    """Reuse only the verbatim unexecuted clause on an explicit, unqualified retry.

    This substitutes for R's amendment, not for any of D, routing, U, grounding,
    the frozen prefix checks, or the session transaction.
    """
    from ..models.failure_context import FailureContextDecision
    if not re.fullmatch(
            r"(?:请|麻烦)?(?:继续|重试|接着做|再试一次|再试一下)(?:执行|处理|完成)?"
            r"(?:(?:刚才|上次|之前|上一个)?(?:没完成|未完成|剩下|失败|中断)的?(?:步骤|部分|任务|操作))?"
            r"|(?:please\s+)?(?:resume|retry|continue|try again)(?:\s+(?:the\s+)?"
            r"(?:previous|unfinished|failed|remaining|last)\s+(?:step|steps|task|operation))?",
            text.strip().rstrip("。.!！").strip(), re.I):
        return None
    row = _rejected_language_step(chain)
    known = memory.goals.confirmed
    if (not row or not row.instruction.strip() or not row.route_hint
            or len(row.source_clauses) > 1 or chain.state.value != "waiting_user"
            or not known or not current_digest or known.digest != current_digest
            or (row.scene_before or {}).get("scene_digest") != current_digest
            or row.scene_after != row.scene_before
            or any(step.status != "not_run" or step.attempts or step.receipts or step.control_run_ids
                   for step in incomplete(chain)[1:])):
        return None
    return FailureContextDecision(decision="continue_task", source_turn_id=chain.root_failure_turn_id,
        scope="failed_step", target_step_id=row.step_id, resolved_instruction=row.instruction,
        rationale="explicit_retry_unexecuted_language_step")


def retain_revision(chain, turn):
    """Refresh the single-step draft even when U asks another question.

    Composite tasks have explicit pre-dispatch checkpoints. A single task
    doesn't. Retaining the previous ledger verbatim on its second ambiguity
    would cause R to see the *original*, unqualified request next time.
    """
    if turn.step_ledger or len(chain.step_ledger) != 1 or not turn.recovery_evidence:
        return
    row = chain.step_ledger[0]
    if (row.completed_outcome or row.confirmed_effects or row.control_run_ids
            or len(row.source_clauses) > 1 or not turn.effective_instruction):
        return
    if turn.final_outcome == "clarification_required" or turn.final_error_code in {
        "grounding_ambiguous", "grounding_missing", "scene_reference_unresolved",
    }:
        row.instruction = turn.effective_instruction
        row.source_clauses = [row.instruction]
        row.task_revision += 1


def project_recovery(memory, chain):
    """A text-only projection of this task. No canonical scene, receipt or IDs."""
    from ..models.failure_context import FailureContextHistoryItem
    from ..semantics.recovery_frame import selection_role
    pending = incomplete(chain)
    current = (pending[0].instruction if pending else chain.root_instruction)
    user_turns = set(chain.failed_user_turn_ids) | {chain.root_failure_turn_id}
    history = [FailureContextHistoryItem(turn_id=t.turn_id, user=t.raw_user_text,
        outcome=t.final_outcome, error_code=t.final_error_code, effective_instruction=t.effective_instruction)
        for t in memory.recent_turns if t.turn_id in user_turns][-5:]
    if not any(row.turn_id == chain.root_failure_turn_id for row in history):
        # Appended instructions can push the root out of the bounded history.
        # Only recover evidence already present on this same durable chain.
        history = [FailureContextHistoryItem(turn_id=chain.root_failure_turn_id,
                   user=chain.root_instruction, outcome="archived"), *history[-4:]]
    rejected = _rejected_language_step(chain)
    role = selection_role(pending[0]) if pending else None
    draft = {"current_goal": current, "unresolved": not rejected,
             "corrections": [r.utterance for r in memory.goals.revisions
                             if r.intent in {"refine", "revise"}]}
    if memory.goals.selection_answers:
        draft["answers"] = dict(memory.goals.selection_answers)
    return dict(history=history, latest_task_draft=draft,
        step_ledger=[{"step_id": item.step_id, "instruction": item.instruction, "status": item.status}
                     for item in pending[:1]], current_scene_context={}, policy_summary={},
        # Questions can contain scene-derived names and IDs. Preserve only the
        # semantic role whose value is missing, not printed candidates.
        unresolved_slots=[] if rejected else [role or unresolved_role(chain.latest_question)])


def unresolved_role(question):
    if re.search(r"目的|放到哪|哪个(?:容器|篮|托盘)|destination|where (?:to|should)", question or "", re.I):
        return "destination"
    if re.search(r"几个|多少|数量|how many|quantity", question or "", re.I):
        return "quantity"
    return "selection_or_action"
