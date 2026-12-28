"""Compile an entire turn against one revision. No old action is implied by omission."""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace

from ...models.task_decomposition import _separator
from ..contracts import Pending, SourceField, StepOrigin
from .protocol import Item, Manifest, menu, validate, wire
from .state import OUTPUTS, Revision, identity
from .view import View


@dataclass
class Program:
    view: View
    manifest: Manifest
    revision: Revision
    actions: list[Pending]
    aliases: dict[str, str]
    edits: dict[str, dict] = field(default_factory=dict)
    spans: dict[str, tuple[int, int]] = field(default_factory=dict)
    required_results: dict[str, set[str]] = field(default_factory=dict)

    def assignment(self, uid):
        return next(i for i in self.manifest.steps if self.aliases[i.id] == uid)

    def prior(self, uid):
        return self.view.by_alias.get(self.assignment(uid).id)

    def source(self, uid):
        item = self.assignment(uid)
        return item.quote or self.manifest.quote or self.view.current


def _evidence(text, s, *, start=0):
    at = text.find(s, start)
    if not s.strip() or at < 0:
        raise ValueError("context_quote_missing")
    return at, at + len(s)


def _local_plural_modifier(item, view, match):
    """A modifier of an explicit pair needs no cross-turn permission.

    Check only literal evidence, never bind a member here. Keep new actions,
    ambiguous aliases and rewritten clauses behind the original guard.
    """
    from ...semantics.action_language import evidence
    from ...semantics.noun_index import term_spans

    if not view.current_terms or item.instruction != item.quote:
        return False
    words = {word.casefold(): names for word, names in view.current_terms}
    prefix = item.quote[:match.start()]
    mentions = list(term_spans(prefix, words))
    if len(mentions) < 2:
        return False
    names = [words.get(m[0].casefold(), ()) for m in mentions]
    if any(len(n) != 1 for n in names) or len(set(names)) < 2:
        return False
    return bool(evidence(prefix)) and not evidence(item.quote[mentions[-1].end():])


def instruction_handles(text):
    return re.findall(
        r"(?<![a-zA-Z0-9_])(?:r[1-9]\d*|[np][1-9]\d*(?:\.[a-z_]+)?)(?![a-zA-Z0-9_])",
        text,
    )


def _reference_scope(item, view, initial):
    # A handle is not free text. It must travel in the typed channel and be
    # validated at binding time. Allow literal labels supplied by the user.
    for handle in instruction_handles(item.instruction):
        if handle not in item.quote:
            raise ValueError("context_reference_in_instruction")
    if initial and view.pointers.keys() - view.candidates:
        # An independent statement cannot inherit a pronoun's identity
        # implicitly. The verifier never chooses the referent or the route.
        from ...session.dialogue_state import DialogueState

        if item.refs:
            # A complement cannot positively select the old subject.
            # This rejects an inconsistent grant; it never chooses an
            # alternative subject or passes an inferred role downstream.
            if (
                DialogueState._exclusion_info(item.quote)[0]
                and ("exclude" not in item.refs
                     or item.refs.keys() & {"target", "source", "members"})
            ):
                raise ValueError("context_reference_polarity")
        elif DialogueState._exclusion_info(item.quote)[0]:
            # A complement needs a negative grant just as a pronoun needs a
            # positive one. Otherwise U can only see the entire inventory.
            raise ValueError("context_reference_required")
        elif DialogueState.PRONOUN_SINGULAR.search(item.quote) or any(
            not _local_plural_modifier(item, view, match)
            for match in DialogueState.PRONOUN_PLURAL.finditer(item.quote)
        ):
            raise ValueError("context_reference_required")
    # A duplicated positive/negative handle needs a polarity repair first.
    if len(set(item.refs.values())) != len(item.refs):
        # A result *set* can supply two distinct operands, e.g. two named
        # members of one addition. Binding must prove disjoint selections.
        if (set(item.refs) in ({"target", "reference"}, {"source", "reference"})
                and re.fullmatch(r"n[1-9]\d*\.created_set", item.refs["reference"])):
            return
        raise ValueError("context_reference_role_conflict")


