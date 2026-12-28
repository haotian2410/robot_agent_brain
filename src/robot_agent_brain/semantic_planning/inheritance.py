"""Project completed edit roles onto a new C+D proposal.

A C+D choice is a *proposal*. A published receipt and a current literal bound
its maximum effect. Only complete, singular result edits skip U. Every other
domain stays with the previous compiler, including all destructive checks.
"""

from __future__ import annotations

import json
import re
from copy import copy
from dataclasses import dataclass

from robot_agent_brain.context_v3 import manifest_safety as safety
from robot_agent_brain.context_v3 import selection_evidence
from robot_agent_brain.context_v3.manifest import entry, protocol
from robot_agent_brain.contracts.turn import BrainTurn, SceneEditPlan
from robot_agent_brain.models.fusion_domains import is_color_change
from robot_agent_brain.models.fusion_roles import may_change_members
from robot_agent_brain.scene.component_access import SceneIndex
from robot_agent_brain.session.dialogue_state import DialogueState

from ..semantic_context import ACTIVE
from . import revision as old
from .binding import Fence, objects
from .edit_arguments import NEW_OBJECT
from .edit_fields import PREDICATES, Abstain, hex_of
from .edits import AwaitSelection
from .geometry import CURRENT
from .parser import Token
from .references import Member, project
from .words import Role, key

_BASE_CONTRACT = old.contract
_BASE_ADAPT = old.adapt
_BASE_VERIFY = entry._base_verification
_BASE_CHECK = old.check_scope
COLOR = "update_properties"
REMOVE = "remove"


@dataclass(frozen=True)
class Edit:
    role: str
    member: Member | None
    operation: str
    color: str | None
    name: str = ""
    question: BrainTurn | None = None


def literal_predicates(ledger, ctx):
    """Offer verifiable verb spans. Do not decide what action a verb denotes."""
    if len(ledger.nouns) != 1 or len(ledger.colors) not in (1, 2):
        return []
    tokens = ledger.trace.get("ud", {}).get("tokens")
    if tokens is None:
        # Pending work bypasses the fast router, so there may be no UD parse.
        try:
            tokens = [vars(t) for t in ctx.engine.parser.parse(ledger.phrase)]
        except Abstain:
            return []
    text = ledger.source.strip()
    if len(text) != len(ledger.phrase):
        return []
    verbs = [
        text[t["start"] : t["end"]]
        for t in tokens
        if t["pos"] == "VERB"
        and t["dep"] in {"root", "conj", "xcomp"}
        and ledger.gaps[t["start"] : t["end"]].strip()
    ]
    return verbs if len(verbs) == 1 else []


def revise_menu(options, ledger, ctx):
    # A target-only delta cannot encode a new value or spatial constraint.
    # Retarget compilation already rejects these. Never offer an invalid wire
    # shape to the model only to reject it after inference.
    if ctx.details.get("pending_edit") and (
        ledger.colors or ledger.metrics.metric.point or ledger.metrics.metric.length
    ):
        old.prune(options, "change_target")
        return True
    return False


def permitted_roles(ctx, ledger):
    """Share U's membership grant with C+D. A grant never selects an action."""
    roles = tuple(ctx.roles)
    if "same_subject" not in roles and "other_member" not in roles:
        return roles
    if not may_change_members(ledger.gaps):
        return tuple(r for r in roles if r != "other_member")
    if DialogueState.PRONOUN_SINGULAR.search(ledger.gaps):
        return ()
    return tuple(r for r in roles if r == "other_member")


def result_form(ctx, ledger):
    """Limit the short wire format to edits that fit it without dropping fields.

    A protected participant needs the full reference grammar, including
    positive and negative operands. A motion not proven to be relative can
    be a second action. Neither can be represented in a single result slot.
    """
    if not ledger.colors:
        if (
            safety._VETO_WORD.search(ledger.source)
            or safety._SHORT_VETO.search(ledger.source)
            or safety._allowed(ledger.source) != {REMOVE}
        ):
            return None
        return "remove_result"
    if len(ledger.colors) != 1:
        return None
    if motion_conflict(ledger, "same_subject", ctx.details.get("producer_operation")):
        return None
    return "color_result"


