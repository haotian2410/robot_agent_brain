"""One memory decision, with *technical* paging on a bounded model budget."""

from __future__ import annotations

import json
from dataclasses import replace
from importlib.resources import files

from ...models.prompts import prompt_payload
from ...models.qwen_http import QwenProviderError
from ..reader import STAGE
from .diff import coverage, decode
from .protocol import FIELDS, closed, constrain_page, offered_fields, wire
from .state import PROTOCOL


def _instructions(view):
    payload = {"protocol": PROTOCOL, "memory": view.memory}
    if payload["memory"].get("recent") or not view.pending:
        # Status has no access to the scene. Keep this boundary explicit
        # even after a completed task, when there is no proposal to amend.
        payload["answer_scope"] = {
            "status": "只回答任务本身的进度、执行情况或结果，不能读取现场。",
            "new_task": "询问现场物体的数量、属性、位置或关系时，保留问题原文交给场景查询。即使刚才修改过它也要查现场。",
            "follow_up": "动作或现场问题有省略、指代时，用 refs 补齐历史角色。需要当前持物作为源时优先使用 confirmed_hands 的引用。",
        }
        if not view.pointers and not payload["memory"].get("recent"):
            payload["answer_scope"].pop("follow_up")
    if any(key in view.pointers for key in view.memory.get("confirmed_hands", {}).values()):
        payload["held_role_rule"] = (
            "先检查当前动作的物理参与者是否完整。倾倒需要倒出容器和接收容器，内容物不是倒出容器。"
            "只说内容物和去向时，若有唯一匹配的已持容器，使用 follow_up，refs 只写 source 指向该容器，"
            "instruction 补出容器名称。不另行抓取，不把接收方当作来源。不匹配的新任务无需使用手中物。"
        )
    if view.pending and not view.blocked:
        choices, limits = offered_fields(view)
        fields = {
            name
            for roles in choices.values()
            for attrs in roles.values()
            for name in attrs
        }
        revision = {
            "editable": choices,
            "fields": {
                k: (
                    FIELDS[k].help
                    + (
                        " ("
                        + ", ".join(map(str, limits.get(k, FIELDS[k].values)))
                        + ")"
                        if limits.get(k, FIELDS[k].values)
                        else ""
                    )
                )
                for k in sorted(fields)
            },
        }
        # An unexecuted proposal is optional. Scope its editing affordances
        # together, so they do not look like required slots of the new request.
        if payload["memory"].get("goal_state") == "planned_only":
            revision["plan_status"] = (
                "未执行。追加时保留所有未撤回的 p 项。若改为独立新动作则只提交新目标。"
            )
            payload["when_revising"] = revision
            payload["scope"] = (
                "先确定当前目标。pending 只代表未执行的提议。同一对象也可以有全新的动作。"
                "完整独立请求用 new_task。仅改原动作已有参数时用 update，不能把原角色改成它本来的引用。"
                "若用新动作替代原动作，尤其新动作需要原步骤没有的角色，创建 n 项。"
                "只借用旧对象时用 follow_up，在新步骤 refs 中按新动作的角色引用旧对象，"
                "例如搬运的源用 source。即使用户说改成，也不能用 edit 表示动作替换。"
                "若要求保留其他待办或追加则用 update，保留相应 p 项并加入 n 项。"
            )
        else:
            payload.update(revision)
            payload["scope"] = (
                "先看 current_input 有无独立目标。待选角色只在继续原动作时有用。"
                "完整的新指令用 new_task，不要用修改旧动作参数的方式表示新动作。"
            )
    return payload


def _prompt(view):
    """Describe only the operations available on this snapshot."""
    root = files("robot_agent_brain.models.prompt_templates")

    def part(suffix=""):
        return (
            root.joinpath(f"context_decomposition_v2{suffix}.txt")
            .read_text(encoding="utf-8")
            .strip()
        )

    sections = [part()]
    if not view.fresh and (view.pointers or view.memory.get("recent")):
        sections.append(part("_history"))
        if not view.pointers and any(
            step.get("removed_count")
            for turn in view.memory.get("recent", ())
            for step in turn.get("steps", ())
        ):
            sections.append(
                "历史里有已删除的对象，没有可引用实例。若用户只指代已删除的对象，用 clarify，"
                "说明原对象已删除，请用户指定当前场景中的对象。明确命名的新要求正常处理。"
            )
    if view.memory.get("pending_question") and not view.pending:
        sections.append(
            "上一轮没有可执行的待办。若用户重新指定动作和对象，按完整新任务处理。"
            "在 instruction 用独立的动宾短语表达这次要做的事，保留数量、条件、否定和方位。"
        )
    if view.pending and not view.blocked:
        sections.append(part("_pending"))
        if view.confirmable:
            sections.append(
                "当前唯一待办已绑定具体实例，尚未执行。用户明确确认原动作和原对象不变，"
                '只输出 {"intent":"confirm"}，不必再次询问。修改参数、另选实例或有新动作不能用 confirm。'
            )
        if any(
            len(ref.ids) > 1
            for row in view.pending
            for role, ref in row.roles.items()
            if role in {"source", "target", "members"}
        ):
            sections.append(
                "members 列出一步中的多个对象。只撤回其中一个对象，要保留该步并在对应角色写 "
                '{"exclude":"被排除成员的原文"}。removed 只用于撤回整步。'
            )
        if len(view.pending) > 1:
            sections.append(
                "旧编号指的是任务身份，不是执行位置。换序时直接改变 steps 中 id 的次序，"
                "原指令里的先后词已过期。只调整顺序就只写 id 并用顶层 quote 引整句。"
                '例如把末项提到首位，三个待办的结果为 [{"id":"p3"},{"id":"p1"},{"id":"p2"}]。'
            )
    return "\n\n".join(sections)


