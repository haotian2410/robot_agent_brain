"""Pending-goal revisions within the current supervised task."""

from __future__ import annotations

import re

from robot_agent_brain.context_v3 import manifest_safety as safety
from robot_agent_brain.context_v3.manifest import entry, protocol
from robot_agent_brain.models.literal_evidence import ClauseLiterals

from ..semantic_context import ACTIVE
from . import evidence
from . import lifecycle as prior
from .edit_fields import PREDICATES, hex_of
from .evidence import MISSING, UNSUPPORTED
from .geometry import CURRENT

CONTRACT = prior.contract
ADAPT = prior.adapt
CANCEL = safety.check_cancel
PERMISSIONS = entry._base_permissions


def variant(kind, **fields):
    props = {"intent": protocol.choice([kind]), **fields}
    return protocol.closed(props, list(props))


def prune(schema, *kinds):
    schema["anyOf"][:] = [
        o
        for o in schema["anyOf"]
        if not set(o["properties"]["intent"]["enum"]).intersection(kinds)
    ]


def compact_roles(view):
    """Project capabilities by producer role rather than by relative recency."""
    turns = view.memory.get("recent", [])
    if not turns or view.fresh or view.pending or view.blocked:
        return {}
    steps = turns[0].get("steps", [])
    if len(steps) != 1:
        return {}
    roles = steps[0].get("roles", {})
    created = roles.get("created_set")
    anchor = roles.get("reference")
    if created == anchor or not created or not anchor:
        return {}
    if any(k not in view.pointers or k in view.candidates for k in (created, anchor)):
        return {}
    a, b = (view.pointers[k] for k in (created, anchor))
    # A primary support is an independent placement option, not the
    # previous peer of the created object. Keep its ordinary reference
    # available without projecting a misleading old/new pair.
    if b.kinds == ("table",):
        return {}
    if len(a.ids) != 1 or len(b.ids) != 1 or set(a.ids) & set(b.ids):
        return {}
    return {"original_reference": anchor, "newly_created": created}


def valid_offer(view, ctx):
    saved = ctx.previous
    if (
        not saved
        or view.fresh
        or view.blocked
        or view.state.blocked
        or view.confirmable
        or view.candidates
    ):
        return None
    if saved.get("catalog") != ctx.engine.names.revision:
        return None
    if saved.get("kind") not in (MISSING, UNSUPPORTED):
        return None
    if len(view.pending) > 1 or (
        view.state.unresolved and view.state.unresolved.conflicting
    ):
        return None
    if view.pending:
        (p,) = view.pending
        if (
            p.route != "scene_edit"
            or p.key != saved["step"]
            or p.instruction != saved["instruction"]
            or p.canonical
            or p.roles
            or p.grants
            or p.depends_on
            or p.bindings
            or p.clauses
            or p.origin.groups
            or p.origin.after
            or p.key in view.state.retired
            or any(
                x.completed
                for x in view.state.revisions
                if x.goal_id == view.state.goal_id
            )
        ):
            return None
    elif saved["step"]:
        return None
    return saved