def contract(view, scope, catalog=None):
    prompt, data, schema = _BASE_CONTRACT(view, scope, catalog)
    ctx, ledger = ACTIVE.get(), CURRENT.get()
    if not ctx or not ctx.enabled or not ledger or view.blocked or view.state.blocked:
        return prompt, data, schema
    ctx.roles = project(ctx, view)
    opts = schema["anyOf"]
    if revise_menu(schema, ledger, ctx):
        # Keep the model's instructions consistent with the narrowed schema.
        # No retarget action is legal when the user supplies fresh values.
        prompt = """
按 current_input 识别本轮意图，输出符合协议的 JSON。unfulfilled_edit 只记录上次未提交的操作，不是本轮要编辑的对象。
本轮带有新的属性值或空间条件，不能仅替换旧目标。本轮有明确对象和操作就选 new_task。物体名加更改动词和颜色值是完整的改色指令。按目标顺序输出 steps，从 n1 开始，quote 逐字覆盖本轮全部原文和标点。
只有明确重试完全相同的失败请求才用 retry_lookup。询问原任务进度用 task_progress。仅当缺失必要语义且无法独立成句时才用 clarify 提问。
"""
        prompt += (
            "仅放弃未完成的任务用 "
            + ("withdraw_pending" if ctx.details.get("withdrawable") else "cancel")
            + "。\n"
        )

    colors = list(dict.fromkeys(c.key for c in ledger.colors))
    # Never turn a missing grant into a positive selection by constraining
    # the decoder to the previous subject. Let it propose, then abstain.
    grants = permitted_roles(ctx, ledger)
    available = grants if grants == ("other_member",) else tuple(ctx.roles)
    if available and (form := result_form(ctx, ledger)):
        fields = {"role": protocol.choice(available)}
        if form == "color_result":
            fields["color"] = protocol.choice(colors)
        operations = [old.variant(form, **fields)]
        data["result_roles"] = {label: entry.kind for label, entry in ctx.roles.items()}
        data["last_editable_property"] = ctx.details.get("revisable_field")
        if "other_member" in ctx.roles and ctx.roles["other_member"].candidates:
            data["selection_required"] = {
                "role": "other_member",
                "remaining_count": len(ctx.roles["other_member"].candidates),
                "rule": (
                    f"若只要求对刚才主体以外的另一件改色或删除，用 {form} 和 other_member，"
                    "保留本次动作。排除旧主体后还有多件，由绑定阶段询问选择，不能回指旧主体。"
                ),
            }
        elif "other_member" in ctx.roles:
            data["verified_distinct_members"] = ["same_subject", "other_member"]
            if available == ("other_member",):
                data["binding_constraint"] = (
                    "已核验同组有两个不同实例。排除旧主体后只剩一件。"
                    f"若本轮仅要求改动这一成员，必须选择 intent={form}，role=other_member。"
                    "不要用 follow_up 将整个集合或旧主体作为改动对象。其他动作和现场问题如需表达排除，"
                    "用 refs.exclude 指向被排除的旧主体，不能同时正选目标。"
                )
        opts[:0] = operations
        # This replaces the historical reference prompt. In particular,
        # do not offer three different grammars for a singleton complement.
        old.prune(schema, "other", "remaining")
        data.pop("reference_evidence", None)
        # The previous edit supplies role candidates, never the answer to a
        # scene question. Keep the shared scope contract in this short prompt.
        needs_choice = "selection_required" in data
        grant_rule = "只使用获准的角色" if needs_choice else "每项是有证据的唯一实例"
        complement = "待选择" if needs_choice else "仅剩"
        prompt = f"""
你负责理解当前请求并按顺序拆分。只返回协议 JSON。result_roles 来自上一笔已提交的编辑，{grant_rule}。操作已完成，不重放旧步骤。
先判断本句是否只要求对这些角色之一改色或删除。若是，必须直接选择 color_result（color 填本轮要求的新颜色）或 remove_result（仅限本轮明确删除），无需 steps。该决策覆盖整句，优先于其他意图。
- same_subject 指刚操作的同一主体。last_editable_property 为 color 时，用户改口只要求另一种颜色，也用 color_result。
- other_member 指在同类中排除刚操作的主体后{complement}的一件。即使省略动作、重复物名或没说名字，也按是否排除原主体来选角色。
- newly_created 是上次新增的实例，original_reference 是之前已有的参照物。依据用户指定的新旧角色选取，不推测其他实例。
这些意图不适用于问题、否定操作、新增、多个动作、其他对象或附带未表达条件。
其他请求：独立任务用 new_task，仅借用历史对象的其他动作或现场问题用 follow_up 加 refs。每个步骤从 n1 连续编号，quote 逐字覆盖全文，instruction 可补充省略，refs 只引用有证据的历史角色，不能把代号写入指令。取消用 cancel，问任务进度用 task_progress，不确定用 clarify 向用户询问。
"""
        if "answer_scope" in data:
            prompt += "现场问题要生成查询步骤。进度仅指执行状态。问题中提到的属性值不授权改动。"
    # When the original clause has an unrecognised verb let C+D supply its
    # actual span. A colour alone or a guessed entity cannot grant an action.
    if (
        colors
        and ledger.nouns
        and not safety.evidence(view.current)
        and not view.candidates
        and (predicates := literal_predicates(ledger, ctx))
    ):
        # A bare new_task would throw away the only piece of evidence that
        # permits a write. Ask for the explicit verb, or a non-writing answer.
        old.prune(schema, "new_task")
        opts.insert(
            0,
            old.variant(
                "named_color",
                predicate=protocol.choice(predicates),
                name=protocol.choice(
                    [ledger.source.strip()[ledger.nouns[0].start : ledger.nouns[0].end]]
                ),
                color=protocol.choice(colors),
            ),
        )
        prompt += """
本轮无通用动作授权。独立改色命令（含口语、动词变形）必须用 named_color，不能只给 new_task。没有改色意图时不要借用改色权限，无法表达时用 clarify。predicate 只摘取本句中要求改色的动词原文，name 逐字摘取现有目标的名称，不带颜色，color 是所要求的新颜色。筛选条件由完整原文传给编辑理解。陈述现状、仅描述名词、补充、查询和复合命令不能使用它。
"""
    return prompt, data, schema


