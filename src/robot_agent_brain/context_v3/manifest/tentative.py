"""An incomplete revision is evidence, never a second active task.

Only a field edit on a pending identity can wait for another argument.
Neither a new effect nor a withdrawal can be approved by answering a
different question. Unchecked alias tokens never cross snapshots.
"""

from __future__ import annotations

from dataclasses import replace

from ...web.protocol import digest
from .diff import compile_plan, decode
from .protocol import Item, Manifest
from .runtime import Run
from .state import identity


def basis(session, view):
    return identity(
        view.owner,
        view.state.goal_id,
        str(view.state.revision),
        digest(session.scene) if session.scene is not None else "",
        *(p.model_dump_json() for p in view.pending),
    )


def _patches(decision):
    return {i.id: i for i in decision.steps if i.edit}


def remember(session, run):
    gap = run.decision.missing
    if not gap:
        return
    issue = run.unresolved
    view = run.snapshot
    issue.waiting_for = (view.by_alias[gap["id"]].key, gap["role"])
    if run.decision.removed or any(
        i.id not in view.by_alias for i in run.decision.steps
    ):
        return
    edits = _patches(run.decision)
    if not edits:
        return
    # Only literal edits are portable. An r alias is local to one view.
    for item in edits.values():
        for delta in item.edit.values():
            if {"ref", "undo"} & delta.keys() or delta.get("exclude") in view.pointers:
                return
    issue.basis = basis(session, view)


def overlay(session, run, verify):
    view = run.snapshot
    issue = view.state.unresolved
    if run.decision.intent != "update" or not (
        issue and issue.basis and issue.waiting_for
    ):
        return view, None
    if issue.basis != basis(session, view):
        raise ValueError("context_reference_stale")
    uid, role = issue.waiting_for
    if not any(
        i.id in view.by_alias and view.by_alias[i.id].key == uid and role in i.edit
        for i in run.decision.steps
    ):
        raise ValueError("context_goal_ambiguous")
    # Restore evidence under its original utterance, not a paraphrase of
    # the answer. Validate again from the current, unchanged typed draft.
    prior = replace(view, current=issue.text, turn=issue.turn)
    patch = decode({k: v for k, v in issue.candidate.items() if k != "protocol"}, prior)
    edits = _patches(patch)
    if not edits.keys() <= {i.id for i in run.decision.steps}:
        raise ValueError("context_goal_ambiguous")
    decision = Manifest(
        "update", tuple(edits.get(k, Item(k)) for k in prior.by_alias), quote=issue.text
    )
    scratch = Run(prior, decision=decision)
    staged = scratch.program = compile_plan(prior, decision)
    for part in staged.actions:
        if part.key in staged.edits:
            verify(session, scratch, part)
    return replace(
        view, by_alias=dict(zip(prior.by_alias, staged.actions, strict=True))
    ), staged


def include(plan, staged):
    if staged is None:
        return
    for part in plan.actions:
        fields = staged.revision.changed.get(part.key)
        if not fields:
            continue
        # One accepted revision, irrespective of how many turns it took
        # to obtain the missing evidence. The latest explicit field wins.
        part.origin.revision = staged.prior(part.key).origin.revision + 1
        changed = plan.revision.changed.get(part.key, [])
        plan.revision.changed[part.key] = list(dict.fromkeys(fields + changed))