def contract(view, scope, catalog=None):
    from .candidates import offer
    from .projection import latest_roles

    ctx = ACTIVE.get()
    prompt, payload, schema = CONTRACT(view, scope, catalog)
    if not ctx or not ctx.enabled or view.fresh or view.blocked or view.state.blocked:
        return prompt, payload, schema
    ctx.details.update(phase=scope.phase)
    opts = schema["anyOf"]
    pool = ctx.selection = offer(view, ctx.session)
    if pool:
        opts.insert(0, pool.schema)
        payload["candidate_selection"] = pool.payload
        prompt += """
当前有待用户选择的候选实例。若本轮是选其中一个（含指示方位、颜色、补充名词、简略回答），只用 choose_candidate 和匹配全部条件的 member。颜色用来选对象，不改写原动作的目标颜色。候选已附可验证特征，只有唯一匹配才能选择。用户改变动作、属性要求或切换目标时才用其他意图。没有唯一匹配请用 clarify。
"""
    saved = valid_offer(view, ctx)
    if saved:
        ctx.details["pending_edit"] = saved
        prune(schema, "retry", "replace_argument", "confirm", "update", "clarify")
        opts.insert(0, variant("retry_lookup"))
        opts.insert(1, variant("change_target", name=protocol.PLAIN))
        opts.append(variant("clarify", question=protocol.PLAIN))
        payload = {
            "protocol": payload["protocol"],
            "current_input": view.current,
            "unfulfilled_edit": {
                k: saved[k] for k in ("instruction", "name", "operation", "kind")
            },
            "memory": {"confirmed_hands": view.memory.get("confirmed_hands", {})},
        }
        prompt = """
你做上下文理解和有序任务拆分。只返回合规 JSON。unfulfilled_edit 是上一条未执行、未提交的请求，name 是待更正的目标名。按本轮 current_input 决定：
* 明确要求重试同一操作、保持原目标、再次尝试，使用 retry_lookup。不能用它实施新动作。
* 仅更正、替换或补充原操作的目标，操作和其余条件不变，用 change_target，name 只逐字摘录本轮选定的新名称，不带指示词和量词。不要复制旧对象或旧属性。若不唯一，clarify。
* 独立完整请求使用 new_task，忽略旧请求。每一项只含 id 从 n1 递增以及逐字的 quote，覆盖本轮全部原文。多个动作按顺序拆。不自动继续或重放历史。
* 放弃待办用 cancel，查进度用 task_progress；不确定时 clarify 并用用户语言问一个问题。
"""
    if (
        len(view.pending) == 1
        and view.pending[0].route == "scene_edit"
        and not view.confirmable
        and not view.pending[0].depends_on
        and not any(
            rev.completed
            for rev in view.state.revisions
            if rev.goal_id == view.state.goal_id
        )
    ):
        ctx.details["withdrawable"] = True
        prune(schema, "cancel")
        opts.insert(0, variant("withdraw_pending"))
        prompt += """
若本轮只要求放弃当前未完成的唯一编辑，选择 withdraw_pending。提问、暂缓、不要取消、撤销已提交结果、取消后另有动作都不能使用该意图。
"""
    roles = latest_roles(view)
    if roles:
        ctx.details["role_menu"] = roles
        # Public grammar exposes named roles. Handles remain internal.
        payload.pop("scope", None)
        mem = payload["memory"]
        for key in (
            "previous_focus",
            "last_created_set",
            "subject",
            "recent",
            "references",
        ):
            mem.pop(key, None)
        payload["available_roles"] = {
            k: view.memory["references"][v]["members"] for k, v in roles.items()
        }
        prune(schema, "other", "remaining")
        for opt in opts:
            if "follow_up" in opt["properties"]["intent"]["enum"]:

                def label(node):
                    if isinstance(node, list):
                        for item in node:
                            label(item)
                    elif isinstance(node, dict):
                        if "enum" in node:
                            mapping = {v: k for k, v in roles.items()}
                            node["enum"] = [mapping.get(x, x) for x in node["enum"]]
                        for item in node.values():
                            label(item)

                label(opt)
        # State the two producer roles once. The generic prompt also
        # classifies self-contained actions, which can contradict object
        # inheritance when an independent action refers to a previous role.
        prompt = """
上一轮在一个参照物旁创建了一个对象。你做上下文理解和有序拆分，只返回 JSON，不重放上一步。
第一步，判断 current_input 有没有引用 available_roles。原有的物体、参照物属于 original_reference；新加的物体属于 newly_created。
- 引用任一历史角色，必须用 intent=follow_up。将本次动作肯定作用的对象填入步骤的 refs.target，取值 original_reference 或 newly_created，不要操作被否定的角色。新动作借用旧对象也是 follow_up。若借用作空间参照，填 refs.reference；抓放用 refs.source 与 refs.destination。
- 完全不需要历史角色的独立请求才用 new_task，不要擅自沿用旧对象。询问现场情况也要生成查询步骤，查任务进度才用 task_progress。取消待办用 cancel。指代无法确定时用 clarify 向用户提问。
第二步，按目标依次生成 steps。每个动作一项，不拆出属性、约束、排除或准备动作。id 从 n1 开始连续编号，quote 按原文逐字覆盖全句。必要时用 instruction 补全省略，保留执行主体、数量、顺序、否定和其他约束；角色代号仅用于 refs。
"""
    if scope.contrast:
        prompt += """
已有同类排除证据。若单动作要处理剩余的一件，首选 other。base 表示要排除的上次主体，不是要操作的对象。若用户要操作多个剩余成员才用 remaining。
"""
    return (
        prompt
        + "\n单子句的 quote 应原样复制完整 current_input，包括开场词、改口词、标点。",
        payload,
        schema,
    )


