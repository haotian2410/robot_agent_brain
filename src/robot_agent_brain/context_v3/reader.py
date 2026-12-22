"""One logical C+D call. No routing or scene access in this module."""

from __future__ import annotations

import re
from importlib.resources import files

from jsonschema import Draft202012Validator

from ..models.prompts import prompt_payload
from ..models.qwen_http import QwenProviderError
from ..models.task_decomposition import Clause, source_complete, source_spans
from .contracts import PROTOCOL, Change, Decision, Reference, Snapshot, Step
from .schema import wire

STAGE = "context_decomposition"
_PAGE = """
【分页模式】本页只覆盖 remaining 的开头。current_input 仅供理解上下文。
逐字引用 remaining 开头的第一个独立动作或问题，遇到下一个动作就结束这一条。
本页最多 {limit} 条。后面的动作将在下一页单独处理，不能为了覆盖全文把多个动作合进一条。
例如 remaining 是“先做甲，然后做乙，再做丙”，page_limit 为 1 时，source_text 只写“先做甲”。
"""
_REPAIR = {
    "context_duplicate_role": "每个角色只引用一个授权句柄。不要给同一个对象写多份引用。",
    "context_forward_reference": "仅多步才有 links。step 为本轮使用指代的步骤序号，from_step 必须是它的前序步骤。",
    "context_independent_rewrite": "new_task 不继承前文。若需要补全，请改用有授权的续接意图或澄清。不要假定已提交动作可以改写。",
    "context_negation_dropped": "不得遗漏原句的否定范围或恢复被取消的动作。不能安全确定时请澄清。",
    "context_motion_evidence_lost": "补全后的指令丢失了本轮明确给出的动作。逐字保留本轮动词，不要沿用待办的动作和落点。若动作与对象已明确，使用 new_task，source_text 为完整原话，不改写。Keep the current verb verbatim even if the previous goal used a synonym.",
    "context_literal_provenance": "请保留原句提供的数量、颜色与距离，避免增加没有来源的属性。",
    "context_reference_required": "这一步需要已存在的对象。根据未完成或已完成状态选择续接意图，明确用哪个 references 句柄指向哪个角色，无法确定则澄清。",
}
LOCAL = re.compile(r"step_([1-9]\d*)\.result")
_DISCOURSE = re.compile(
    r"(?:(?:本|这|当前这?)(?:次|轮|回|幅|张|个)?(?:图像?|画面|照片|场景|任务|指令)(?:中|里|上)?[，,\s]*|"
    r"(?:in|for) (?:this|the current) (?:image|scene|photo|task)[,\s]+)?"
    r"(?:改|改为|改成|换为|换成|换作|不对|那就|这次|还是|现在|"
    r"(?:actually|instead|now|this time|on second thought)\b)[，,：:\s]*",
    re.IGNORECASE,
)


def _independent_slice(quote, command):
    """Only a verbatim imperative may supersede a pending goal.

    Ignore an optional separate cancellation of the old goal and terminal
    politeness, never a qualification, prohibition or question.
    """
    from ..semantics.action_language import evidence
    from ..session.fusion_memory import is_cancel

    if not command or not evidence(command):
        return False
    prefix, found, suffix = quote.partition(command)
    if not found or not re.fullmatch(r"\s*吧?[！!。.\s]*", suffix):
        return False
    return (
        not prefix
        or bool(_DISCOURSE.fullmatch(prefix))
        or bool(re.search(r"[，,；;。！!]\s*$", prefix) and is_cancel(prefix.rstrip("，,；;。！! \t\n")))
    )