def decode(raw, view, *, schema=None):
    validate(raw, schema or wire(view))
    if raw["intent"] == "task_progress":
        return Manifest("status")
    text = view.current
    if raw["intent"] == "confirm":
        if not view.confirmable or list(view.by_alias) != [view.confirmable]:
            raise ValueError("context_reuse_not_authorized")
        # The entire utterance confirms the one bound, unexecuted plan.
        # No action, participant or argument can be supplied on this branch.
        return Manifest(
            "update", (Item(view.confirmable),), quote=text, confirmation=True
        )
    removed = {}
    top = raw.get("quote", "")
    if top:
        _evidence(text, top)
    for r in raw.get("removed", ()):
        if r["id"] in removed:
            raise ValueError("context_duplicate_step:" + r["id"])
        _evidence(text, r["quote"])
        removed[r["id"]] = r["quote"]
    rows = []
    consumed = set()
    for data in raw.get("steps", ()):
        k = data["id"]
        if k in consumed:
            raise ValueError("context_duplicate_step:" + k)
        consumed.add(k)
        item = Item(**{**data, "after": tuple(data.get("after", ()))})
        if item.quote:
            # Two identical source clauses consume different occurrences
            # where present. A single citation may also cover coordinated changes.
            span = _evidence(text, item.quote)
            occurrences = [i.span for i in rows if i.quote == item.quote]
            if occurrences and text.find(item.quote, occurrences[-1][1]) >= 0:
                span = _evidence(text, item.quote, start=occurrences[-1][1])
            item = replace(item, span=span)
        if k.startswith("n"):
            if not item.quote or not (item.instruction or item.quote).strip():
                raise ValueError("context_empty_step")
            item = replace(item, instruction=item.instruction or item.quote)
            _reference_scope(
                item, view, k == "n1" and raw["intent"] in {"new_task", "follow_up"}
            )
        elif "edit" in data:
            if not item.edit or any(not patch for patch in item.edit.values()):
                raise ValueError("context_empty_edit")
        rows.append(item)
    if gap := raw.get("missing"):
        if gap["role"] not in menu(view.by_alias[gap["id"]], view.state):
            raise ValueError("context_field_not_editable:" + gap["role"])
    return Manifest(
        raw["intent"],
        tuple(rows),
        removed,
        top,
        raw.get("question"),
        missing=raw.get("missing"),
    )


def coverage(text, manifest):
    """Endpoint before the first unaccounted non-separator token."""
    ranges = [i.span for i in manifest.steps if i.span]
    ranges.extend(_evidence(text, q) for q in manifest.removed.values())
    if manifest.quote:
        start, end = _evidence(text, manifest.quote)
        if manifest.intent in {"new_task", "follow_up"} and ranges:
            # A global citation may cover a preface (e.g. withdraw the old
            # plan first). It cannot advance paged progress past a new
            # action. A complete top quote must not hide an omitted tail.
            end = min(end, min(a for a, _ in ranges))
        if end > start:
            ranges.append((start, end))
    cursor = 0
    for a, b in sorted(ranges):
        if a > cursor and not _separator.fullmatch(text[cursor:a]):
            break
        cursor = max(cursor, b)
    return len(text) if cursor and _separator.fullmatch(text[cursor:]) else cursor


def _member_name(view, p, role, value, quote):
    """Recognize a catalog identifier only when it is a unique citation.

    Never grant a wider category, choose among variants, or remove a
    member just because its name appears in the *previous* proposal.
    """
    ptr = p.roles.get(role)
    if not ptr or len(ptr.ids) < 2 or ptr.kinds.count(value) != 1:
        return False
    names = {
        name
        for phrase, candidates in view.member_terms
        if phrase in quote
        for name in candidates
    }
    return names == {value}


def _check_fields(view, p, item):
    allowed = menu(p)
    for role, values in item.edit.items():
        if not values or role not in allowed or not set(values) <= set(allowed[role]):
            raise ValueError("context_field_not_editable:" + role)
        if "undo" in values and len(values) > 1 or "ref" in values and "name" in values:
            raise ValueError("context_field_conflict:" + role)
        for key, value in values.items():
            if key in {"name", "paint", "color", "distance", "exclude"}:
                if key == "exclude" and re.fullmatch(r"r[1-9]\d*", value):
                    continue
                if key == "exclude" and _member_name(view, p, role, value, item.quote):
                    continue
                if not value.strip() or value.casefold() not in item.quote.casefold():
                    raise ValueError(f"context_field_evidence_missing:{role}.{key}")
            if key == "count" or (key == "selection" and value == "all"):
                from ..manifest_safety import count_attested

                if not count_attested(item.quote, value):
                    raise ValueError(f"context_field_evidence_missing:{role}.{key}")
            if key == "distance":
                from ...contracts.measured_length import quoted_length

                try:
                    quoted_length(value)
                except ValueError:
                    raise ValueError("context_distance_unit_invalid") from None