def veto(text):
    return (
        not text.strip()
        or bool(
            safety._NEGATIVE_SCOPE.search(text)
            or safety._PAUSE.search(text)
            or safety._protects_plan(text)
            or safety._NO_EDIT.search(text)
            or safety._vetoes(text)
        )
        or bool(set(safety.evidence(text)) & {"R", "L", "Q"})
        or any(q in text for q in ("?", "？"))
    )


def one_new(text, phrase):
    return {
        "intent": "new_task",
        "steps": [{"id": "n1", "quote": text, "instruction": phrase}],
    }


def ask(question):
    return {"intent": "clarify", "question": question}


def retarget(ctx, view, saved, name):
    from robot_agent_brain.semantics.noun_index import named_assets, term_spans

    catalog = ctx.session.pipeline.asset_catalog
    text = view.current
    prev = saved["instruction"]
    old = saved["name"]

    def clarify():
        return ask(
            "Which object should replace the previous target?"
            if text.isascii()
            else "你要把原任务的目标换成哪个物体？"
        )

    if (
        veto(text)
        or not evidence.literal_operand(text, name)
        or old == name
        or not evidence.literal_operand(prev, old)
        or not evidence.can_change(prev, saved["operation"])
        # "replace" here can name an operand change. It does not confer
        # an asset replacement grant. Only the prior operation may commit.
        or safety._allowed(text) - {saved["operation"], "replace"}
    ):
        return clarify()
    spans = term_spans(text, named_assets(text, catalog))
    if not any(s[0].casefold() == name.casefold() for s in spans) or any(
        s[0].casefold() not in (name.casefold(), old.casefold()) for s in spans
    ):
        return clarify()
    if "replace" in safety._allowed(text) and len(spans) != 1:
        return clarify()
    # The R3 span map already masks catalog nouns. A morpheme inside
    # an asset name cannot double as an independent attribute or action.
    ledger = CURRENT.get()
    remainder = (
        ledger.gaps
        if ledger is not None and ledger.source == text
        else text.replace(name, " ", 1)
    )
    if any(PREDICATES[other].search(remainder) for other in ("add", "move")):
        return clarify()
    supplied = ClauseLiterals(remainder)
    if (
        supplied.colors
        or any(supplied.placement)
        or supplied.lengths
        or supplied.complement
        or supplied.actors
        or safety.explicit_count_limits(remainder) - {1}
    ):
        return clarify()
    rewritten = prev.replace(old, name, 1)
    if saved["operation"] == "update_properties" and len(paint_values(prev)) != 1:
        return clarify()
    if not evidence.can_change(rewritten, saved["operation"]):
        return clarify()
    ctx.revision = (saved, name, rewritten)
    ctx.details["revision"] = {
        "previous": prev,
        "current": text,
        "effective": rewritten,
    }
    if view.pending:
        return {
            "intent": "update",
            "steps": [
                {
                    "id": next(iter(view.by_alias)),
                    "quote": text,
                    "edit": {"target": {"name": name}},
                }
            ],
        }
    # A direct, rolled-back diagnostic has no surviving plan to amend.
    # Only an independently verified non-destructive attribute change may
    # be reconstructed without a pending step in the durable manifest.
    if saved["operation"] != "update_properties":
        ctx.revision = None
        return clarify()
    return one_new(text, rewritten)


