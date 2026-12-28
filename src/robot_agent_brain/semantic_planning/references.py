"""Immutable, local edit operands. A receipt proves identity, never a new action."""

from __future__ import annotations

from dataclasses import dataclass

from robot_agent_brain.context_v3.projection import present, resolve
from robot_agent_brain.scene.component_access import SceneIndex
from robot_agent_brain.web.protocol import validate_web_scene

from .binding import objects, unpainted
from .geometry import CURRENT


@dataclass(frozen=True)
class Member:
    alias: str
    entity: int | None
    kind: str
    asset: str
    exclude: bool = False
    candidates: tuple[int, ...] = ()


def outside_family(idx, matches, pool):
    """Metadata refs are only unique inside the asset namespace."""
    return any(
        idx.metadata_type(o.object_id_in_scene) == "model"
        and idx.metadata_ref(o.object_id_in_scene) in matches
        and o.object_id_in_scene not in pool
        for o in idx.semantic_objects()
    )


def group(before, after, subject, metadata):
    """Freeze the exact asset family, never widen to a tag or a new arrival."""

    def members(doc):
        index = SceneIndex(validate_web_scene(doc))
        return frozenset(
            o.object_id_in_scene
            for o in index.semantic_objects()
            if index.metadata_type(o.object_id_in_scene) == "model"
            and index.metadata_ref(o.object_id_in_scene) == metadata
        )

    pool = members(before)
    if subject not in pool or pool != members(after):
        return ()
    return tuple(sorted(pool))


def project(ctx, view):
    """Keep roles tied to one producer. The original snapshot is not reinterpreted."""
    if (
        view.fresh
        or view.pending
        or view.candidates
        or view.blocked
        or view.state.blocked
        or view.state.unresolved
        or view.state.owner != view.owner
    ):
        return {}
    recent = view.memory.get("recent", [])
    if (
        not recent
        or recent[-1].get("turns_ago") != 1
        or recent[-1]["outcome"] != "scene_updated"
    ):
        return {}
    steps = recent[-1].get("steps", ())
    if len(steps) != 1 or len(steps[0].get("operations", ())) != 1:
        return {}
    row = ctx.last_edit
    if not row:
        return {}
    before, after = row["before"], row["after"]
    old, new = objects(before), objects(after)
    delta = {i for i in old.keys() | new if old.get(i) != new.get(i)}
    if len(delta) != 1:
        return {}
    (changed,) = delta
    if changed not in new:
        return {}
    idx = SceneIndex(ctx.session.scene)
    step = steps[0]
    roles = step.get("roles", {})

    def member(label):
        alias = roles.get(label)
        ptr = view.pointers.get(alias)
        if not ptr or len(ptr.ids) != 1 or ptr.hand:
            return None
        (n,) = resolve(ctx.session, view.owner, ptr)
        asset = idx.metadata_ref(n)
        if not asset or idx.metadata_type(n) != "model":
            return None
        return Member(alias, n, ptr.kinds[0], asset)

    if step["operations"] == ["add"] and changed not in old:
        created, original = member("created_set"), member("reference")
        if not created or created.entity != changed:
            return {}
        result = {"newly_created": created}
        if (
            original
            and original.kind != "table"
            and original.entity in old
            and original.entity != changed
        ):
            result["original_reference"] = original
        return result
    focus = member("focus")
    if not focus or focus.entity != changed or changed not in old:
        return {}
    ctx.details["producer_operation"] = step["operations"][0]
    result = {"same_subject": focus}
    if step["operations"] == ["update_properties"] and unpainted(
        old[changed]
    ) == unpainted(new[changed]):
        # A previous colour may be replaced, but an old selection colour is
        # not a filter on the newly painted instance.
        ctx.details["revisable_field"] = "color"
    pool = group(before, after, changed, focus.asset)
    remaining = [n for n in pool if n != changed]
    ctx.details["scope_set"] = {
        "candidates": pool,
        "selected": [changed],
        "remaining": remaining,
    }
    ledger = CURRENT.get()
    if len(remaining) == 1 or (remaining and ledger and ledger.others):
        # A noun may designate several OLS styles. Do not silently narrow
        # the user's stated family to just the style of the last result.
        if ledger:
            for noun in ledger.nouns:
                matches = {m.metadata_ref for m in ledger.names.options(noun.key)}
                if outside_family(idx, matches, pool):
                    ctx.details["ambiguous_complement"] = True
                    return {}
        other = present(ctx.session, view.owner, remaining)
        if other and len(remaining) == 1 and other.kinds == (focus.kind,):
            result["other_member"] = Member(
                focus.alias, remaining[0], focus.kind, focus.asset, True
            )
        elif (
            other
            and len(remaining) > 1
            and ledger
            and ledger.others
            and set(other.kinds) == {focus.kind}
            and set(other.ids) == set(remaining)
        ):
            # Negative reference plus an unresolved candidate set. Never
            # select the first ID or authorize a write from a plural match.
            result["other_member"] = Member(
                focus.alias, None, focus.kind, focus.asset, True, tuple(remaining)
            )
    return result