def check_delta(view, item):
    """An asserted revision must change the argument it addresses.

    Compare typed values supplied to C+D, never a second interpretation
    of the sentence. An unanswered slot may legitimately be confirmed.
    A role consisting entirely of its old values must not reactivate an
    old plan even when another step really did change.
    """
    from .view import _describe

    p = view.by_alias[item.id]
    old = _describe(p).get("arguments", {})
    for role, fields in item.edit.items():
        if p.unresolved == role:
            continue
        before = old.get(role, {})

        def same(key, value, *, role=role, before=before):
            if key == "ref":
                return (
                    value in view.pointers
                    and value not in view.candidates
                    and view.pointers[value] == p.roles.get(role)
                )
            if key in {"undo", "exclude"}:
                return False
            if key == "selection" and isinstance(before.get(key), list):
                return before[key] == [value]
            if key in before:
                return before[key] == value
            return p.origin.changes.get(role, {}).get(key) == value

        if fields and all(same(k, v) for k, v in fields.items()):
            raise ValueError("context_edit_no_delta")


def _reference(p, role, ref, view, earlier):
    origin = p.origin
    if ref in view.pointers:
        if ref in view.candidates:
            raise ValueError("context_candidates_not_selected")
        p.grants[role] = view.pointers[ref]
        p.depends_on.pop(role, None)
        origin.result_roles.pop(role, None)
        return
    k, _, source = ref.partition(".")
    if k not in earlier or source not in OUTPUTS:
        raise ValueError("context_step_dependency_invalid:" + ref)
    p.depends_on[role] = earlier[k]
    origin.result_roles[role] = source
    p.grants.pop(role, None)


def _conserve(view, m):
    if m.confirmation:
        if (
            m.intent != "update"
            or view.blocked
            or view.fresh
            or m.removed
            or not view.confirmable
            or m.quote != view.current
            or m.steps != (Item(view.confirmable),)
            or list(view.by_alias) != [view.confirmable]
        ):
            raise ValueError("context_reuse_not_authorized")
        from ..manifest_safety import check_confirmation

        check_confirmation(view.current, view.by_alias[view.confirmable])
    kept = {i.id for i in m.steps if i.id.startswith("p")}
    if not m.steps or len({i.id for i in m.steps}) != len(m.steps):
        raise ValueError("context_duplicate_or_empty_plan")
    if m.intent == "update":
        if view.blocked:
            raise ValueError(view.blocked)
        if view.state.unresolved and view.state.unresolved.conflicting:
            raise ValueError("context_goal_ambiguous")
        if kept & m.removed.keys():
            raise ValueError("context_reused_removal")
        missing = view.by_alias.keys() - kept - m.removed.keys()
        if missing:
            raise ValueError("context_steps_missing:" + ",".join(sorted(missing)))
        if kept | set(m.removed) != set(view.by_alias):
            raise ValueError("context_step_identity_invalid")
        if (
            not m.confirmation
            and all(not i.edit and i.id in kept for i in m.steps)
            and not m.removed
        ):
            if not m.quote:
                raise ValueError("context_change_evidence_missing")
            from ..manifest_safety import check_reuse

            check_reuse(
                quote=m.quote,
                previous=" ".join(p.instruction for p in view.pending),
                permutation=list(view.by_alias) != [i.id for i in m.steps],
            )
        if m.removed:
            from ..manifest_safety import check_removal

            for k, quote in m.removed.items():
                check_removal(
                    quote=quote,
                    previous=view.by_alias[k].instruction,
                    replacement=any(i.id.startswith("n") for i in m.steps),
                )
    elif m.removed or kept:
        raise ValueError("context_reference_not_authorized")
    if m.intent == "new_task" and any(
        ref.startswith("r") for i in m.steps for ref in i.refs.values()
    ):
        raise ValueError("context_reference_not_authorized")
    if coverage(view.current, m) != len(view.current):
        raise ValueError("context_source_incomplete")
    from ..manifest_safety import check_disposition, check_preface

    if view.pending:
        fields = [f for i in m.steps for f in i.edit.values()]
        check_disposition(
            quote=view.current,
            retained=bool(kept),
            withdrawn=bool(m.removed)
            or any("exclude" in f or "undo" in f for f in fields),
            revised=bool(fields),
        )
    # A withdrawal may cite the entire utterance. Its coverage cannot
    # hide a veto preceding the replacement, or vice versa.
    for spans in (
        [i.span for i in m.steps if i.span],
        [_evidence(view.current, q) for q in m.removed.values()],
    ):
        cursor = 0
        for start, end in sorted(set(spans)):
            gap = view.current[cursor if start >= cursor else 0 : start]
            if gap and not _separator.fullmatch(gap):
                check_preface(prefix=gap)
            cursor = max(cursor, end)