def paint_values(statement):
    return {hex_of(color) for color in ClauseLiterals(statement).colors}


_WITHDRAWAL_VERB = re.compile(
    r"撤[销回]|取消|作废|放弃|忘|\b(?:forget|discard|drop|cancel|withdraw|abandon)\b",
    re.IGNORECASE,
)
_PENDING_NOUN = re.compile(
    r"(?:(?:这个|那个|当前的?|刚才的?|上一个|上一条|前一个|这[条个项次]?|该)?"
    r"(?:请求|任务|操作|计划|指令)作废"
    r"|(?:forget|cancel|drop|withdraw)\s+(?:(?:the|my|this|that|previous|last|current)\s+){0,3}"
    r"(?:request|instruction|task|plan)"
    # A temporal qualifier and a demonstrative can co-occur. Consume both
    # before considering an optional action name in a pending-goal reference.
    r"|(?:取消|撤回|放弃)(?:(?:刚才|上一次|之前|当前)的?)?"
    r"(?:[这那][个项次条笔]?|该|上一[个项次条笔])?"
    r"(?:(?P<operation>[\u4e00-\u9fff]{1,4})的?)?(?:请求|任务|操作|指令|计划))",
    re.IGNORECASE,
)


def withdraw(quote, pending, previous=""):
    if (
        pending != 1
        or not quote.strip()
        or safety._protects_plan(quote)
        or any(
            _WITHDRAWAL_VERB.search(span[1])
            for span in safety._NEGATIVE_SCOPE.finditer(quote)
        )
        or "?" in quote
        or "？" in quote
    ):
        raise ValueError("context_cancel_scope_invalid")
    # An action word inside a nominal request can only name the *same*
    # pending action. Do not strip a second imperative from a cancellation.
    match = _PENDING_NOUN.fullmatch(quote.strip().rstrip("。.!！").strip())
    if match and not safety._PAUSE.search(quote):
        action = match["operation"]
        if not action:
            return
        grants = safety._allowed(action)
        if (
            len(grants) == 1
            and grants == safety._allowed(previous)
            and (action in safety.evidence(action).get("E", ()))
        ):
            return
        raise ValueError("context_cancel_scope_invalid")
    positive = safety._positive(quote)
    # The model narrows the scope, but a short reply is not permission
    # to discard a goal. Require affirmative evidence from the existing
    # dialogue authority, including a negated pending action.
    lit = ClauseLiterals(quote)
    if (
        lit.colors
        or lit.lengths
        or any(lit.placement)
        or not (
            safety.is_cancel(quote)
            or safety._withdraws_plan(positive)
            or safety._WITHDRAW.search(positive)
            or safety._SHORT_VETO.search(quote)
            or safety._NEGATIVE_SCOPE.search(quote)
        )
    ):
        raise ValueError("context_cancel_scope_invalid")
    tail = safety._WITHDRAW.sub(" ", positive)
    if (
        (safety._WITHDRAW.search(quote) and not safety._WITHDRAW.search(positive))
        # Even a partial second action is not a pure withdrawal. Only the
        # nominal form verified against the pending action above is exempt.
        or safety.evidence(tail)
        or safety._RESUME.search(tail)
        or safety._PAUSE.search(quote)
    ):
        raise ValueError("context_cancel_scope_invalid")


