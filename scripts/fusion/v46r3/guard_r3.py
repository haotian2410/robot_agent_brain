"""Carry existing constraints across the fallback boundary.

Use only the resolved edit and this turn's literal evidence, inside the private
transaction. No authority to choose an alternative target or create a new edit.
"""

from __future__ import annotations

from dataclasses import asdict
from geometry_r3 import CURRENT, use_ledger, check_metric, empty_check
from guarded46 import GuardedLab
from roles_r3 import Ledger, hex_of
from runtime46 import Dual
from edit46 import props, objects
from robot_agent_brain.scene.component_access import SceneIndex
from robot_agent_brain.scene.colors import (
    ColorEvidenceResolver,
    instance_color_evidence,
)
from robot_agent_brain.web.protocol import validate_web_scene

ISSUES = {
    "unconfirmed_color": (
        "没有足够的颜色证据确认指定物体，请补充位置或选择具体对象。",
        "I can't verify the specified color. Please give a location or select an object.",
    ),
    "unconfirmed_exclusion": (
        "无法确认要排除的上一个物体，请指明这次要操作哪个。",
        "Which object should I select and which one should I exclude?",
    ),
    "unconfirmed_empty": (
        "无法确认指定容器为空，请说明参照物。",
        "I can't verify an empty container. Please identify the reference.",
    ),
    "unconfirmed_position": (
        "无法按指定位置完成，请确认参考系、坐标和单位或更换空位。",
        "Please check the requested frame, coordinates and units, or choose another free point.",
    ),
    "unconfirmed_target": (
        "无法唯一核对指定实例，场景未更改。",
        "I couldn't verify the target. The scene is unchanged.",
    ),
}


class WithEvidence(Dual):
    def __call__(self, service, session, request, view):
        ledger = CURRENT.get()
        if ledger is not None and not view.fresh and not request.new_task:
            ledger.evidence_ids = tuple(
                dict.fromkeys(
                    n
                    for alias, p in view.pointers.items()
                    if alias not in view.candidates
                    and p.scene_id == request.scene["scene_id"]
                    for n in p.ids
                )
            )
        return super().__call__(service, session, request, view)


def colors_in_scene(index, binder, ids, word):
    query = hex_of(word)
    for n in ids:
        ev = instance_color_evidence(index, index.object(n), binder.assets)
        if (
            ev
            and (ev[1] or not word.startswith("#"))
            and any(c[: len(query)] == query for c in ev[0])
        ):
            return True
    return False


def verify_assigned_colors(ledger, binder, index, after, targets, refs, created):
    """Use pre-edit evidence for selectors, post-edit evidence only for effects.

    A new item and its landmark may refer to the very same asset. Looking
    up the name again across both instances would discard the role binding.
    """
    primary = created if ledger.attributed_operation == "add" else targets
    groups = {"target": primary, "reference": refs, "paint": primary}
    projected = None
    evidence = []
    ledger.trace["role_color_checks"] = evidence
    for claim in ledger.color_claims:
        ids = groups[claim.binding]
        is_effect = claim.binding == "paint" or (
            claim.binding == "target" and bool(created)
        )
        if is_effect and projected is None:
            projected = SceneIndex(validate_web_scene(after))
        idx = projected if is_effect else index
        proof = dict(
            **asdict(claim), ids=sorted(ids), frame="after" if is_effect else "before"
        )
        evidence.append(proof)
        if len(ids) != 1:
            return "unconfirmed_target"
        (n,) = ids
        if idx.metadata_ref(n) not in {
            m.metadata_ref for m in binder.names.options(claim.name)
        }:
            return "unconfirmed_target"
        proof["confirmed"] = colors_in_scene(idx, binder, ids, claim.literal)
        if not proof["confirmed"]:
            return "unconfirmed_color"
    return None


