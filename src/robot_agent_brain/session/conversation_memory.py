"""Durable user-turn and bounded failure-chain memory.

This module deliberately contains no execution logic.  It is the audit and
recovery state shared by the Web outer request and the normal Brain pipeline.
Model output can only propose changes; callers must validate those changes
before storing or executing them.
"""
from __future__ import annotations

from datetime import datetime, timezone
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from ..context_v3.contracts import Pending, TurnFact
from ..context_v3.manifest.state import ManifestState
from .fusion_memory import GoalMemory


class FailureChainState(StrEnum):
    WAITING_USER = "waiting_user"
    BLOCKED_ENVIRONMENT = "blocked_environment"
    BLOCKED_SYSTEM = "blocked_system"
    BLOCKED_RECONCILIATION = "blocked_reconciliation"
    RESOLVING = "resolving"
    RESOLVED = "resolved"
    EXHAUSTED = "exhausted"
    CANCELLED = "cancelled"
    SUPERSEDED = "superseded"


class EffectEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scene_effect: Literal["none_confirmed", "committed", "unknown"] = "unknown"
    execution_effect: Literal[
        "not_started", "simulation_discarded", "partial_confirmed",
        "completed", "unknown"
    ] = "unknown"
    execution_environment: Literal["isolated_simulation", "physical_robot", "unknown"] = "unknown"
    holding_state: Literal["empty_confirmed", "holding_confirmed", "unknown"] = "unknown"
    publication_state: Literal["none", "published", "failed", "unknown"] = "unknown"
    lease_state: str | None = None
    transaction_id: str | None = None
    control_run_id: str | None = None
    evidence_source: list[str] = Field(default_factory=list)


class SemanticDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_request_id: str
    validity: Literal["validated_turn", "partial_semantics", "unparsed"] = "unparsed"
    canonical_turn: dict[str, Any] | None = None
    known_fields: list[str] = Field(default_factory=list)
    unresolved_slots: list[str] = Field(default_factory=list)
    confirmed_bindings: list[dict[str, Any]] = Field(default_factory=list)
    candidate_evidence: list[dict[str, Any]] = Field(default_factory=list)
    field_provenance: list[dict[str, Any]] = Field(default_factory=list)
    execution_authority: Literal["none"] = "none"


class RecoveryEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")
    raw_current_user_text: str
    source_turn_ids: list[str] = Field(default_factory=list)
    base_instruction: str | None = None
    effective_instruction: str | None = None
    accepted_amendments: list[dict[str, Any]] = Field(default_factory=list)
    field_sources: dict[str, str] = Field(default_factory=dict)
    superseded_fields: dict[str, Any] = Field(default_factory=dict)
    scene_basis_authorization: str | None = None
    scope: Literal["failed_step", "remaining_steps", "new_task"] = "failed_step"
    base_instruction_digest: str | None = None
    draft_digest: str | None = None
    recovery_decision_digest: str | None = None


class StepLedgerEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    step_id: str
    original_step_index: int
    task_revision: int = 0
    instruction: str
    # Adjacent motion clauses share an execution segment. Retain their
    # language boundaries for amendments and for recovering that segment.
    source_clauses: list[str] = Field(default_factory=list)
    route_hint: str | None = None
    status: Literal[
        "planned", "processing", "committed", "executed_confirmed", "answered",
        "plan_ready_unexecuted", "clarification", "rejected", "unknown", "not_run"
    ] = "planned"
    request_ids: list[str] = Field(default_factory=list)
    attempts: list[dict[str, Any]] = Field(default_factory=list)
    scene_before: dict[str, Any] | None = None
    scene_after: dict[str, Any] | None = None
    receipts: list[dict[str, Any]] = Field(default_factory=list)
    confirmed_effects: list[str] = Field(default_factory=list)
    holding_state: str | None = None
    semantic_draft_ref: str | None = None
    canonical_turn: dict[str, Any] | None = None
    understanding_evidence: dict[str, Any] | None = None
    control_run_ids: list[str] = Field(default_factory=list)

    @property
    def completed_outcome(self):
        if self.status in {"committed", "executed_confirmed"}:
            return "scene_updated"
        if self.status == "answered":
            return "answered"
        # Older checkpoints marked answered queries as not_run despite a
        # successful child receipt. A truly unstarted step has no attempts.
        if self.status == "not_run" and self.request_ids and self.attempts and self.attempts[-1].get("outcome") == "answered":
            return "answered"
        return None


class SelectionDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    entity_role: str
    chosen_ids: list[int]
    candidate_ids: list[int]
    decision_key: str
    policy: Literal["auto", "ask"] = "auto"
    color_evidence_status: Literal["verified", "unverifiable_fallback", "not_applicable"] = "not_applicable"
    color_verified: bool | None = None
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class ConversationTurn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    turn_id: str
    session_id: str
    sequence: int = Field(ge=1)
    client_request_id: str | None = None
    web_task_id: str | None = None
    raw_user_text: str
    context_facts: list[TurnFact] = Field(default_factory=list)
    effective_instruction: str | None = None
    assistant_final_text: str = ""
    final_outcome: str
    final_error_code: str | None = None
    final_stage: str | None = None
    child_request_ids: list[str] = Field(default_factory=list)
    scene_before: dict[str, Any] | None = None
    scene_after: dict[str, Any] | None = None
    scene_commit_status: str | None = None
    execution_status: str | None = None
    executed: bool = False
    publication_status: str | None = None
    lease_status: str | None = None
    effect_evidence: EffectEvidence = Field(default_factory=EffectEvidence)
    context_chain_id: str | None = None
    root_failure_turn_id: str | None = None
    auto_selection_decisions: list[SelectionDecision] = Field(default_factory=list)
    finalization_revision: int = 1
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    finalized_at: str | None = None
    recovery_evidence: RecoveryEvidence | None = None
    step_ledger: list[StepLedgerEntry] = Field(default_factory=list)


class FailureChain(BaseModel):
    model_config = ConfigDict(extra="forbid")
    chain_id: str
    root_failure_turn_id: str
    root_instruction: str
    root_task_id: str | None = None
    state: FailureChainState = FailureChainState.WAITING_USER
    failed_user_turn_ids: list[str] = Field(default_factory=list, max_length=5)
    archived_failure_count: int = Field(default=0, ge=0, exclude_if=lambda v: v == 0)
    last_attempt_turn_id: str | None = None
    last_failure_request_id: str | None = None
    latest_question: str | None = None
    accepted_task_revision: int = 0
    semantic_draft: SemanticDraft | None = None
    step_ledger: list[StepLedgerEntry] = Field(default_factory=list)
    current_failed_step_id: str | None = None
    remaining_step_ids: list[str] = Field(default_factory=list)
    scene_binding: dict[str, Any] | None = None
    catalog_revision: str | None = None
    policy_snapshot: dict[str, Any] = Field(default_factory=dict)
    selection_decisions: list[SelectionDecision] = Field(default_factory=list)
    constraint_revision: int = 0
    lifecycle_revision: int = 0
    platform_signature: str | None = None
    config_fingerprint: str | None = None

    def register_failed_turn(self, turn_id: str, *, continuous=False) -> int:
        if turn_id not in self.failed_user_turn_ids:
            if continuous and len(self.failed_user_turn_ids) == 5:
                # Keep the short audit window, not an expiry on the manifest.
                self.failed_user_turn_ids.pop(0)
                self.archived_failure_count += 1
            if len(self.failed_user_turn_ids) >= 5:
                self.state = FailureChainState.EXHAUSTED
            else:
                self.failed_user_turn_ids.append(turn_id)
                self.lifecycle_revision += 1
                if not continuous and len(self.failed_user_turn_ids) >= 5:
                    self.state = FailureChainState.EXHAUSTED
        return self.failed_user_turn_count

    @property
    def failed_user_turn_count(self) -> int:
        return self.archived_failure_count + len(self.failed_user_turn_ids)

    def capture_steps(self, turn: ConversationTurn, result: dict, *, context=None) -> None:
        """Use one authoritative source, in order of fidelity.

        The pre-dispatch checkpoint includes exact receipts, the full suffix
        and assistant-independent operation labels. Single-step failures may
        have no checkpoint. Only those need a projection from the response.
        """
        if turn.step_ledger:
            self.step_ledger = [item.model_copy(deep=True) for item in turn.step_ledger]
            return
        if context is not None and self.step_ledger:
            if context.get("resume"):
                from .fusion_memory import retain_revision
                retain_revision(self, turn)
                return
            if context.get("intent") == "ask":
                return
        metrics = result.get("metrics")
        rows = metrics.get("steps") if isinstance(metrics, dict) else None
        rows = rows or [{"step": 1, "outcome": turn.final_outcome, "execution": result.get("execution")}]
        entries = []
        for index, row in enumerate(rows, 1):
            step = int(row.get("step", index))
            route = row.get("decomposition_kind") or result.get("turn_kind")
            if context is not None and route not in {"robot_task", "scene_edit", "scene_layout", "scene_query"}:
                route = None
            status = {"clarification_required": "clarification", "failed": "rejected"}.get(row.get("outcome"), "not_run")
            if row.get("executed"):
                status = "executed_confirmed"
            if row.get("state") == "completed":
                status = {"scene_updated": "committed", "answered": "answered"}.get(row.get("outcome"), status)
            execution = row.get("execution") or {}
            partial = execution.get("steps", []) if execution.get("effect") == "partial" else []
            entries.append(StepLedgerEntry(
                step_id=f"step-{step}", original_step_index=step, route_hint=route,
                instruction=row.get("instruction") or turn.effective_instruction or turn.raw_user_text,
                status=status, request_ids=[str(row["request_id"])] if row.get("request_id") else [],
                confirmed_effects=[str(c["command_id"]) for c in partial if c.get("status") == "success"],
                receipts=list(result.get("commitReceipts") or [])))
        self.step_ledger = entries