def check_limits(text, *, preference=False):
    """Retain shared prohibitions. A preference marker can also mark a question."""
    signals = safety.evidence(text)
    if (
        not text.strip()
        or safety.is_cancel(text)
        or safety._NEGATIVE_SCOPE.search(text)
        or safety._SHORT_VETO.search(text)
        or safety._NO_EDIT.search(text)
        or safety._UNDO.search(text)
        or safety._vetoes(text)
        or safety._PAUSE.search(text)
        or safety._protects_plan(text)
        or safety.requests_original_scene(text)
        or set(signals) & {"R", "L"}
        or any(c in text for c in "?？")
        or selection_evidence._GROUP.search(text)
        or safety.explicit_count_limits(text) - {1}
        or (
            "Q" in signals
            and not (
                preference
                and signals["Q"] == ["还是"]
                and text.count("还是") == 1
                and not any(x in text for x in ("吗", "么", "呢", "或者"))
            )
        )
    ):
        raise ValueError("context_action_ambiguous")


def motion_conflict(ledger, role, producer):
    """A relative clause about the last movement is not a second motion."""
    tokens = ledger.trace.get("ud", {}).get("tokens", ())
    return any(
        not (
            producer in {"move_relative", "translate"}
            and role == "same_subject"
            and any(
                t["dep"].split(":")[0] == "acl"
                and t["start"] <= verb.start() < verb.end() <= t["end"]
                for t in tokens
            )
        )
        for verb in PREDICATES["move"].finditer(ledger.gaps)
    )