def _merge(view, previous, new):
    if previous is None:
        return new
    if previous.intent != new.intent:
        raise ValueError("context_page_intent_changed")
    if previous.quote and new.quote and previous.quote != new.quote:
        raise ValueError("context_page_quote_changed")
    keys = {s.id for s in previous.steps} | previous.removed.keys()
    if keys.intersection({s.id for s in new.steps} | new.removed.keys()):
        raise ValueError("context_page_no_progress")
    rows = list(previous.steps)
    for row in new.steps:
        if row.span:
            # Identical clauses can appear more than once, on separate pages.
            spans = [x.span for x in rows if x.quote == row.quote]
            if spans:
                start = view.current.find(row.quote, spans[-1][1])
                if start >= 0:
                    row = replace(row, span=(start, start + len(row.quote)))
        rows.append(row)
    return replace(
        previous,
        steps=tuple(rows),
        removed={**previous.removed, **new.removed},
        quote=previous.quote or new.quote,
    )


def _unrelated_history(view, step):
    """Check a claimed carry-over against two explicitly named operands.

    No role or object is assigned here. A coordinated subject can still
    inherit its omitted destination, as can any genuine deictic utterance.
    """
    from ...models.request_schema import ReferenceGrant
    from ...semantics.action_language import evidence
    from ...semantics.noun_index import term_spans
    from ...semantics.spatial_phrases import has_object_relative_language

    if (view.pending or not step.refs or "exclude" in step.refs
            or ReferenceGrant.from_text(step.quote, use_relative=True).history):
        return False
    names = {word.casefold(): kinds for word, kinds in view.current_terms}
    spans = term_spans(step.quote, names)
    if len(spans) != 2:
        return False
    kinds = [names[s[0].casefold()] for s in spans]
    if any(len(k) != 1 for k in kinds) or kinds[0] == kinds[1]:
        return False
    middle = step.quote[spans[0].end():spans[1].start()]
    if not (evidence(middle) or has_object_relative_language(middle.casefold())):
        return False
    history = [p for key, p in view.pointers.items() if key not in view.candidates]
    return bool(history) and all(
        p.kinds and len(p.kinds) == len(p.ids)
        and set(p.kinds).isdisjoint((kinds[0][0], kinds[1][0]))
        for p in history
    )


def _check_inherited_pair(view, step, retained):
    """Two frozen operands must not displace a newly named participant.

    Compare only literal catalog evidence with already bound roles. A changed,
    unknown or newly produced result has no frozen identity to compare with.
    Never decide which role the words belong to, or inject an ID here.
    """
    terms = view.member_terms or view.current_terms
    if not terms or set(step.refs) not in (
        {"source", "destination"}, {"target", "reference"},
        {"source", "reference"}, {"target", "destination"}, {"source", "target"}
    ):
        return
    kinds = set()
    for ref in step.refs.values():
        ptr = view.pointers.get(ref)
        if not ptr:
            alias, _, role = ref.partition(".")
            if alias not in retained:
                return
            ptr = view.by_alias[alias].roles.get(role)
        if not ptr or not ptr.kinds or len(ptr.kinds) != len(ptr.ids):
            return
        kinds.update(ptr.kinds)
    if any(
        term in step.quote and names and kinds.isdisjoint(names)
        for term, names in terms
    ):
        raise ValueError("context_reference_pair_conflict")


