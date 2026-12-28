from __future__ import annotations

import re
from dataclasses import dataclass

from robot_agent_brain.context_v3 import manifest_safety
from robot_agent_brain.context_v3.manifest import entry, protocol, reader
from robot_agent_brain.models.prompts import prompt_payload
from robot_agent_brain.models.qwen_http import QwenProviderError
from robot_agent_brain.models.task_decomposition import nominal_fragment
from robot_agent_brain.semantics.noun_index import named_assets, term_spans

from .edit_fields import courtesy
from .geometry import CURRENT

# One positive authorization vocabulary, shared by schema, decoder and
# retained-step validator. Additional forms apply solely to no-effect retries.
_RESUME = manifest_safety._RESUME
_RETRY = re.compile(
    _RESUME.pattern + r"|重试|再试|接着做|\b(?:retry|try again)\b", _RESUME.flags
)


def authorize_retry(view):
    try:
        manifest_safety.check_reuse(
            quote=view.current,
            previous=view.pending[0].instruction,
            permutation=False,
            resume_pattern=_RETRY,
        )
    except ValueError:
        return False
    return True


@dataclass(frozen=True)
class Scope:
    phase: str
    dormant: str | None = None
    contrast: bool = False


def classify(view, history, *, contrast=False):
    """Look at receipts for this goal only. A UI question by itself is not a slot."""

    def state(name, key=None):
        return Scope(name, key, contrast and bool(view.pointers) and not view.fresh)

    if view.blocked:
        return state("blocked")
    if view.fresh:
        return state("independent")
    if (
        view.candidates
        or view.state.unresolved
        or any(p.unresolved for p in view.pending)
    ):
        return state("awaiting_answer")
    if not view.pending or view.state.state == "planned_only":
        return state(view.state.state)
    goal = view.state.goal_id
    if any(r.completed for r in view.state.revisions if r.goal_id == goal):
        return state("partially_completed")
    if len(view.pending) != 1:
        return state("unfinished")
    (alias,) = view.by_alias
    (p,) = view.pending
    if (
        not p.origin
        or p.origin.migration
        or p.canonical
        or p.grants
        or p.roles
        or p.bindings
        or p.conditions
        or p.depends_on
        or p.origin.groups
        or view.confirmable
    ):
        return state("unfinished")
    # First-session initialization can publish the imported scene. Check the
    # step's before/after digests and receipts, not just the outer publication.
    for turn in reversed(history):
        relevant = [
            f for f in turn.context_facts if f.record and f.record.goal_id == goal
        ]
        if not relevant:
            continue
        if len(relevant) != 1:
            break
        (fact,) = relevant
        r = fact.record
        effect = turn.effect_evidence
        if (
            r.step_uid == p.key
            and turn.final_outcome == fact.outcome == "failed"
            and not turn.executed
            and effect.execution_effect == "not_started"
            and effect.publication_state in ("published", "none")
            and effect.scene_effect in ("none_confirmed", "committed")
            and not effect.control_run_id
            and not effect.transaction_id
            and not (
                r.affected_ids
                or r.removed_ids
                or r.receipts
                or r.operation_ids
                or r.command_ids
                or r.confirmed
                or r.proposed
                or r.groups
            )
            and r.before_digest
            and r.before_digest == r.scene_digest
        ):
            return state("failed_without_plan", alias)
        break
    return state("unfinished")


SCOPE_RULES = """
先独立判断本轮目标是否沿用旧动作，再判断每个对象是否沿用旧实例。动作完整且独立时用 new_task，哪怕新旧动作属于同一领域。用户明确接续旧任务、回答待选项才沿用任务。新动作仅借用对象时用 follow_up。已提交动作禁止重放。只按授权表引用，不给用户展示内部句柄。
新步骤从 n1 连续编号，quote 逐字覆盖本轮子句，有指代或省略时可用 instruction 补全动宾短语。refs 只列需要回指的角色。搬运源用 source，落点用 destination，单目标动作和查询主体用 target，位置参照物用 reference，集合用 members。第 K 步的结果可用 nK.focus、nK.destination 或 nK.created_set。after 仅表示不可缺的前置结果，先后词不自动产生引用。每个明确给出的新条件独立生效。
"""
FOCUS_RULES = """
previous_focus 表示上次操作的主体。位置参照物、支撑面和落点只在明确回指相应角色时使用，不是主体的备选项。普通代词优先沿用最近匹配的主体。只省略源就只引用源，只省略落点就只引用落点。已经失效的引用不能使用。
选择同类中不同的实例是负向引用，即使再次写出了类别名也要排除原实例。单一新动作选另一件用 intent=other，选其余集合用 remaining，base 引用被排除的主体，instruction 用本轮语言补全同类名称、单复数和动作，不带旧实例的颜色和位置。主体未点名时优先使用 previous_focus。下游负责按当前场景检查剩余数量，不为现场数量追问。若同时有其他回指或多步，使用 follow_up 和 refs.exclude，不能正选同一主体。新增同类实例无需排除。
"""
DORMANT_RULES = """
last_failure 是未形成有效方案的历史，不能默认继续、追加或修改它。完整新动作独立处理，不复制历史动作。本轮仅明确要求原样重试才用 retry。仅明确更正上次动作的一个对象名称，且未指定新动作时，才用 replace_argument，old_name 和 name 分别逐字引用旧名和本轮的新名。不确定要继续哪项时用 clarify。
"""