def _requested_value(ctx, role, ledger):
    """An explicit value request for the one remaining member of the last edit."""
    if (
        role != "other_member"
        or ctx.details.get("revisable_field") != "color"
        or len(ctx.details.get("scope_set", {}).get("remaining", ())) != 1
        or len(ledger.colors) != 1
        or selection_evidence._VETO.search(ledger.gaps)
    ):
        return False
    value = ledger.colors[0]
    before, after = ledger.gaps[: value.start], ledger.gaps[value.end :]
    # A statement of fact or a question cannot authorize a change of state.
    return bool(
        re.search(r"(?<![不没必需])(?:想要|要|希望是|\bshould be)\s*$", before)
        and re.fullmatch(r"(?:的|吧)?[\s。.!！]*", after)
    )


def choose(ctx, view, raw):
    ledger = CURRENT.get()
    if not ledger or ledger.source != view.current:
        raise ValueError("context_snapshot_changed")
    role = raw["role"]
    member = ctx.roles[role]
    op = REMOVE if raw["intent"] == "remove_result" else COLOR
    check_limits(
        view.current,
        preference=op == COLOR and ctx.details.get("revisable_field") == "color",
    )
    if (
        ledger.metrics.metric.length
        or ledger.metrics.metric.point
        or ledger.empty
        or ledger.exclusions
        or ledger.metrics.issue
        or role not in permitted_roles(ctx, ledger)
        or selection_evidence._HALF.search(ledger.gaps)
        or any(word in ledger.gaps for word in selection_evidence._CORNERS)
        or len(ledger.nouns) > 1
        or any(
            member.asset not in {m.metadata_ref for m in ledger.names.options(n.key)}
            for n in ledger.nouns
        )
    ):
        raise ValueError("context_reference_conflict")
    # A singular result cannot carry a new selection predicate. Reuse the
    # same directional and contrast evidence as the general reference binder.
    if any(
        pattern.search(ledger.gaps) for pattern in selection_evidence._AXIS.values()
    ) or any(
        selection_evidence.selection_attested(ledger.gaps, rank)
        for rank in selection_evidence._OTHER_RANKS
    ):
        raise ValueError("context_reference_conflict")
    # Omitted predicate amendments cannot consume a fresh object selection.
    # Bare names and demonstratives in a group do not identify a prior result.
    tokens = ledger.trace.get("ud", {}).get("tokens", ())
    if (
        role == "same_subject"
        and ctx.details.get("scope_set", {}).get("remaining")
        and not DialogueState.PRONOUN_SINGULAR.search(ledger.gaps)
        and (
            ledger.nouns
            or any(
                t["pos"] in {"NUM", "DET"} and t["dep"] in {"nummod", "det"}
                for t in tokens
            )
            and not PREDICATES[COLOR].search(ledger.gaps)
        )
    ):
        raise ValueError("context_reference_conflict")
    if op == REMOVE:
        if (
            safety._allowed(view.current) != {REMOVE}
            or ledger.colors
            or safety._VETO_WORD.search(view.current)
        ):
            raise ValueError("context_removal_not_authorized")
        color = None
    else:
        # Referring to a result is not itself permission to change it.
        # A value without a fresh edit predicate can only amend the very
        # same property on the same subject, never switch to a different one.
        amendment = (
            role == "same_subject"
            and ctx.details.get("revisable_field") == "color"
            and not ledger.nouns
            and not selection_evidence._VETO.search(ledger.gaps)
            and not DialogueState.PRONOUN_SINGULAR.search(view.current)
        )
        if not (
            amendment
            or _requested_value(ctx, role, ledger)
            or PREDICATES[COLOR].search(ledger.gaps)
            or is_color_change(view.current)
        ):
            raise ValueError("context_property_not_authorized")
        if (
            len(ledger.colors) != 1
            or ledger.colors[0].key != raw["color"]
            or safety._allowed(view.current) - {"replace"}
            or motion_conflict(ledger, role, ctx.details.get("producer_operation"))
            or (
                PREDICATES["add"].search(ledger.gaps)
                and role not in {"original_reference", "newly_created"}
            )
        ):
            raise ValueError("context_change_conflict")
        color = hex_of(raw["color"])
    proposal = Edit(role, member, op, color)
    ctx.edit49 = proposal
    ctx.expected_id = member.entity
    ctx.details["chosen_result"] = {
        "role": role,
        "operation": op,
        "id": member.entity,
        "color": color,
    }
    # Language rendering is solely for the inherited domain router. The
    # source quote, authority and eventual typed plan remain independent.
    if view.current.isascii():
        phrase = (
            f"Delete the {member.kind}."
            if op == REMOVE
            else f"Change the color of the {member.kind} to {raw['color']}."
        )
    else:
        phrase = (
            f"删除{member.kind}。"
            if op == REMOVE
            else f"把{member.kind}改成{raw['color']}。"
        )
    return {
        "intent": "follow_up",
        "steps": [
            {
                "id": "n1",
                "quote": view.current,
                "instruction": phrase,
                "refs": {"exclude" if member.exclude else "target": member.alias},
            }
        ],
    }