def _parse(view, raw, schema, previous, cursor, limit):
    if previous and isinstance(raw, dict) and isinstance(raw.get("steps"), list):
        consumed = {i.id for i in previous.steps}
        if any(
            i["id"] in consumed
            for i in raw["steps"]
            if isinstance(i, dict) and isinstance(i.get("id"), str)
        ):
            raise ValueError("context_page_no_progress")
    from ...semantic_context import ACTIVE
    page = decode(raw, view, schema=schema)
    frame = ACTIVE.get()
    if frame and frame.choice:
        from ...semantic_planning.choices import exact_label
        page = exact_label(page, frame.choice["alias"], frame.choice["offer"])
    if page.intent == "clarify" and page.question:
        import re

        # A session-local alias is a capability, not a display name. Users
        # may of course have used that string as a literal object label.
        labels = set(
            re.findall(r"(?<![a-zA-Z0-9_])[rp][1-9]\d*(?![a-zA-Z0-9_])", page.question)
        )
        if any(
            alias not in view.current
            for alias in labels.intersection(
                view.pointers.keys() | view.by_alias.keys()
            )
        ):
            raise ValueError("context_private_reference_in_question")
    if page.intent == "cancel":
        from ..manifest_safety import check_cancel

        if frame and frame.withdraw:
            from ...semantic_planning.revision import withdraw
            withdraw(view.current, len(view.pending), view.pending[0].instruction if view.pending else "")
        else:
            check_cancel(quote=view.current, pending=len(view.pending))
    if page.intent in {"status", "clarify", "cancel"}:
        return page, len(view.current), True
    combined = _merge(view, previous, page)
    seen = set()
    for row in combined.steps:
        if row.id in combined.removed:
            raise ValueError("context_reused_removal:" + row.id)
        for ref in (*row.refs.values(), *row.after):
            if ref not in view.pointers and ref.split(".")[0] not in seen:
                raise ValueError("context_forward_reference:" + ref)
        seen.add(row.id)
    end = coverage(view.current, combined)
    rest = (
        set(view.by_alias) - {x.id for x in combined.steps} - combined.removed.keys()
        if combined.intent == "update"
        else set()
    )
    new_old = any(i.id in view.by_alias for i in page.steps) or bool(page.removed)
    if limit and end <= cursor and not new_old:
        raise ValueError("context_page_no_progress")
    full = end == len(view.current) and not rest
    if not full and (not limit or len(page.steps) < limit):
        raise ValueError(
            "context_steps_missing:" + ",".join(sorted(rest))
            if rest
            else "context_source_incomplete"
        )
    if full:
        new_ids = [s.id for s in combined.steps if s.id.startswith("n")]
        if new_ids != [f"n{i}" for i in range(1, len(new_ids) + 1)]:
            raise ValueError("context_new_order_invalid")
    if full and combined.intent == "follow_up" and len(combined.steps) == 1:
        if _unrelated_history(view, combined.steps[0]):
            raise ValueError("context_unrelated_history")
        _check_inherited_pair(view, combined.steps[0], set())
    if full and combined.intent == "update":
        from .diff import _check_fields, check_delta
        from .protocol import possible_selection

        retained = {
            i.id for i in combined.steps if i.id in view.by_alias and not i.edit
        }
        for item in combined.steps:
            if item.edit:
                _check_fields(view, view.by_alias[item.id], item)
                for role, delta in item.edit.items():
                    if (
                        "name" in delta
                        and "selection" in delta
                        and not possible_selection(item.quote, delta["selection"])
                    ):
                        raise ValueError(
                            f"context_field_evidence_missing:{role}.selection"
                        )
                check_delta(view, item)
            elif item.id not in view.by_alias:
                _check_inherited_pair(view, item, retained)
        _check_delta(view, combined)
    return combined, end, full


def _check_delta(view, plan):
    """An unchanged list is only meaningful for an explicit resumption.

    Do not infer *which* change was intended. This is a structural diagnostic
    for the single protocol repair. The compiler owns execution permission.
    """
    if plan.confirmation:
        from ..manifest_safety import check_confirmation

        check_confirmation(view.current, view.by_alias[view.confirmable])
        return
    if (
        plan.removed
        or list(view.by_alias) != [row.id for row in plan.steps]
        or any(i.edit for i in plan.steps)
    ):
        return
    from ..manifest_safety import explicit_resumption

    if not plan.quote or not explicit_resumption(plan.quote):
        raise ValueError("context_update_no_change")