def unique_name(text, catalog):
    # Reuse OLS whole spans. Unknown text cannot address an untyped old action.
    spans = term_spans(text, named_assets(text, catalog))
    return spans[0][0] if len(spans) == 1 else None


def contract(view, scope, catalog=None):
    payload = reader._instructions(view)
    memory = payload["memory"]
    schema = protocol.wire(view, typed_progress=True)
    options = schema["anyOf"]
    prompt = reader._prompt(view)
    editable = memory.get("pending")
    roles = [h for h in view.pointers if h not in view.candidates]
    if scope.dormant:
        # No generic pending-edit grammar and no implicit "keep pN" operation.
        payload = {
            k: v
            for k, v in payload.items()
            if k in {"protocol", "memory", "held_role_rule", "answer_scope"}
        }
        memory.pop("pending_question", None)
        (item,) = memory.pop("pending")
        memory["last_failure"] = {
            "instruction": item["instruction"],
            "resumable": "explicit_only",
        }
        memory["goal_state"] = scope.phase
        options[:] = [
            o
            for o in options
            if not set(o["properties"]["intent"]["enum"])
            & {"update", "confirm", "clarify"}
        ]

        def alternative(kind, **fields):
            opts = dict(intent=protocol.choice([kind]), **fields)
            options.append(protocol.closed(opts, tuple(opts)))

        alternative("clarify", question=protocol.PLAIN)
        if authorize_retry(view):
            alternative("retry")
        (failed,) = view.pending
        if failed.route == "scene_edit" and not failed.clauses and catalog:
            old = unique_name(failed.instruction, catalog)
            new = unique_name(view.current, catalog)
            if old and new and new != old:
                alternative(
                    "replace_argument",
                    role=protocol.choice(["target"]),
                    old_name=protocol.choice([old]),
                    name=protocol.choice([new]),
                )
    if roles or scope.dormant:
        # Use the common goal/split rules. The reference grammar here replaces
        # the old "only if the noun is missing" rule and its conflicting hints.
        from importlib.resources import files

        root = files("robot_agent_brain.models.prompt_templates")
        common = (
            root.joinpath("context_decomposition_v2.txt")
            .read_text(encoding="utf-8")
            .strip()
        )
        split_rules, sep, _ = common.partition("\nrefs ")
        if not sep or not prompt.startswith(common):
            raise RuntimeError("cd_template_changed")
        tail = prompt[len(common) :]
        hist = (
            root.joinpath("context_decomposition_v2_history.txt")
            .read_text(encoding="utf-8")
            .strip()
        )
        # Retain the pending edit contract and additional guards for real waiting tasks.
        prompt = split_rules + SCOPE_RULES
        if roles:
            prompt += FOCUS_RULES
            prompt += """
confirmed_hands 仅表示已确认的持物。动作省略来源且已有唯一匹配持物时用 follow_up，refs.source 指向持物，instruction 补全名称。不得把持物手当成用户指定的手臂。已提交动作只改位移距离，若总量和新增量不明则澄清。仅补数量时如新增和重复修改都合理，先询问用户。
"""
            for kind in ("other", "remaining"):
                options.append(
                    protocol.closed(
                        {
                            "intent": protocol.choice([kind]),
                            "base": protocol.choice(roles),
                            "instruction": protocol.PLAIN,
                        },
                        ("intent", "base", "instruction"),
                    )
                )
            if scope.contrast:
                payload["reference_evidence"] = (
                    "本轮已有对比选择修饰。区分选择同类另一件、选择其余集合和新建实例。"
                )
        if scope.dormant:
            prompt += DORMANT_RULES
            prompt += "若未提供 replace_argument，省略动作的对象更正必须澄清，不能自行补回旧动作。"
        else:
            prompt += tail.replace(hist, "")
        if roles and memory.get("previous_focus") in roles:
            memory["subject"] = {
                "handle": memory["previous_focus"],
                "members": memory["references"][memory["previous_focus"]]["members"],
            }
    if editable and not scope.dormant:
        payload["task_scope"] = scope.phase
    # The extra answer hints compete with result roles in imperative turns.
    # They do not grant a query or a mutation. Keep the full route and wire
    # protocol available even when the optional hint is not projected.
    if "Q" not in manifest_safety.evidence(view.current) and not any(
        c in view.current for c in "?？"
    ):
        payload.pop("answer_scope", None)
    if "answer_scope" in payload:
        rules = payload["answer_scope"]
        rules["task_progress"] = rules.pop("status")
    payload["current_input"] = view.current
    return prompt, payload, schema