def named(ctx, view, raw):
    ledger = CURRENT.get()
    check_limits(view.current)
    verb, name = raw["predicate"].strip(), raw["name"].strip()
    if (
        not verb
        or verb not in view.current
        or name not in view.current
        or not name
        or len(ledger.nouns) != 1
        or key(name) != key(ledger.nouns[0].key)
        or key(verb) not in ledger.gaps
        or not any(ch.isalpha() for ch in verb)
        or any(key(verb) in c.key for c in ledger.colors)
        or key(verb) in key(name)
        or any(PREDICATES[k].search(ledger.gaps) for k in ("add", "move", "remove"))
        or len(ledger.colors) > 2
        or safety._allowed(view.current)
    ):
        raise ValueError("context_action_ambiguous")
    ctx.edit49 = Edit("named", None, COLOR, hex_of(raw["color"]), name)
    ctx.details["action_evidence"] = verb
    return {"intent": "new_task", "steps": [{"id": "n1", "quote": view.current}]}


def unresolved_name(ctx, view, raw):
    """History cannot grant a unique ID to a bare, ambiguous patient.

    Use the same closed slot grammar and chooser as direct edits. This
    branch can only remove authority, even after a declined fast probe.
    Explicit references, modifiers and multi-step actions stay intact.
    """
    ledger = CURRENT.get()
    if (
        not ctx.roles
        or not ledger
        or ledger.source != view.current
        or len(ledger.nouns) != 1
        or ledger.others
        or ledger.exclusions
        or NEW_OBJECT.search(ledger.gaps)
    ):
        return None
    intent = raw["intent"]
    if intent == "follow_up":
        steps = raw["steps"]
        if (
            len(steps) != 1
            or steps[0]["quote"] != view.current
            or set(steps[0].get("refs", {})) != {"target"}
        ):
            return None
        intent = result_form(ctx, ledger)
    if intent not in {"remove_result", "color_result"}:
        return None
    op = REMOVE if intent == "remove_result" else COLOR
    tokens = ledger.trace.get("ud", {}).get("tokens", ())
    fields = None
    if tokens:
        # Reuse the parse without overwriting evidence used by the fallback.
        probe = copy(ledger)
        probe.trace = {}
        try:
            fields = probe.slots(op, [Token(**t) for t in tokens])
        except Abstain:
            return None
    # Without UD, count possible names only to withhold a historical grant.
    # Never construct a candidate plan using that incomplete selector.
    target = fields.target if fields else Role(ledger.nouns[0].key)
    binder, scene = ctx.engine.binder, ctx.session.scene
    try:
        matches = binder.candidates(scene, SceneIndex(scene), target)
    except Abstain as exc:
        raise ValueError("context_reference_conflict") from exc
    if len(matches) <= 1:
        return None
    if not fields:
        raise ValueError("context_reference_conflict")
    check_limits(view.current)
    question = binder.selection_turn(fields, ledger, matches)
    if not question:
        # Never erase a qualifier to get a simpler plan, or break a tie by
        # silently choosing the last successful edit.
        raise ValueError("context_reference_conflict")
    ctx.edit49 = Edit("selection", None, op, fields.paint, question=question)
    ctx.fence = AwaitSelection()
    ctx.details["choice_required"] = sorted(matches)
    return {"intent": "new_task", "steps": [{"id": "n1", "quote": view.current}]}