def _correct_schema(schema, view, why, previous):
    """Evidence belongs to this utterance. Constrain a single withdrawal's
    source on a *technical* citation repair; never rewrite the model result."""
    if not isinstance(previous, dict):
        return
    steps = previous.get("steps")
    # A malformed first attempt can itself have the wrong container types.
    if not isinstance(steps, list) or not all(isinstance(i, dict) for i in steps):
        steps = []
    if why == "context_unrelated_history":
        # Re-ask the model, retaining both clarification and local step links.
        # A retry must not reuse just one half of a contradicted history pair.
        schema["anyOf"] = [
            option for option in schema["anyOf"]
            if "follow_up" not in option["properties"]["intent"]["enum"]
        ]
        return
    if why == "context_edit_no_delta" and len(view.pending) == 1:
        from .protocol import constrain_revision

        constrain_revision(schema, view.pending[0])
        for option in schema["anyOf"]:
            props = option["properties"]
            if "new_task" in props["intent"]["enum"]:
                # The quote is immutable evidence. The classifier needs
                # the actual requested action, not the revision preamble.
                head = props["steps"]["items"]["anyOf"][0]
                if "instruction" not in head["required"]:
                    head["required"].append("instruction")
        if view.confirmable:
            from ..manifest_safety import check_confirmation

            # No parameter changed. Do not invite the model to confirm an
            # old plan unless this utterance could actually authorize it.
            try:
                check_confirmation(view.current, view.by_alias[view.confirmable])
            except ValueError:
                schema["anyOf"] = [
                    opt
                    for opt in schema["anyOf"]
                    if "confirm" not in opt["properties"]["intent"]["enum"]
                ]
    if why.startswith("context_field_evidence_missing:") and why.endswith(
        (".name", ".selection")
    ):
        from .protocol import constrain_citation

        constrain_citation(schema, view, why.partition(":")[2])
    if why.partition(":")[0] in {"context_empty_edit", "context_reused_removal"}:
        from .protocol import partition_conflict

        removed = previous.get("removed")
        if isinstance(removed, list):
            for row in removed:
                alias = row.get("id") if isinstance(row, dict) else None
                if (
                    isinstance(alias, str)
                    and alias in view.by_alias
                    and any(s.get("id") == alias for s in steps)
                ):
                    partition_conflict(schema, alias)
                    break
    new_rows = [s for s in steps if str(s.get("id", "")).startswith("n")]
    if (why == "context_reference_role_conflict" and len(steps) == 1) or (
        why == "context_reference_pair_conflict" and len(new_rows) == 1
    ):
        # It supplied one handle several times. Request one explicit
        # role, still allowing the model to abstain or omit the handle.
        prior = (new_rows or steps)[0].get("refs", {})
        if (
            isinstance(prior, dict)
            and all(isinstance(value, str) for value in prior.values())
            and (
                len(set(prior.values())) == 1
                or why == "context_reference_pair_conflict"
            )
        ):
            from .protocol import cited_operand_options

            eligible = {}
            if why == "context_reference_pair_conflict":
                eligible = cited_operand_options(view, new_rows[0])
            for option in schema["anyOf"]:
                items = option["properties"].get("steps", {}).get("items", {})
                for row in items.get("anyOf", [items]):
                    fields = row.get("properties", {})
                    references = fields.get("refs", {}).get("properties", {})
                    if references:
                        if (
                            eligible
                            and "update" in option["properties"]["intent"]["enum"]
                            and fields.get("id", {}).get("enum") == ["n1"]
                        ):
                            references = eligible
                        fields["refs"] = {
                            "anyOf": [
                                closed({k: v}, (k,)) for k, v in references.items()
                            ]
                        }
    if (
        why in {"context_quote_missing", "context_source_incomplete"}
        and len(view.current) <= 128
    ):
        if len(steps) == 1 and steps[0].get("id") == "n1" and not previous.get("quote"):
            from copy import deepcopy

            # Ask for an exact full source on a single newly introduced row.
            # If the first pass missed an action, retain the arbitrary-length
            # split alternative. Neither choice overwrites a generated row.
            variants = []
            for option in schema["anyOf"]:
                props = option["properties"]
                if not set(props["intent"]["enum"]) & {"new_task", "follow_up"}:
                    continue
                if props["steps"].get("maxItems") is not None:
                    continue
                if (
                    view.pending
                    and why == "context_source_incomplete"
                    and previous.get("intent") in props["intent"]["enum"]
                    and isinstance(steps[0].get("quote"), str)
                    and view.current.find(steps[0]["quote"]) > 0
                ):
                    # A disposition prefix can be cited separately from a
                    # fresh task. Preserve the alternative real split below.
                    prefaced = closed(
                        {
                            "intent": props["intent"],
                            "quote": {"type": "string", "const": view.current},
                            "steps": deepcopy(props["steps"]),
                        },
                        ("intent", "quote", "steps"),
                    )
                    variants.append(prefaced)
                single = deepcopy(option)
                rows = single["properties"]["steps"]
                rows["maxItems"] = 1
                rows["items"] = rows["items"]["anyOf"][0]
                rows["items"]["properties"]["quote"] = {
                    "type": "string",
                    "const": view.current,
                }
                props["steps"]["minItems"] = 2
                variants.append(single)
            schema["anyOf"][:0] = variants
        for option in schema["anyOf"]:
            props = option["properties"]
            if (
                "update" in props["intent"]["enum"]
                and not previous.get("removed")
                and sum(1 for s in steps if s.get("edit")) == 1
                and all(str(s.get("id", "")).startswith("p") for s in steps)
            ):
                for row in props["steps"]["items"].get("anyOf", ()):
                    if "edit" in row["properties"]:
                        row["properties"]["quote"] = {
                            "type": "string",
                            "const": view.current,
                        }
            if (
                "removed" in props
                and isinstance(previous.get("removed"), list)
                and previous["removed"]
                and all(
                    not i.get("edit") and str(i.get("id", "")).startswith("p")
                    for i in steps
                )
            ):
                props["removed"]["items"]["properties"]["quote"] = {
                    "type": "string",
                    "const": view.current,
                }
    if why == "context_cancel_scope_invalid":
        schema["anyOf"] = [
            s
            for s in schema["anyOf"]
            if "cancel" not in s["properties"]["intent"]["enum"]
        ]
    if why.partition(":")[0] in {
        "context_cancel_scope_invalid",
        "context_reused_removal",
    }:
        # Give disposition and new content their own evidence on the one
        # repair. The compiler still requires the actual suffix, not just
        # this quote, to be covered by the steps.
        for option in schema["anyOf"]:
            props = option["properties"]
            if not set(props["intent"]["enum"]) & {"new_task", "follow_up"}:
                continue
            option["properties"] = {
                "intent": props["intent"],
                "quote": {"type": "string", "const": view.current},
                "steps": props["steps"],
            }
            option["required"] = ["intent", "quote", "steps"]
    if why in {
        "context_reference_required",
        "context_reference_in_instruction",
        "context_reference_polarity",
        "context_private_reference_in_question",
    }:
        # If the only clause is the user's complete utterance and the model
        # leaked a live memory key into its paraphrase, ask for a typed
        # reference instead. Never promote the leaked key to a grant.
        import re

        leaked = (
            why == "context_reference_in_instruction"
            and len(steps) == 1
            and steps[0].get("quote") == view.current
            and any(
                key not in view.current and key in (view.pointers.keys() - view.candidates)
                for key in re.findall(r"(?<![A-Za-z0-9_])r[1-9]\d*(?![A-Za-z0-9_])",
                                      str(steps[0].get("instruction", "")))
            )
        )
        for s in schema["anyOf"]:
            if "follow_up" in s["properties"]["intent"]["enum"]:
                items = s["properties"]["steps"]["items"]
                head = items.get("anyOf", [items])[0]
                if "refs" in head["properties"]:
                    if leaked or why == "context_reference_required" and len(steps) == 1:
                        head["properties"].pop("instruction", None)
                    if why != "context_private_reference_in_question":
                        head["required"].append("refs")
                    from ...session.dialogue_state import DialogueState

                    if (
                        len(steps) == 1
                        and steps[0].get("quote") == view.current
                        or why == "context_private_reference_in_question"
                        and not steps
                    ) and DialogueState._exclusion_info(view.current)[0]:
                        # Enforce the compiler's polarity veto on the *retry*.
                        # Do not pick an object or write a model field.
                        ref = head["properties"]["refs"]
                        if "anyOf" in ref:
                            if "refs" not in head["required"]:
                                head["required"].append("refs")
                            ref["anyOf"] = [
                                alt
                                for alt in ref["anyOf"]
                                if "exclude" in alt["properties"]
                            ]
                        elif "exclude" in ref["properties"]:
                            # Multi-handle tables use a single object rather
                            # than one alternative per role. Apply the same
                            # negative grant, leaving the landmark optional.
                            for key in ("target", "source", "members"):
                                ref["properties"].pop(key, None)
                            ref["required"] = ["exclude"]
        if why in {"context_reference_required", "context_reference_polarity"} or leaked:
            schema["anyOf"] = [
                s
                for s in schema["anyOf"]
                if "new_task" not in s["properties"]["intent"]["enum"]
            ]