def _coverage(source, instruction, snapshot):
    """Check protected evidence, never assign quantities to nouns here."""
    if source == instruction:
        return
    from ..semantics.action_language import evidence as cues
    from ..semantics.action_language import prohibited_actions
    from ..semantics.spatial_phrases import requests_original_scene
    from ..session.fusion_memory import is_cancel

    if is_cancel(source):
        raise ValueError("context_action_ambiguous")
    veto = prohibited_actions(source)
    if veto is None or veto - (prohibited_actions(instruction) or set()):
        raise ValueError("context_negation_dropped")
    # The current predicate is evidence, not a field the resolver may
    # replace with a different predicate from an unfinished proposal.
    # Reuse affirmative motion spans, never infer a skill from the verb.
    # Spans containing an operand (e.g. 把...放) change during resolution.
    for token in cues(source).get("R", ()):
        if (
            len(token) == 1 or token.isascii() and token.isalpha()
        ) and token.casefold() not in instruction.casefold():
            raise ValueError("context_motion_evidence_lost")
    if requests_original_scene(instruction) and not (
        requests_original_scene(source)
        or any(requests_original_scene(s.instruction) for s in snapshot.pending)
    ):
        raise ValueError("context_original_not_authorized")
    # IDs, numeric literals and quoted constraints cannot appear out of thin air.
    from ..models.request_schema import explicit_scene_ids

    if set(explicit_scene_ids(instruction)) - set(explicit_scene_ids(source)):
        raise ValueError("context_object_id_not_authorized")
    if re.search(r"\[dialogue_(?:ref|ref_set|exclude)=", instruction):
        raise ValueError("context_reference_not_authorized")
    if not source.strip() or not instruction.strip():
        raise ValueError("context_empty_step")
    from ..contracts.measured_length import quoted_length
    from ..models.literal_evidence import ClauseLiterals
    from ..scene.colors import ColorResolver

    def colors_of(sample):
        # color_choices lists *spellings* for constrained decoding. Compare
        # semantic values, preserving alpha, across language changes.
        return {ColorResolver.resolve(value) for value in sample.colors}

    evidence = ClauseLiterals(source)
    expanded = ClauseLiterals(instruction)
    # Check provenance of literals. The model alone assigns them to nouns.
    history = snapshot.memory
    prior = [r["instruction"] for r in history.get("recent_tasks", []) if r.get("instruction")]
    prior.extend(s.instruction for s in snapshot.pending)
    allowed = [evidence, *(ClauseLiterals(t) for t in prior)]
    counts = {n for sample in allowed for n in sample.pools}
    counts.update(len(p.ids) for p in snapshot.pointers.values())
    numbers = set(expanded.pools)
    colors = colors_of(expanded)
    lengths = {quoted_length(t) for t in expanded.lengths}
    if (
        numbers - counts
        or set(evidence.pools) - numbers
        or colors - set().union(*(colors_of(sample) for sample in allowed))
        or colors_of(evidence) - colors
        or lengths - {quoted_length(t) for sample in allowed for t in sample.lengths}
        or {quoted_length(t) for t in evidence.lengths} - lengths
    ):
        raise ValueError("context_literal_provenance")