class ConversationMemory(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Literal["1.0"] = "1.0"
    goals: GoalMemory = Field(default_factory=GoalMemory)
    pending_context: list[Pending] = Field(default_factory=list)
    manifest: ManifestState | None = Field(default=None, exclude_if=lambda value: value is None)
    recent_turns: list[ConversationTurn] = Field(default_factory=list)
    active_failure_chain: FailureChain | None = None
    archived_turn_ids: list[str] = Field(default_factory=list)
    max_recent_turns: int = Field(default=5, ge=1, le=100)

    @property
    def unresolved_chain(self) -> FailureChain | None:
        """A closed chain remains in the journal, never owns a future failure.

        An exhausted or blocked chain still guards against unsafe resumption.
        Apply this view both before interpreting input and when saving its result.
        """
        chain = self.active_failure_chain
        if chain and chain.state in {
            FailureChainState.RESOLVED, FailureChainState.CANCELLED, FailureChainState.SUPERSEDED,
        }:
            return None
        return chain

    def upsert_turn(self, turn: ConversationTurn) -> None:
        for index, old in enumerate(self.recent_turns):
            if old.turn_id == turn.turn_id:
                self.recent_turns[index] = turn
                return
        self.recent_turns.append(turn)
        if len(self.recent_turns) > self.max_recent_turns:
            removed = self.recent_turns[:-self.max_recent_turns]
            self.archived_turn_ids.extend(item.turn_id for item in removed)
        self.recent_turns = self.recent_turns[-self.max_recent_turns:]

    def revise_turn(self, turn_id: str, **changes: Any) -> ConversationTurn:
        """Apply late authoritative facts without creating a user turn.

        Gateway/Control callbacks may arrive after the outer task was marked
        unknown.  They revise the existing audit row and never increment a
        failure chain counter.
        """
        for index, old in enumerate(self.recent_turns):
            if old.turn_id != turn_id:
                continue
            updated = old.model_copy(update={**changes,
                                             "finalization_revision": old.finalization_revision + 1,
                                             "finalized_at": datetime.now(timezone.utc).isoformat()})
            self.recent_turns[index] = updated
            return updated
        raise ValueError("conversation_turn_not_found")

    def begin_failure(self, turn: ConversationTurn, *, question: str | None = None, continuous=False,
                      draft: SemanticDraft | None = None, policy: dict[str, Any] | None = None) -> FailureChain:
        chain = self.unresolved_chain
        if chain is None or chain.state == FailureChainState.EXHAUSTED:
            chain = FailureChain(
                chain_id=f"chain-{turn.turn_id}",
                root_failure_turn_id=turn.turn_id,
                root_instruction=turn.raw_user_text,
                policy_snapshot=dict(policy or {}),
                semantic_draft=draft,
            )
            self.active_failure_chain = chain
        chain.latest_question = question
        chain.last_attempt_turn_id = turn.turn_id
        chain.register_failed_turn(turn.turn_id, continuous=continuous)
        turn.context_chain_id = chain.chain_id
        turn.root_failure_turn_id = chain.root_failure_turn_id
        self.upsert_turn(turn)
        return chain