def adapt(view, scope, raw, schema):
    ctx = ACTIVE.get()
    protocol.validate(raw, schema)
    if not ctx:
        return ADAPT(view, scope, raw, schema)
    kind = raw["intent"]
    if kind == "choose_candidate" and ctx.selection:
        try:
            wire = ctx.selection.decode(raw)
        except ValueError:
            # Explicitly ask, never remap a rejected candidate in Python.
            return ask(
                "Which one? Please give its color or relative position."
                if view.current.isascii()
                else "还不能唯一确认。请再说一下你选的物体的颜色或相对位置。"
            )
        ctx.selection_evidence = ctx.selection.authorize()
        ctx.expected_id = ctx.selection.selected_id
        ctx.details.update(confirmed_id=ctx.expected_id)
        return wire
    if (
        kind == "withdraw_pending"
        and ctx.details.get("withdrawable")
        and view.current_terms
    ):
        # A named object can introduce another request.
        CANCEL(quote=view.current, pending=len(view.pending))
    if kind == "withdraw_pending" and ctx.details.get("withdrawable"):
        try:
            withdraw(view.current, len(view.pending), view.pending[0].instruction)
        except ValueError:
            return ask(
                "Should I cancel the pending task, or keep it?"
                if view.current.isascii()
                else "要取消这项待办，还是继续保留？"
            )
        ctx.withdraw = True
        return {"intent": "cancel"}
    if kind in ("retry_lookup", "change_target"):
        saved = valid_offer(view, ctx)
        if not saved:
            raise ValueError("context_reference_stale")
        if kind == "change_target":
            updated = retarget(ctx, view, saved, raw["name"].strip())
            if updated["intent"] == "clarify":
                ctx.details["clarify_edit"] = True
            return updated
        # Re-check the exact snapshot and catalog. No action or permission
        # is recreated by a failed lookup. The user may change the target.
        if saved["kind"] == MISSING:
            if not evidence.absent(ctx.engine.names, ctx.scene, saved["name"]):
                raise ValueError("context_reference_stale")
            ctx.details["lookup_rechecked"] = True
            ctx.retry = True
            ctx.missing = saved["name"]
            return ask(
                f"I still cannot find {ctx.missing}. Which target should I use?"
                if view.current.isascii()
                else f"现场没有变化，仍找不到“{ctx.missing}”。你要换成哪个目标？"
            )
        return ask(
            "That operation is unsupported. Which other object should I use?"
            if view.current.isascii()
            else "该物体不支持这项操作，你想换成哪个目标？"
        )
    if kind == "clarify" and ctx.details.get("pending_edit"):
        ctx.details["clarify_edit"] = True
    if kind == "follow_up" and ctx.details.get("role_menu"):
        roles = ctx.details["role_menu"]
        raw = deepcopy_wire(raw)
        for step in raw["steps"]:
            if "refs" not in step:
                continue
            step["refs"] = {r: roles.get(a, a) for r, a in step["refs"].items()}
            if any(k in step.get("instruction", "") for k in roles):
                raise ValueError("context_reference_in_instruction")
            if len(raw["steps"]) == 1 and step["refs"].get("target") in roles.values():
                ptr = view.pointers[step["refs"]["target"]]
                ctx.expected_id = ptr.ids[0]
                ctx.details["selected_role"] = next(
                    k for k, v in roles.items() if v == step["refs"]["target"]
                )
        return raw
    return ADAPT(view, scope, raw, schema)


def deepcopy_wire(raw):
    return dict(raw, steps=[dict(item) for item in raw["steps"]])


def compile_plan(view, manifest, *, revisions):
    ctx = ACTIVE.get()
    if ctx and ctx.revision and view.pending:
        saved, name, _ = ctx.revision
        revisions[saved["step"]] = (saved["name"], name)
    if ctx and ctx.revision and not view.pending:
        # An uncommitted capability error has no manifest entry. Restore
        # only the validated, single, non-destructive revision after the
        # standalone reader canonicalises a citation to the current text.
        from dataclasses import replace

        saved, name, statement = ctx.revision
        if (
            saved["operation"] != "update_properties"
            or manifest.intent != "new_task"
            or len(manifest.steps) != 1
            or manifest.steps[0].quote != view.current
            or manifest.steps[0].refs
            or manifest.steps[0].edit
            or manifest.steps[0].after
        ):
            raise ValueError("context_change_conflict")
        manifest = replace(
            manifest, steps=(replace(manifest.steps[0], instruction=statement),)
        )
    return prior.compile_revision(view, manifest, revisions=revisions)