def adapt(view, scope, raw, schema):
    protocol.validate(raw, schema)
    ctx = ACTIVE.get()
    if (
        ctx
        and ctx.enabled
        and raw["intent"]
        in ("color_result", "remove_result", "named_color", "follow_up")
    ):
        try:
            if raw["intent"] == "named_color":
                return named(ctx, view, raw)
            if question := unresolved_name(ctx, view, raw):
                return question
            if raw["intent"] != "follow_up":
                return choose(ctx, view, raw)
        except ValueError as exc:
            ctx.details["unresolved_edit"] = str(exc)
            return old.ask(
                "Which object and change do you mean?"
                if view.current.isascii()
                else "请确认要修改的对象和具体改动。"
            )
    wire = _BASE_ADAPT(view, scope, raw, schema)
    if ctx and ctx.revision and not view.pending:
        saved, name, _ = ctx.revision
        if saved["operation"] == COLOR:
            # permissions() below checks the exact amendment against both
            # source statements. No new verb or colour is inferred here.
            (color,) = old.paint_values(saved["instruction"])
            ctx.edit49 = Edit("retarget", None, COLOR, color, name)
    return wire


@dataclass(frozen=True)
class AttributeAuthority(safety.StepAuthority):
    """One action and one property, verified even if U changes its mind."""

    value: str
    entity: int | None

    def verify(self, owner, part, turn, previous):
        super().verify(owner, part, turn, previous)
        if turn.status != "accepted":
            return
        plan = turn.scene_edit
        if not plan or plan.scene_basis != "current" or len(plan.operations) != 1:
            raise ValueError("context_operation_changed")
        (op,) = plan.operations
        if (
            op.operation != COLOR
            or set(op.properties) != {"color"}
            or hex_of(op.properties["color"]) != self.value
            or len(plan.entities) != 1
        ):
            raise ValueError("context_operation_changed")
        (entity,) = plan.entities
        if (
            entity.entity_id != op.target
            or entity.count != 1
            or entity.all_available
            or self.entity is not None
            and list(entity.scene_object_ids) != [self.entity]
        ):
            raise ValueError("context_target_mismatch")


def materialize(ctx, part, edit):
    """A confirmed member or an exclusion that must go to the normal chooser."""
    member = edit.member
    target = {
        "entity_id": "focus",
        "category": "object",
        "semantic_name": member.kind,
    }
    if member.candidates:
        target["exclude_scene_object_ids"] = [ctx.roles["same_subject"].entity]
    else:
        target["scene_object_ids"] = [member.entity]
    op = {"operation_id": "op-1", "operation": edit.operation, "target": "focus"}
    if edit.operation == COLOR:
        op["properties"] = {"color": edit.color}
    return BrainTurn(
        protocol_version="task_understanding.v3.1",
        status="accepted",
        turn_kind="scene_edit",
        instruction=part.instruction,
        asset_catalog_revision=ctx.engine.names.revision,
        scene_edit=SceneEditPlan(entities=[target], operations=[op]),
    )