def decode_page(snapshot, raw, schema, cursor=0, count=0):
    if not Draft202012Validator(schema).is_valid(raw):
        raise ValueError("context_schema_invalid")
    intent = raw["intent"]
    if intent in {"cancel", "status", "clarify"}:
        question = raw.get("question", "").strip()
        if intent == "clarify" and not question:
            raise ValueError("context_empty_question")
        return Decision(intent=intent, question=question or None), len(snapshot.current)
    if raw.get("change"):
        patch = raw["change"]
        if not patch["quote"].strip() or patch["quote"] != snapshot.current:
            raise ValueError("context_change_evidence_missing")
        if isinstance(patch["value"], list):
            patch = dict(patch, value=tuple(patch["value"]))
        return Decision(intent=intent, change=Change(**patch)), len(snapshot.current)
    rows = raw["steps"]
    local_links = {}
    for role, predecessor in raw.get("via", {}).items():
        if len(rows) != 1 or not 1 <= predecessor <= count:
            raise ValueError("context_forward_reference")
        local_links.setdefault(count + 1, []).append((f"step_{predecessor}.result", role))
    for edge in raw.get("links", []):
        step, predecessor = edge["step"], edge["from_step"]
        if not count < step <= count + len(rows) or predecessor >= step:
            raise ValueError("context_forward_reference")
        local_links.setdefault(step, []).append((f"step_{predecessor}.result", edge["role"]))
    parts = [Clause(instruction=row["source_text"]) for row in rows]
    spans = source_spans(snapshot.current, parts, cursor)
    if not spans or spans[-1][-1] <= cursor:
        raise ValueError("context_decomposition_no_progress")
    steps = []
    for i, (part, row, span) in enumerate(zip(parts, rows, spans), count + 1):
        quote = part.instruction
        if i == 1 and snapshot.pointers:
            # A newly supplied predicate does not make the old operand
            # independent. Reject the ungroundable wire decision before
            # routing, with one opportunity to supply an authorized handle.
            from ..session.dialogue_state import DialogueState
            from .authority import _IDENTITY_REFERENCE

            if (
                (
                    intent in {"new_task", "follow_up", "append"}
                    or snapshot.pending
                    and snapshot.pending[0].roles
                )
                and not row.get("references")
                and (
                    DialogueState.PRONOUN_SINGULAR.search(quote)
                    or DialogueState.PRONOUN_PLURAL.search(quote)
                    or _IDENTITY_REFERENCE.search(quote)
                )
            ):
                raise ValueError("context_reference_required")
        completed = row.get("instruction", quote).strip()
        # Only discourse framing may be omitted. In particular a model
        # cannot drop a negation, attribute or object, or edit the verb.
        if intent == "new_task" and completed != quote and not _independent_slice(quote, completed):
            raise ValueError("context_independent_rewrite")
        # The independent case above already preserves the entire literal
        # imperative. A separate cancellation is not a verb of that command.
        if intent != "new_task":
            _coverage(quote, completed, snapshot)
        links = []
        for handle, role in [*row.get("references", {}).items(), *local_links.get(i, [])]:
            ref = Reference(role=role, ref=handle)
            prior = LOCAL.fullmatch(ref.ref)
            if prior:
                if int(prior[1]) >= i:
                    raise ValueError("context_forward_reference")
            elif ref.ref not in snapshot.pointers or intent == "new_task":
                raise ValueError("context_reference_not_authorized")
            if any(a.role == ref.role or a.ref == ref.ref for a in links):
                raise ValueError("context_duplicate_role")
            links.append(ref)
        steps.append(
            Step(
                step=i,
                source_text=quote,
                source_span=span,
                instruction=completed,
                references=tuple(links),
                inherited_from=(
                    "pending.1"
                    if i == 1 and snapshot.pending and intent in {"continue", "revise"}
                    else None
                ),
            )
        )
    return Decision(
        intent=intent, steps=tuple(steps), replace_scope=raw.get("replace_scope", "first")
    ), spans[-1][-1]