def _correction(why):
    hint = {
        "context_update_no_change": "上次输出和待办完全相同，未体现任何变化。请根据原文核对 id 顺序、增删或修订。若只借用历史对象做新动作，使用 follow_up。不能确定则澄清。",
        "context_edit_no_delta": "该角色的值与原计划完全相同。先判断动作是否改变。新动作借用旧实例时，必须用 follow_up，新步骤 n1 的 refs 填旧实例在新动作中的角色。代词必须显式回指，即使 instruction 已补全名称也不可省 refs。动作和对象都独立说清时用 new_task。quote 保留原话，instruction 去除改口语气，保留本轮对象及限定，不补旧落点，不反转方位。",
        "context_empty_edit": "edit 不得为空。撤回的 id 只放 removed，保留未改的 id 只写 id。",
        "context_reused_removal": "撤回的待办不得保留、修订或作为新目标的依赖。若取消旧目标后另有完整新要求，用 new_task，顶层 quote 写全文，steps 只列新要求。",
        "context_reference_polarity": "原文排除已选对象，但 refs 把它作为了正选。核对 exclude 或澄清所指。编号只写在 refs，instruction 保留自然语言指代，用类别名称补全省略的名词。",
        "context_new_order_invalid": "本轮新步骤 id 必须从 n1 起按执行顺序连续编号，旧 p 编号不变。",
        "context_reference_role_conflict": "同一个引用不能同时是搬运对象和落点，只给有指代的角色填 refs。",
        "context_detached_argument": "上一次把并列名词单独列为一步。把它与支配它的动词合并为一个原文 quote，保持数量和其他独立动作，按新步骤重编号。重新检查 refs，原文列明名称的对象按本句筛选。",
        "context_unrelated_history": "本轮原文明示的双方与历史编号均不相符。按本轮原文拆解 new_task，无法确定时澄清。",
        "context_reference_pair_conflict": "引用的旧主体和旧落点与本轮明确点名的新对象冲突。两方都已点名则是 new_task，不写 refs。只有一方省略时才回指那一方。",
        "context_reference_in_instruction": "步骤号和引用号只能放在结构字段。每项 quote 保留原话。instruction 不得含编号，用 refs 表明所指，未省略动作时可直接省掉 instruction。",
        "context_reference_required": "当前首步的指代没有所指。使用 follow_up 或 update 明确对应的引用和角色，不能确定就澄清。",
        "context_source_incomplete": "本页 quote 要覆盖完整原文，包括动作之前和之后的限定。单步或单项变更直接引用 current_input 全文。",
        "context_quote_missing": "每个 quote（包含 removed）仅可逐字引用本轮 current_input，不能引用 pending 中的旧文。补全内容放在 instruction。",
        "context_cancel_scope_invalid": "单独取消会丢失本轮内容。取消后另有任务时，new_task 的顶层 quote 写全文，steps 只引新动作或问题。只撤回部分待办用 update。",
        "context_forward_reference": "refs 仅可引用有效 r 或清单中已经列出的结果，未回指时不要生成 refs。",
        "context_field_evidence_missing": "字段必须逐字摘自本轮原话，不可复制 memory 中的规范名。若只是换同类中的另一件，省略 name，使用 selection。换种类才写本轮原文里的新名称。",
        "context_private_reference_in_question": "提问里使用了用户看不到的内部编号。请重新读本句。明确指定另一实例并给出动作时，使用 follow_up，refs.exclude 引用被排除者，instruction 保留同类名称。只有动作本身缺失或对象确有歧义时才需要提问，问题中只用自然称呼。",
    }.get(why.partition(":")[0], "请核对本页 id、原文引用和待办覆盖。")
    return why[:200] + "。" + hint