def verify(session, run, part):
    ctx = ACTIVE.get()
    edit = getattr(ctx, "edit49", None)
    if not edit:
        return _BASE_VERIFY(session, run, part)
    if (
        len(run.program.actions) != 1
        or run.program.actions[0] is not part
        or part.route != "scene_edit"
        or run.program.source(part.key) != run.snapshot.current
        or part.canonical
        or part.depends_on
        or part.origin.after
        or run.program.prior(part.key)
    ):
        raise ValueError("context_change_conflict")
    if edit.member:
        if project(ctx, run.snapshot).get(edit.role) != edit.member:
            raise ValueError("context_reference_stale")
        role = "exclude" if edit.member.exclude else "target"
        if part.grants != {role: run.snapshot.pointers[edit.member.alias]}:
            raise ValueError("context_reference_conflict")
    elif part.grants:
        raise ValueError("context_reference_conflict")
    if edit.operation == REMOVE:
        _BASE_VERIFY(session, run, part)
    else:
        auth = old.permissions(session, run, part)
        text = auth["quote"]
        if edit.role == "retarget":
            if (
                auth["changes"] != {"target": {"name": edit.name}}
                or not auth["previous"]
            ):
                raise ValueError("context_change_conflict")
        elif edit.role == "named" and part.instruction != text:
            raise ValueError("context_change_conflict")
        if safety._allowed(text) - {"replace"} or safety._allowed(part.instruction) - {
            "replace"
        }:
            raise ValueError("context_operation_changed")
        run.permissions[part.key] = AttributeAuthority(
            run.owner,
            part.key,
            part.origin.revision,
            text,
            part.instruction,
            part.route,
            auth["previous"],
            json.dumps(auth["changes"]),
            edit.color,
            edit.member.entity if edit.member else None,
        )
    if edit.question:
        if part.instruction != edit.question.instruction or not isinstance(
            ctx.fence, AwaitSelection
        ):
            raise ValueError("context_change_conflict")
        part.canonical = edit.question.model_dump(mode="json")
    elif edit.member:
        part.canonical = materialize(ctx, part, edit).model_dump(mode="json")
    ctx.details["bounded_edit"] = edit.role


def check_scope(row, hook):
    reject = _BASE_CHECK(row, hook)
    ctx = ACTIVE.get()
    edit = getattr(ctx, "edit49", None)
    if reject or not ctx or not ctx.enabled or not row["commits"]:
        return reject
    try:
        if ctx.details.get("ambiguous_complement") and may_change_members(
            CURRENT.get().gaps
        ):
            raise ValueError("scope_ambiguous_complement")
        if not edit:
            return None
        before, after = objects(row["before"]), objects(row["after"])
        delta = [i for i in before.keys() | after if before.get(i) != after.get(i)]
        if len(delta) != 1:
            raise ValueError("scope_membership")
        (n,) = delta
        if edit.member:
            if n != edit.member.entity:
                raise ValueError("scope_target")
            asset = edit.member.asset
        else:
            asset = SceneIndex(CURRENT.get().passed_plan[1]).metadata_ref(n)
            if asset not in {
                m.metadata_ref for m in hook.engine.names.options(edit.name)
            }:
                raise ValueError("scope_asset")
        Fence(row["before"], edit.operation, asset, n, edit.color, None, None)(
            row["before"], row["after"]
        )
    except (ValueError, KeyError, TypeError) as error:
        ctx.details["blocked"] = str(error)
        denial = hook.denial()
        denial["error"] = {
            "code": "context_target_mismatch",
            "message": denial["reply"],
        }
        return denial
    return None