def permissions(session, run, part):
    auth = PERMISSIONS(session, run, part)
    ctx = ACTIVE.get()
    if ctx and ctx.revision:
        saved, name, statement = ctx.revision
        if (
            len(run.program.actions) != 1
            or part.route != "scene_edit"
            or part.instruction != statement
            or veto(run.snapshot.current)
            or not evidence.can_change(statement, saved["operation"])
        ):
            raise ValueError("context_operation_changed")
        if auth["changes"]:
            if (
                auth["changes"] != {"target": {"name": name}}
                or auth["previous"] != saved["instruction"]
            ):
                raise ValueError("context_change_conflict")
            # Leave all predicates, vetoes and explicit action evidence
            # in the original quote for the normal StepAuthority.
            if auth["quote"] != run.snapshot.current:
                raise ValueError("context_change_evidence_missing")
        elif not run.snapshot.pending and saved["operation"] == "update_properties":
            # No pending plan survives the direct unsupported response.
            # Require the same permission check for a literal amendment.
            auth.update(
                previous=saved["instruction"],
                prior_route=part.route,
                quote=run.snapshot.current,
                changes={"target": {"name": name}},
            )
    return auth


def check_scope(row, hook):
    reject = prior.check_scope(row, hook)
    ctx = ACTIVE.get()
    if reject or not ctx or not ctx.enabled or not row["commits"]:
        return reject
    if ctx.expected_id is not None or ctx.revision:

        def items(sc):
            return {x["object_id_in_scene"]: x for x in sc["objects"]}

        before = items(row["before"])
        after = items(row["after"])
        changed = [
            k for k in before.keys() | after.keys() if before.get(k) != after.get(k)
        ]
        valid = len(changed) == 1 and changed[0] in before
        if ctx.expected_id is not None:
            valid = valid and changed == [ctx.expected_id]
        if ctx.revision:
            saved, name, _ = ctx.revision
            plan = CURRENT.get().passed_plan
            ctx.details["change_check"] = {
                "changed": changed,
                "ref_options": [
                    m.metadata_ref for m in hook.engine.names.options(name)
                ],
                "plan": [
                    o.model_dump(mode="json", exclude_none=True)
                    for o in plan[0].operations
                ]
                if plan
                else None,
                "fields": {
                    str(k): [
                        p for p in before[k] if before[k].get(p) != after[k].get(p)
                    ]
                    for k in changed
                    if k in before and k in after
                },
            }
            valid = (
                valid
                and plan
                and len(plan[0].operations) == 1
                and plan[0].operations[0].operation == saved["operation"]
                and (changed[0] not in after) == (saved["operation"] == "remove")
            )
            if valid:
                from robot_agent_brain.scene.component_access import SceneIndex

                if saved["operation"] == "update_properties":
                    props = plan[0].operations[0].properties
                    valid = set(props) == {"color"} and {
                        hex_of(props["color"])
                    } == paint_values(saved["instruction"])
                idx = SceneIndex(plan[1])
                valid = valid and idx.metadata_ref(changed[0]) in {
                    m.metadata_ref for m in hook.engine.names.options(name)
                }
        if not valid:
            denial = hook.denial()
            code = "context_target_mismatch"
            if not changed:
                code = "no_visible_change"
                denial["reply"] = (
                    "The proposed edit changed no objects. Nothing was committed."
                    if str(denial.get("response_language", "")).startswith("en")
                    else "预览没有改变任何对象，已保留原场景。"
                )
            ctx.details["blocked"] = code
            denial["error"] = {
                "code": code,
                "message": denial["reply"],
            }
            return denial
    return None