def _uncovered_prefix(text, draft):
    """Cite a missing leading span on the *existing* repair, never allocate it to an action."""
    if len(text) > 128 or not isinstance(draft, dict):
        return ""
    rows = draft.get("steps")
    if (
        draft.get("removed")
        or draft.get("quote")
        or not isinstance(rows, list)
        or not all(isinstance(item, dict) for item in rows)
    ):
        return ""
    cited = [row for row in rows if row.get("quote")]
    if len(cited) != 1 or cited[0].get("id") != "n1":
        return ""
    quote = cited[0]["quote"]
    if not isinstance(quote, str) or not quote.strip() or text.find(quote) <= 0:
        return ""
    prefix = text[: text.index(quote)]
    return (
        " 上次只引用了 "
        + json.dumps(quote, ensure_ascii=False)
        + "，遗漏开头 "
        + json.dumps(prefix, ensure_ascii=False)
        + "。若开头放弃旧目标而后面提出新任务，保留新步骤，另用顶层 quote 引用整句。若它只是限定或连接语，把限定包括在该项 quote 中；若是另一个动作，补齐对应步骤。"
    )


def _new_task_page(page):
    """The intent is already locked. No decision about old work remains.

    Keep the full text and consumed prefix for traceability. Give the model
    a literal citation shape, with no example cross-step result to copy.
    """
    page["rule"] = "从 remaining_input 首个任务开始。独立动作使用下面的格式，替换引文。"
    page["format"] = {"id": page["next_new_id"], "quote": "一项动作原文"}
    # Keep the actual prior decisions in Python. A new task continuation
    # needs the id and citation, not a worked example of optional links.
    page["prefix"] = {row["id"]: row["quote"] for row in page["prefix"]["steps"]}
    return (
        files("robot_agent_brain.models.prompt_templates")
        .joinpath("context_decomposition_v2_page.txt")
        .read_text(encoding="utf-8")
        .strip()
    )