def read(provider, snapshot: Snapshot) -> Decision:
    """Accumulate validated, non-overlapping pages before any downstream work."""
    provider.last_decomposition_pages = pages = []
    templates = files("robot_agent_brain.models.prompt_templates")
    prompt = templates.joinpath("context_decomposition_v1.txt").read_text(encoding="utf-8").strip()
    if snapshot.pending and snapshot.memory.get("task_status") == "planned_only":
        # This is an unexecuted proposal. Applied moves, observations and
        # interrupted edits must never be rewritten as though still pending.
        prompt += "\n" + templates.joinpath("context_proposal_v1.txt").read_text(encoding="utf-8").strip()
    budget = provider.planner_max_completion_tokens
    cursor, limit, lock = 0, None, None
    scope = None
    accepted = []
    correction = None
    while True:
        payload = {"protocol": PROTOCOL, "memory": snapshot.memory}
        if snapshot.patches:
            payload["available_changes"] = {
                k: v.get("enum", v["type"]) for k, v in snapshot.patches.items()
            }
        if cursor or limit is not None:
            payload.update(
                remaining=snapshot.current[cursor:],
                covered_to=cursor,
                page_limit=limit,
                intent=lock,
                confirmed_steps=[{"step": s.step, "source_text": s.source_text} for s in accepted],
            )
        if correction:
            payload["correction"] = correction
        # Prior facts and field choices are context. Leave the current
        # user's words closest to generation, especially on long histories.
        payload["current_input"] = snapshot.current
        schema = wire(
            snapshot,
            locked=lock,
            limit=limit,
            covered=len(accepted),
            needs_reference=not accepted and correction == _REPAIR["context_reference_required"],
            verbatim_new=correction == _REPAIR["context_independent_rewrite"],
        )
        attempt = {"covered_from": cursor, "page_limit": limit}
        pages.append(attempt)
        offset = len(provider.calls)
        try:
            page_prompt = prompt + _PAGE.format(limit=limit) if limit is not None else prompt
            if limit == 1 and accepted:
                page_prompt += (
                    "本页步骤序号已固定。仅原文有未明示对象的指代时，用 via 将角色映射到前序步骤编号。"
                    '例如“给它改色”可用 "via":{"target":1}。新提到的对象或明确命名的对象省略 via。'
                )
            covered = len(accepted)
            decision, end = provider._call(
                STAGE,
                page_prompt,
                prompt_payload(payload),
                schema,
                lambda raw, rules=schema, pos=cursor, n=covered: decode_page(snapshot, raw, rules, pos, n),
                max_completion_tokens=budget,
                response_format="json_schema",
                retry_index=0 if not correction else 1,
                retry_reason=correction,
            )
        except QwenProviderError as exc:
            if exc.code == "model_output_truncated" or "model_output_truncated" in str(exc):
                if limit == 1:
                    raise QwenProviderError(
                        "context_decomposition_output_truncated",
                        code="context_decomposition_output_truncated",
                    ) from exc
                limit = max(1, limit // 2 if limit else budget // 90)
                correction = "只返回本页完整步骤，未覆盖部分下一页继续。"
                continue
            if isinstance(exc.__cause__, ValueError) or exc.code == "model_output_not_json":
                if not correction:
                    correction = _REPAIR.get(
                        str(exc.__cause__),
                        (
                            "从未覆盖片段开始。第一步 source_text 必须包含句首语气、取消、"
                            "修正词，不得省略。原文须逐字覆盖。"
                        ),
                    )
                    if "withdraw_last" in snapshot.patches:
                        correction += (
                            "若只否定了末项，直接用 revise + change，field 为 withdraw_last，值选可用项。"
                            "无需重写历史子句。若取消全部用 cancel，含义不清则 clarify。"
                        )
                    elif str(exc.__cause__) == "context_literal_provenance" and snapshot.patches.keys() & {
                        "step_order",
                        "order",
                    }:
                        correction += "若数字指待办个数且只要求换序，直接用 change 给出所有原序号的新排列，不重写待办。"
                    continue
                raise QwenProviderError(
                    "context_decomposition_invalid", code="context_decomposition_invalid"
                ) from exc
            raise
        finally:
            if len(provider.calls) > offset:
                attempt.update(call=dict(provider.calls[-1]), response=provider.last_raw_text.get(STAGE))
        if lock and lock != decision.intent:
            raise ValueError("context_decomposition_intent_drift")
        if scope is None:
            scope = decision.replace_scope
        lock, cursor = decision.intent, end
        attempt.update(
            covered_to=end,
            intent=lock,
            steps=[s.model_dump(mode="json", exclude_none=True) for s in decision.steps],
        )
        accepted.extend(decision.steps)
        if source_complete(snapshot.current, cursor):
            return decision.model_copy(update={"steps": tuple(accepted), "replace_scope": scope})
        correction = None
