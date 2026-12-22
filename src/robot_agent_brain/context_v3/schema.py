"""A closed JSON grammar for C+D. No domain, executable IDs or scene fields."""

from __future__ import annotations

from .contracts import ROLES, Snapshot, unbound_segment


def _object(**properties):
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": properties,
        "required": list(properties),
    }


def _value(choices):
    return {"type": "string", "enum": list(choices)}


def _intent(*choices, **fields):
    return _object(intent=_value(choices), **fields)


TEXT = {"type": "string", "minLength": 1}


def _steps(handles, *, limit, allow_completion):
    # Concrete step references are validated against earlier steps after
    # source coverage. A future step cannot authorize an operation.
    item = _object(source_text=TEXT)
    props = item["properties"]
    if allow_completion:
        props["instruction"] = TEXT
    if handles:
        # Each pointer has at most one role. A model cannot use one
        # object as both ends of the same transfer.
        props["references"] = {
            "type": "object",
            "additionalProperties": False,
            "properties": {key: _value(ROLES) for key in handles},
        }
    return {"type": "array", "minItems": 1, "items": item, **({"maxItems": limit} if limit else {})}


def _actions(choices, handles, *, complete, limit, covered):
    # Encode arity in the grammar, before token generation. On the first
    # page a one-item plan has no possible intra-message edge. Giving the
    # model an unbounded edge here led to invented step identifiers.
    if not covered:
        yield _intent(*choices, steps=_steps(handles, limit=1, allow_completion=complete))
        if limit == 1:
            return
    steps = _steps(handles, limit=limit, allow_completion=complete)
    if not covered:
        steps["minItems"] = 2
    root = _intent(*choices, steps=steps)
    if covered and limit == 1:
        # The consumer is unambiguously the next step. Repeating its
        # index and edge metadata can by itself exhaust a small page.
        root["properties"]["via"] = {
            "type": "object",
            "additionalProperties": False,
            "properties": {role: {"type": "integer", "minimum": 1, "maximum": covered} for role in ROLES},
        }
        yield root
        return
    root["properties"]["links"] = {
        "type": "array",
        "minItems": 1,
        "items": _object(
            step={"type": "integer", "minimum": max(2, covered + 1)},
            from_step={"type": "integer", "minimum": 1},
            role=_value(ROLES),
        ),
    }
    yield root


def wire(
    snapshot: Snapshot, *, locked=None, limit=None, covered=0, verbatim_new=False, needs_reference=False
):
    """The model chooses among authorized actions. No default change kind."""
    options = []
    if locked is None:
        options.extend([_intent("cancel", "status"), _intent("clarify", question=TEXT)])
        if not snapshot.fresh and snapshot.patches and not snapshot.blocked:
            changes = [
                _object(field=_value([key]), value=spec, quote=_value([snapshot.current]))
                for key, spec in snapshot.patches.items()
            ]
            options.append(_intent("continue", "revise", change={"anyOf": changes}))

    if locked in (None, "new_task") and not needs_reference:
        options.extend(
            _actions(
                ("new_task",),
                (),
                covered=covered,
                complete=bool(
                    not verbatim_new and snapshot.memory.get("recent_tasks") and not snapshot.fresh
                ),
                limit=limit,
            )
        )
    contextual = []
    if not snapshot.fresh:
        if snapshot.pending:
            contextual.extend(["continue", "revise", "append"])
        if not snapshot.pending and (
            snapshot.pointers
            or snapshot.memory.get("recent_tasks")
            or snapshot.memory.get("pending_question")
        ):
            contextual.append("follow_up")
    if locked is not None:
        contextual = [intent for intent in contextual if locked == intent]
    if "revise" in contextual and not covered and unbound_segment(snapshot.pending) > 1:
        contextual.remove("revise")
        for branch in _actions(
            ("revise",), tuple(snapshot.pointers), complete=True, limit=limit, covered=0
        ):
            properties = branch["properties"]
            branch["properties"] = dict(
                intent=properties.pop("intent"), replace_scope=_value(("first", "segment")), **properties
            )
            branch["required"].append("replace_scope")
            options.append(branch)
    if contextual:
        options.extend(
            _actions(contextual, tuple(snapshot.pointers), complete=True, limit=limit, covered=covered)
        )
    if not options:
        raise ValueError("context_decomposition_unsupported_intent")
    if needs_reference and snapshot.pointers:
        # A retry cannot resolve an instance by merely spelling out its
        # class. Only constrain the single-step variant: a later clause
        # in the multi-step variant can legitimately be independent.
        for branch in options:
            steps = branch["properties"].get("steps")
            if not steps or steps.get("maxItems") != 1:
                continue
            item = steps["items"]
            refs = item["properties"].get("references")
            if refs:
                item["required"].append("references")
                refs["minProperties"] = 1
                if len(snapshot.pointers) == 1:
                    refs["required"] = list(snapshot.pointers)
    return {"anyOf": options}