def adapt(view, scope, raw, schema):
    """Lossless wire conversion. Do not choose operands or infer an action."""
    protocol.validate(raw, schema)
    kind = raw["intent"]
    if kind in ("other", "remaining"):
        return {
            "intent": "follow_up",
            "steps": [
                {
                    "id": "n1",
                    "quote": view.current,
                    "instruction": raw["instruction"],
                    "refs": {"exclude": raw["base"]},
                }
            ],
        }
    if scope.dormant:
        if kind == "retry":
            return {
                "intent": "update",
                "quote": view.current,
                "steps": [{"id": scope.dormant}],
            }
        if kind == "replace_argument":
            before, after = raw["old_name"], raw["name"]
            p = view.by_alias[scope.dormant]
            if (
                before == after
                or p.instruction.count(before) != 1
                or after not in view.current
                or not before.strip()
                or not after.strip()
            ):
                raise ValueError("context_field_evidence_missing")
            return {
                "intent": "update",
                "steps": [
                    {
                        "id": scope.dormant,
                        "quote": view.current,
                        "edit": {raw["role"]: {"name": after}},
                    }
                ],
            }
    return raw


def repair_citation(view, value, audit):
    """Restore the request frame, never an omitted operand. Only on literal
    single clauses. Both U and the authority check still see the whole text.
    """
    if (
        value.get("intent") != "new_task"
        or set(value) != {"intent", "steps"}
        or len(value["steps"]) != 1
    ):
        return value
    (item,) = value["steps"]
    if set(item) != {"id", "quote"} or item["id"] != "n1":
        return value
    cited = item["quote"]
    if not cited.strip() or cited == view.current or view.current.count(cited) != 1:
        return value
    left, _, right = view.current.partition(cited)
    frame = " \t\r\n,，。.!！"

    def literal_gap(fragment):
        bare = fragment.strip(frame)
        return not bare or not courtesy(bare).strip(frame)

    if not (literal_gap(left) and literal_gap(right)):
        return value
    audit["local_repair"] = "citation_frame"
    audit["original_quote"] = cited
    return {"intent": "new_task", "steps": [{"id": "n1", "quote": view.current}]}


def _typed_references(value, audit):
    """Discard redundant paraphrases containing handles already in refs.

    Only a complete, action-bearing quotation can replace a paraphrase.
    The original text and typed dependencies still go through the entire
    manifest validator. Never repair a missing or ungranted reference.
    """
    if value.get("intent") != "new_task":
        return value
    from ..context_v3.manifest.diff import instruction_handles

    prior = set()
    steps = []
    for item in value.get("steps", []):
        text = item.get("quote", "")
        embedded = {
            h for h in instruction_handles(item.get("instruction", "")) if h not in text
        }
        handles = {
            r for r in item.get("refs", {}).values() if r.partition(".")[0] in prior
        }
        grants = handles | {r.partition(".")[0] for r in handles}
        if embedded and embedded <= grants and manifest_safety.evidence(text):
            item = {k: v for k, v in item.items() if k != "instruction"}
            audit.setdefault("quoted_steps", []).append(item["id"])
        steps.append(item)
        prior.add(item["id"])
    return {**value, "steps": steps}


