"""Immutable, local edit operands. A receipt proves identity, never a new action."""

from __future__ import annotations

from dataclasses import dataclass

from edit46 import objects, unpainted
from geometry_r3 import CURRENT
from paths46 import digest, read

from robot_agent_brain.context_v3.projection import present, resolve
from robot_agent_brain.scene.component_access import SceneIndex
from robot_agent_brain.web.protocol import validate_web_scene


@dataclass(frozen=True)
class Member:
    alias: str
    entity: int
    kind: str
    asset: str
    exclude: bool = False


def receipt(lab):
    """Under the local session lock, dereference the last published edit only."""
    root = lab.current.parent
    marker = root / "dialogue48.json"
    if not marker.is_file():
        return None
    key = read(marker)["key"]
    path = root / "requests" / digest(key) / "receipt.json"
    if not path.is_file():
        return None
    row = read(path)
    state = read(lab.current)
    if (
        row["session"] == lab.sid
        and row["request"] == key
        and row["published_revision"] == state["revision"]
        and row["after"] == state["scene"] == lab.world.world()
        and row["commits"] == 1
        and row["result"].get("outcome") == "scene_updated"
        and not row["result"].get("executed")
    ):
        return row
    return None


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
    row = receipt(ctx.hook.lab)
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
        if original and original.entity in old and original.entity != changed:
            result["original_reference"] = original
        return result
    focus = member("focus")
    if not focus or focus.entity != changed or changed not in old:
        return {}
    ctx.trace["producer_operation"] = step["operations"][0]
    result = {"same_subject": focus}
    if step["operations"] == ["update_properties"] and unpainted(
        old[changed]
    ) == unpainted(new[changed]):
        # A previous colour may be replaced, but an old selection colour is
        # not a filter on the newly painted instance.
        ctx.trace["revisable_field"] = "color"
    pool = group(before, after, changed, focus.asset)
    remaining = [n for n in pool if n != changed]
    ctx.trace["scope_set"] = {
        "candidates": pool,
        "selected": [changed],
        "remaining": remaining,
    }
    if len(remaining) == 1:
        # A noun may designate several OLS styles. Do not silently narrow
        # the user's stated family to just the style of the last result.
        ledger = CURRENT.get()
        if ledger:
            for noun in ledger.nouns:
                matches = {m.metadata_ref for m in ledger.names.options(noun.key)}
                if outside_family(idx, matches, pool):
                    ctx.trace["ambiguous_complement"] = True
                    return {}
        other = present(ctx.session, view.owner, remaining)
        if other and other.kinds == (focus.kind,):
            result["other_member"] = Member(
                focus.alias, remaining[0], focus.kind, focus.asset, True
            )
    return result