def compile_plan(view, m):
    """Pure pre-lease diff. No mutations of memory, old turns or plan bindings."""
    _conserve(view, m)
    update = m.intent == "update"
    goal = view.state.goal_id if update else identity("goal", view.owner, view.turn)
    revision = Revision(
        goal_id=goal,
        revision=view.state.revision + 1 if update else 1,
        intent=m.intent,
        turn=view.turn,
        order=[],
        withdrawn={view.by_alias[k].key: q for k, q in m.removed.items()},
        superseded=[] if update else [p.key for p in view.pending],
    )
    plan = Program(view, m, revision, [], {})
    new_spans = set()
    for item in m.steps:
        old = view.by_alias.get(item.id)
        if old:
            p = old.model_copy(deep=True)
            if item.edit:
                _check_fields(view, p, item)
                check_delta(view, item)
                change = {}
                for role, delta in item.edit.items():
                    change[role] = dict(delta)
                    replaced = set()
                    if "name" in delta:
                        replaced.add("ref")
                    if "ref" in delta:
                        replaced.add("name")
                    if "count" in delta and delta["count"] != 1:
                        replaced.add("selection")
                    if "selection" in delta and not delta["selection"].startswith(
                        "table_"
                    ):
                        replaced.add("count")
                    for field_name in replaced - set(delta):
                        path = f"{role}.{field_name}"
                        p.origin.fields.pop(path, None)
                        p.conditions.pop(path, None)
                        p.origin.changes.get(role, {}).pop(field_name, None)
                    for name, value in delta.items():
                        path = f"{role}.{name}"
                        p.origin.fields[path] = SourceField(
                            turn=view.turn,
                            quote=item.quote,
                            span=item.span,
                            value=value,
                        )
                        if name == "ref":
                            _reference(p, role, value, view, plan.aliases)
                        if name == "exclude" and value in view.pointers:
                            _reference(p, "exclude", value, view, plan.aliases)
                        if name == "name":
                            p.grants.pop(role, None)
                            p.depends_on.pop(role, None)
                            p.origin.result_roles.pop(role, None)
                        p.conditions[path] = str(value)
                    if "undo" in delta:
                        p.origin.changes[role] = dict(delta)
                    else:
                        p.origin.changes.setdefault(role, {}).update(delta)
                plan.edits[p.key] = change
                revision.changed[p.key] = [
                    f"{r}.{k}" for r, changes in change.items() for k in changes
                ]
                p.origin.revision += 1
        else:
            if (
                not item.id.startswith("n")
                or not item.quote
                or not item.span
                or not item.instruction
            ):
                raise ValueError("context_step_identity_invalid")
            evidence = (
                item.span,
                item.instruction.casefold().strip(),
                tuple(sorted(item.refs.items())),
            )
            if evidence in new_spans:
                raise ValueError("context_duplicate_source")
            new_spans.add(evidence)
            uid = identity("step", view.owner, view.turn, item.id)
            p = Pending(
                key=uid,
                instruction=item.instruction,
                origin=StepOrigin(
                    goal_id=goal, turn=view.turn, quote=item.quote, span=item.span
                ),
            )
            for role, ref in item.refs.items():
                _reference(p, role, ref, view, plan.aliases)
            for prior in item.after:
                if prior not in plan.aliases:
                    raise ValueError("context_step_dependency_invalid:" + prior)
                p.origin.after.append(plan.aliases[prior])
        if p.key in view.state.retired:
            raise ValueError("context_completed_replay")
        if p.key in revision.order:
            raise ValueError("context_duplicate_step:" + item.id)
        if not set(p.depends_on.values()).union(p.origin.after) <= set(revision.order):
            raise ValueError("context_step_dependency_invalid:" + item.id)
        if item.span:
            plan.spans[p.key] = item.span
        plan.aliases[item.id] = p.key
        plan.actions.append(p)
        revision.order.append(p.key)
    if update:
        from .order import verify_order

        verify_order(view.pending, revision.order)
    return plan