def _standalone_clause(view, plan):
    """No earlier task, no omitted role and no split: preserve the user's nouns.

    Even a fluent paraphrase can accidentally narrow a family to one SKU.
    Re-decode the original citation to retain all normal authority checks.
    """
    if plan.intent == "follow_up" and len(plan.steps) == 1 and not plan.quote:
        from ...models.request_schema import EXCLUSION_CUE
        from ...semantics.action_language import evidence

        step, = plan.steps
        # An ID exclusion is already in the grant. Rephrasing it as an
        # additional descriptive exclusion would remove a second member.
        if (set(step.refs) == {"exclude"} and step.quote == view.current
                and not step.after and not step.edit and evidence(step.quote)
                and not EXCLUSION_CUE.search(step.quote)
                and EXCLUSION_CUE.search(step.instruction)):
            return replace(plan, steps=(replace(step, instruction=step.quote),))
    if (plan.intent != "new_task" or len(plan.steps) != 1 or plan.quote
            or view.pointers or view.pending or view.memory.get("recent")
            or view.memory.get("pending_question") or view.blocked):
        return plan
    step, = plan.steps
    if (step.refs or step.after or step.edit or step.quote != view.current
            or step.instruction == step.quote):
        return plan
    return decode({"intent":"new_task", "steps":[{"id":"n1", "quote":view.current}]}, view)


def _coordinated_clause(view, plan, catalog):
    """Forward a single verb and its detached arguments verbatim to U.

    Only the initial independent, unrewritten case is lossless. Never guess
    which parent an argument belongs to in a sequence or a reference graph.
    """
    from ...models.task_decomposition import isolated_constraint, nominal_fragment
    from ...semantics.action_language import evidence

    if (plan.intent != "new_task" or len(plan.steps) < 2 or plan.quote
            or any(s.refs or s.after or s.edit or s.instruction != s.quote
                   for s in plan.steps)):
        return plan
    first, *rest = plan.steps
    if not evidence(first.quote) or not all(
        isolated_constraint(s.quote) or nominal_fragment(s.quote, catalog)
        for s in rest
    ):
        return plan
    return decode({"intent": "new_task", "steps": [{"id": "n1", "quote": view.current}]}, view)