def single(provider, view, *, history, revisions, catalog):
    ledger = CURRENT.get()
    scope = classify(view, history, contrast=bool(ledger and ledger.others))
    from ..semantic_context import ACTIVE
    from . import choices, inheritance, projection

    frame = ACTIVE.get()
    prompt, payload, schema = projection.enrich(
        inheritance.contract, view, scope, catalog
    )
    if frame.choice:
        prompt += "\n" + choices.NOTE
    page = {"covered_from": 0, "page_limit": None, "snapshot": view.stamp}
    provider.last_decomposition_pages = [page]
    audit = {
        "version": "V4.11",
        "lifecycle": scope.phase,
        "has_contrast": scope.contrast,
    }
    if ledger is not None:
        ledger.trace["context47"] = audit

    def parse(raw):
        value = _typed_references(inheritance.adapt(view, scope, raw, schema), audit)
        audit["decision"] = raw["intent"]
        if raw["intent"] == "replace_argument":
            revisions[view.by_alias[scope.dormant].key] = (raw["old_name"], raw["name"])
        standard = protocol.wire(view, typed_progress=True)
        if raw["intent"] == "retry":
            revisions[view.by_alias[scope.dormant].key] = None
            frame.retry_grant = True
        try:
            plan, end, done = reader._parse(view, value, standard, None, 0, 0)
        except ValueError as error:
            if str(error) != "context_source_incomplete":
                raise
            fixed = repair_citation(view, value, audit)
            if fixed is value:
                raise
            plan, end, done = reader._parse(view, fixed, standard, None, 0, 0)
        if not done:
            raise ValueError("context_source_incomplete")
        standalone = reader._standalone_clause(view, plan)
        whole = reader._coordinated_clause(view, standalone, catalog)
        if (
            whole is standalone
            and whole.intent == "new_task"
            and any(nominal_fragment(s.instruction, catalog) for s in whole.steps[1:])
        ):
            raise ValueError("context_detached_argument")
        if plan != whole:
            audit["local_repair"] = (
                "standalone" if standalone != plan else "coordinated"
            )
            page["source_steps"] = plan.model_dump()["steps"]
        page.update(
            covered_to=end,
            intent=whole.intent,
            steps=whole.model_dump().get("steps", []),
        )
        choices.verify_decision(whole, frame)
        return whole

    if frame.display_choice is not None:
        audit["input"] = "displayed_candidate_id"
        return parse(frame.display_choice)
    start = len(provider.calls)
    try:
        return provider._call(
            reader.STAGE,
            prompt,
            prompt_payload(payload),
            schema,
            parse,
            max_completion_tokens=provider.planner_max_completion_tokens,
            response_format="json_schema",
        )
    except QwenProviderError as exc:
        page["failure"] = exc.code
        if isinstance(exc.__cause__, ValueError):
            why = str(exc.__cause__).splitlines()[0]
            code = why if why.startswith("context_") else "context_schema_invalid"
            raise ValueError(code) from exc  # noqa: TRY004 - the existing reader exposes invalid protocol values
        raise
    finally:
        page["calls"] = [dict(c) for c in provider.calls[start:]]
        audit["calls"] = len(page["calls"])


def compile_revision(view, manifest, *, revisions):
    program = entry.compile_plan(view, manifest)
    for p in program.actions:
        if revisions.get(p.key):
            # Supply U with the corrected literal operand. Keep the prior raw
            # instruction, authority and change evidence in the original ledger.
            before, after = revisions[p.key]
            if p.canonical or p.instruction.count(before) != 1 or p.clauses:
                raise ValueError("context_change_evidence_missing")
            p.instruction = p.instruction.replace(before, after, 1)
    return program


def check_scope(row, hook):
    """A singular contrast cannot expand into a set of mutations."""
    if not row["commits"]:
        return None
    mode = hook.trace.get("context47", {}).get("decision")
    if mode not in ("other", "remaining"):
        return None

    def members(scene):
        return {o["object_id_in_scene"]: o for o in scene["objects"]}

    old, new = members(row["before"]), members(row["after"])
    diff = {k for k in old if old[k] != new.get(k)}
    if new.keys() - old.keys() or (mode == "other" and len(diff) != 1):
        hook.trace["blocked_by_evidence"] = "complement_scope"
        denial = hook.denial()
        denial["error"] = {
            "code": "context_exclusion_conflict",
            "message": denial.get("reply", ""),
        }
        return denial
    return None