def verify_constraints(ledger, binder, row):
    """Constrain staged edits even if U omitted a role after the fast path declined."""
    before, after = row["before"], row["after"]
    old, new = objects(before), objects(after)
    changed = {n for n in old if n not in new or new[n] != old[n]}
    ev = ledger.passed_plan
    metric = ledger.metrics.metric
    if ledger.metrics.issue and ledger.metrics.issue != "multiple_distances":
        return "unconfirmed_position"
    if not ev:
        return (
            "unconfirmed_target"
            if (
                ledger.others
                or ledger.exclusions
                or ledger.colors
                or ledger.empty
                or metric.point
                or metric.length
                or metric.touching
            )
            else None
        )
    plan, sc, result = ev
    index = SceneIndex(sc)
    oldids = {o.object_id_in_scene for o in sc.objects}
    created = set(result.created_object_ids)
    chosen = set(result.focus_object_ids) | set(result.deleted_object_ids)
    refs = {
        k
        for op in plan.operations
        for k in result.entity_bindings.get(op.reference, ())
    }
    if old:
        rendered = changed
    else:
        rendered = chosen - created
    targets = rendered & oldids
    # Every restrictive color in the emitted plan must be a fact for its
    # resolved instances. The selector ordinarily treats it as a preference.
    color_resolver = ColorEvidenceResolver(binder.assets)
    for obj in plan.entities:
        if not obj.color:
            continue
        ids = set(result.entity_bindings.get(obj.entity_id, ()))
        if obj.entity_id in {
            op.target for op in plan.operations if op.operation == "remove"
        }:
            ids.update(result.deleted_object_ids)
        if any(
            color_resolver.matches(obj.color, index.object(n), index) is not True
            for n in ids & oldids
        ):
            return "unconfirmed_color"
    if ledger.exclusions and targets:
        # An explicit exception must already have been resolved by the planner.
        # An ad hoc difference against every other object is not adequate proof.
        omitted = {n for obj in plan.entities for n in obj.exclude_scene_object_ids}
        if (
            not omitted
            or not omitted.issubset(oldids)
            or not targets.isdisjoint(omitted)
        ):
            return "unconfirmed_exclusion"
    if ledger.others and targets:
        # Compare only prior granted instances belonging to the same asset
        # family. A singular object in a fresh scene cannot fulfill 'other'.
        for n in targets:
            family = {index.metadata_ref(n)}
            for mention in ledger.nouns:
                ids = {m.metadata_ref for m in binder.names.options(mention.key)}
                if index.metadata_ref(n) in ids:
                    family = ids
                    break
            prior = [
                p
                for p in ledger.evidence_ids
                if p in oldids and index.metadata_ref(p) in family
            ]
            if not prior or prior[0] in targets:
                return "unconfirmed_exclusion"
    # Unresolved old colors may never become matching evidence by applying
    # the requested new paint first. Pair each qualifier with its old owner.
    if (
        ledger.colors
        and len(plan.operations) == 1
        and (
            ledger.trace["lane"] != "edit"
            or any(c.key.startswith("#") for c in ledger.colors)
        )
    ):
        op = plan.operations[0]
        affected = targets | refs
        paint = op.properties.get("color")
        unresolved = ledger.colors
        # Translation and relative placement compile the same semantic move.
        # Keep the original object and landmark bindings for both wire forms.
        family = (
            "move" if op.operation in ("move_relative", "translate") else op.operation
        )
        if ledger.color_claims and ledger.attributed_operation == family:
            problem = verify_assigned_colors(
                ledger, binder, index, after, targets, refs, created
            )
            if problem:
                return problem
            unresolved = ()
        for c in unresolved:
            owner = next((m for m in ledger.nouns if m.start >= c.end), None)
            check = affected
            if owner is not None:
                refs_in_clause = {
                    m.metadata_ref for m in binder.names.options(owner.key)
                }
                check = {n for n in affected if index.metadata_ref(n) in refs_in_clause}
            if (
                owner is not None
                and check
                and colors_in_scene(index, binder, check, c.key)
            ):
                continue
            if paint and (owner is None or op.operation == "add" and not check):
                if hex_of(c.key) == hex_of(paint):
                    continue
            if (
                owner is None
                and op.operation != "update_properties"
                and colors_in_scene(index, binder, check, c.key)
            ):
                continue
            if (
                op.operation == "add"
                and not check
                and any(
                    (
                        props(new[n], "MeshRenderer").get("forceOverrideColor") or ""
                    ).upper()
                    == hex_of(c.key)
                    for n in created
                    if n in new
                )
            ):
                continue
            return "unconfirmed_color"
    if ledger.empty and len(plan.operations) == 1:
        for mark in ledger.empty:
            noun = next((m for m in ledger.nouns if m.start >= mark.end), None)
            if not noun:
                return "unconfirmed_empty"
            options = {
                a.metadata_ref
                for a in binder.names.options(noun.key)
                if a.category == "container" and a.can_place
            }
            projected = validate_web_scene(after)
            idx = SceneIndex(projected)
            candidates = [
                k
                for k in (targets | refs | created)
                if k in new and idx.metadata_ref(k) in options
            ]
            if len(candidates) != 1:
                return "unconfirmed_empty"
            try:
                empty_check(binder, projected, idx, candidates[0])
            except (ValueError, LookupError):
                return "unconfirmed_empty"
    if metric.point or metric.touching or metric.length:
        if len(plan.operations) != 1 or len(chosen) != 1:
            return "unconfirmed_position"
        op = plan.operations[0]
        n = next(iter(chosen))
        if n not in new or (
            not metric.point
            and not metric.touching
            and op.operation != "translate"
            and not metric.basis
        ):
            return "unconfirmed_position"
        if metric.point and op.operation not in ("move_relative", "add"):
            return "unconfirmed_position"
        if metric.length and op.operation != "translate" and not op.placement_offset:
            return "unconfirmed_position"
        check_metric(
            binder,
            before,
            after,
            n,
            next(iter(refs), None),
            metric,
            op.relation,
            op.direction,
        )
    return None


class LocalLab(GuardedLab):
    def turn(self, text, *, hook=None, **kwargs):
        if not isinstance(hook, WithEvidence):
            return super().turn(text, hook=hook, **kwargs)
        ledger = Ledger(text, hook.engine.names, hook.trace)
        with use_ledger(ledger):
            return super().turn(text, hook=hook, **kwargs)

    def reject_staged(self, row, hook):
        reject = super().reject_staged(row, hook)
        ledger = CURRENT.get()
        if reject or ledger is None or not row["commits"]:
            return reject
        tr = hook.trace
        if ledger.others or ledger.exclusions:
            tr["prior_object_grants"] = ledger.evidence_ids
        if (
            ledger.metrics.metric.point
            or ledger.metrics.metric.length
            or ledger.metrics.metric.touching
        ):
            tr["placement_evidence"] = asdict(ledger.metrics.metric)
        if tr.get("lane") == "edit" and not any(
            c.key.startswith("#") for c in ledger.colors
        ):
            # The exact binding and geometric fence already checked the typed
            # quick plan against the outgoing candidate. Do not parse twice.
            return None
        try:
            issue = verify_constraints(ledger, hook.engine.binder, row)
        except (ValueError, LookupError) as exc:
            tr["evidence_error"] = str(exc)[:250]
            issue = (
                "unconfirmed_position"
                if tr.get("placement_evidence")
                else "unconfirmed_target"
            )
        if not issue:
            return None
        tr["blocked_by_evidence"] = issue
        response = self._denied_result(row)
        message = ISSUES[issue][str(response.get("response_language")).startswith("en")]
        response.update(
            reply=message,
            clarification_question=message,
            error=dict(code=issue, message=message),
        )
        return response