def read(provider, view):
    provider.last_decomposition_pages = pages = []
    system = _prompt(view)
    payload = _instructions(view)
    limit = 0
    correction = None
    repaired = False
    accepted = None
    draft = {}
    cursor = 0
    budget = provider.planner_max_completion_tokens
    while True:
        current = dict(payload)
        instructions = system
        if limit:
            current["page"] = {
                "max_items": limit,
                "remaining_input": view.current[cursor:],
                "prefix": accepted.model_dump() if accepted else None,
                "covered_to": cursor,
                "next_new_id": "n"
                + str(
                    1 + sum(i.id.startswith("n") for i in accepted.steps)
                    if accepted
                    else 1
                ),
                "rule": "prefix 是进度。只输出 remaining_input 从开头起的后续步骤，新 id 从 next_new_id 起。独立目标只需 id、quote。只有确实回指的角色才写 refs，一处指代只对应一个角色。相邻动作没有天然的 after 依赖。",
            }
        if correction:
            current["correction"] = _correction(correction)
            if correction.endswith(".selection"):
                current["correction"] += (
                    "更换对象并不表示要求按远近或方位筛选。没有指定新筛选条件时，只写新名称。"
                )
            if correction == "context_reference_pair_conflict" and not limit:
                # Show the model its own expansion without the conflicting
                # bindings. This is evidence for repair, not an instruction.
                expansions = [
                    row["instruction"]
                    for row in draft["steps"]
                    if row.get("instruction") and row.get("refs")
                ]
                if len(expansions) == 1:
                    current["correction"] += (
                        f"前次翻译结果是 “{expansions[0]}”。核对 references 中每个编号表示的物体。"
                        "若只省略了动作的落点，用 destination 引用旧落点。不能让编号与文字冲突。"
                    )
            if correction == "context_edit_no_delta" and not limit:
                current["unchanged_fields"] = [
                    {"id": r.get("id"), "edit": r["edit"]}
                    for r in draft.get("steps", ())
                    if r.get("edit")
                ]
                if any(
                    "ref" in fields
                    for row in current["unchanged_fields"]
                    for fields in row["edit"].values()
                ):
                    current["correction"] += (
                        '旧角色已绑定同一引用。若更换动作并复用原对象，按新角色引用，格式为'
                        '{"intent":"follow_up","steps":[{"id":"n1","quote":"本轮完整原文",'
                        '"instruction":"补全后的新动作","refs":{"新角色":"已确认的引用编号"}}]}。'
                        "搬运源用 source，落点用 destination，单目标操作用 target。"
                    )
            if correction == "context_source_incomplete" and not limit:
                current["correction"] += _uncovered_prefix(view.current, draft)
            if (
                correction.partition(":")[0]
                in {"context_forward_reference", "context_reference_role_conflict"}
                and isinstance(draft, dict)
                and draft.get("intent") == "new_task"
                and not limit
            ):
                # Reconsider whether the link exists before assigning its role.
                # A concrete handle in this correction biases independent
                # clauses toward copying a previous step's subject.
                current["correction"] += (
                    "先检查该项原文是否真的省略了对象。独立完整的子句只写 id 和 quote。"
                    "若只有一处代词，只给它代表的角色写引用。多处省略分别核对产生结果的步骤。"
                )
        current["current_input"] = view.current
        schema = wire(view, locked=accepted.intent if accepted else None, limit=limit,
                      typed_progress=True)
        if "answer_scope" in current:
            scope = dict(current["answer_scope"])
            scope["task_progress"] = scope.pop("status")
            current["answer_scope"] = scope
        if accepted and accepted.intent == "new_task":
            current = {
                "protocol": PROTOCOL,
                "page": current["page"],
                "original_input": view.current,
                **({"correction": current["correction"]} if correction else {}),
            }
            instructions = _new_task_page(current["page"])
        elif accepted and accepted.intent == "follow_up":
            current["page"]["original_input"] = view.current
            current["current_input"] = view.current[cursor:]
        if accepted and limit == 1:
            constrain_page(schema, view, accepted)
        if correction:
            _correct_schema(schema, view, correction, draft)
        attempt = {
            "covered_from": cursor,
            "page_limit": limit or None,
            "snapshot": view.stamp,
        }
        pages.append(attempt)
        start = len(provider.calls)

        def parse(raw, *, schema=schema, accepted=accepted, cursor=cursor, limit=limit):
            if isinstance(raw, dict):
                draft.clear()
                draft.update(raw)
            plan, end, done = _parse(view, raw, schema, accepted, cursor, limit)
            if done and not limit and not accepted:
                from ...models.task_decomposition import nominal_fragment
                catalog = getattr(provider, "asset_catalog_snapshot", None)
                standalone = _standalone_clause(view, plan)
                if standalone is not plan:
                    attempt["standalone_source_steps"] = plan.model_dump()["steps"]
                    plan = standalone
                whole = _coordinated_clause(view, plan, catalog)
                if whole is not plan:
                    attempt["coordinated_source_steps"] = plan.model_dump()["steps"]
                    plan = whole
                elif plan.intent == "new_task" and any(
                    nominal_fragment(s.instruction, catalog) for s in plan.steps[1:]
                ):
                    raise ValueError("context_detached_argument")
            return plan, end, done

        try:
            plan, end, done = provider._call(
                STAGE,
                instructions,
                prompt_payload(current),
                schema,
                parse,
                max_completion_tokens=budget,
                response_format="json_schema",
                retry_index=sum(
                    1
                    for p in pages[:-1]
                    if p["covered_from"] == cursor and p.get("failure")
                ),
                retry_reason=correction,
            )
        except QwenProviderError as exc:
            attempt["failure"] = exc.code
            if exc.code == "model_output_truncated" or "model_output_truncated" in str(
                exc
            ):
                attempt["failure"] = "model_output_truncated"
                if limit == 1:
                    raise QwenProviderError(
                        "context_decomposition_output_truncated",
                        code="context_decomposition_output_truncated",
                    ) from exc
                limit = max(
                    1, limit // 2 if limit else min(len(view.current), budget // 100)
                )
                correction = "model_output_truncated:缩短本页，遵守 page.max_items。"
                continue
            if (
                isinstance(exc.__cause__, ValueError)
                or exc.code == "model_output_not_json"
            ):
                why = str(exc.__cause__ or exc.code).splitlines()[0]
                if not why.startswith("context_"):
                    why = "context_schema_invalid"
                attempt["failure"] = why
                if not repaired and why != "context_page_no_progress":
                    correction = why[:200]
                    repaired = True
                    continue
                raise ValueError(why) from exc
            raise
        finally:
            attempt["calls"] = [dict(c) for c in provider.calls[start:]]
        attempt.update(
            covered_to=end,
            intent=plan.intent,
            steps=plan.model_dump().get("steps", [])[
                len(accepted.steps) if accepted else 0 :
            ],
        )
        if done:
            return plan
        cursor, accepted, correction = end, plan, None
