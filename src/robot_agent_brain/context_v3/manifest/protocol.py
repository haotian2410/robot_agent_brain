"""One closed wire language for creating, updating and retiring logical work.

All IDs in this module are *aliases*. Neither an object ID nor a stable step ID is
a valid model-selected reference. Structural validation is session-specific.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from jsonschema import Draft202012Validator

from ...contracts.spatial import DIRECTIONAL_LANDINGS, EXTREME_SPATIAL_RELATIONS
from .state import OUTPUTS, PROTOCOL, ROLES

SELECTORS = (
    *sorted(str(x) for x in EXTREME_SPATIAL_RELATIONS),
    "table_left",
    "table_right",
    "table_front",
    "table_back",
    "nearest",
    "farthest",
    "all",
    "clear",
)
LANDINGS = (*DIRECTIONAL_LANDINGS, "inside", "on", "near")
BASIS = ("edge_to_edge", "center_to_center", "reference_boundary", "product_default")
PLAIN = {"type": "string", "minLength": 1}
NEW_ID = {"type": "string", "pattern": r"^n[1-9][0-9]*$"}


def closed(fields=None, required=()):
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": fields or {},
        "required": list(required),
    }


def choice(values):
    return {"type": "string", "enum": list(values)}


def seq(spec, *, limit=0, minimum=1):
    return {
        "type": "array",
        "minItems": minimum,
        "items": spec,
        **({"maxItems": limit} if limit else {}),
    }


# A single inventory drives the dynamic field menus, prompt help and patch targets.
# Identity permissions (including which roles are present) are checked again
# against the typed step. No general-purpose model-defined paths are writable.
@dataclass(frozen=True)
class Field:
    kind: str
    help: str
    values: tuple = ()

    def schema(self, ref):
        if self.kind == "ref":
            return ref
        if self.kind == "count":
            return {"anyOf": [{"type": "integer", "minimum": 1}, choice(("all",))]}
        if self.values:
            return choice(self.values)
        return PLAIN


FIELDS = {
    "ref": Field("ref", "使用已有实例或集合引用"),
    "name": Field("name", "新对象名的原文，保留其他条件"),
    "selection": Field(
        "selector",
        "在候选内选择。table_ 为桌面半区，most 为极值或二选一，all 改为全部",
        SELECTORS,
    ),
    "first": Field(
        "priority",
        "只改变组内谁优先，仍保留全组",
        tuple(sorted(str(x) for x in EXTREME_SPATIAL_RELATIONS)),
    ),
    "color": Field("filter", "筛选颜色的原文"),
    "count": Field("count", "数量为整数或 all"),
    "exclude": Field("exclude", "要排除的成员名称原文或授权引用"),
    "relation": Field(
        "landing",
        "改放置方位。front_of 表示前方，behind 表示后方，inside 表示内部，on 表示支撑",
        LANDINGS,
    ),
    "distance": Field("measurement", "含数值和单位的本次原文"),
    "basis": Field("basis", "仅在用户明确改变测量基准时提供", BASIS),
    "direction": Field(
        "axis", "移动方向", ("left", "right", "front", "back", "up", "down")
    ),
    "paint": Field("paint", "编辑后颜色的原文"),
    "undo": Field("undo", "还原本角色的上次修订", ("last",)),
}
IDENTITY = ("ref", "name", "selection", "color", "count", "exclude", "undo")
LANDING = ("relation", "distance", "basis")
ALLOWED = {
    "source": (*IDENTITY, "first"),
    "destination": (*IDENTITY, *LANDING),
    "target": (*IDENTITY, "distance", "direction", "paint"),
    "reference": (*IDENTITY, *LANDING),
    "members": IDENTITY,
}
BY_DOMAIN = {
    "robot_task": ("source", "destination", "target", "reference"),
    "scene_edit": ("target", "reference"),
    "scene_query": ("target", "reference"),
    "scene_layout": ("members",),
}


def menu(p, state=None):
    """An invalid or missing U has no authority to claim that an argument exists."""
    frame = None
    if not p.canonical:
        slots = BY_DOMAIN.get(p.route, tuple(ALLOWED))
    else:
        from ...contracts.turn import BrainTurn
        from ...semantics.recovery_frame import StepFields

        turn = BrainTurn.model_validate(p.canonical)
        frame = StepFields(turn)
        if frame.layout:
            slots = ("members",)
        elif frame.robot:
            slots = tuple(
                k
                for k in BY_DOMAIN[p.route]
                if any(getattr(op, k, None) for op in frame.operations)
            )
        elif frame.query:
            slots = ("target", "reference") if frame.query.reference else ("target",)
        else:
            slots = tuple(k for k in BY_DOMAIN[p.route] if frame.subjects_for(k))
    undo = {
        key.split(".")[0]
        for row in (state.undo.get(p.key, ()) if state else ())
        for key in set(p.origin.fields) | set(row.origin.fields)
        if not key.endswith(".undo")
        and p.origin.fields.get(key) != row.origin.fields.get(key)
    }

    def applies(role, field):
        if field == "undo":
            return state is None or role in undo
        if field == "paint" and p.route != "scene_edit":
            return False
        if p.route == "scene_query" and field in (*LANDING, "direction"):
            return False
        if frame is None or field in IDENTITY:
            return True
        ops = [op for op in frame.operations if getattr(op, role, None)]
        if len(ops) != 1:
            return False
        op = ops[0]
        if field == "paint":
            return "color" in op.properties
        if field == "first":
            return (
                op.task_type == "pick_and_place"
                and len(p.bindings.get(op.source, ())) > 1
            )
        if field == "direction":
            return bool(op.motion_direction if frame.robot else op.direction)
        if field == "distance" and role == "target":
            return bool(op.distance_m or op.motion_scale)
        if field in LANDING:
            if frame.robot:
                return (
                    role == "destination"
                    and op.placement_target is not None
                    and not op.placement_target.region
                )
            return frame.edit and role == "reference" and bool(op.relation)
        return True

    return {k: tuple(f for f in ALLOWED[k] if applies(k, f)) for k in slots}


def offered_fields(view):
    """Intersect a step's typed capabilities with this turn's literal evidence.

    No role is inferred here. The model still decides *whether*, to which
    step, and to which argument a quantity belongs. The compiler checks its
    specific quote independently, including for previously saved responses.
    """
    from ...contracts.measured_length import LENGTH
    from ...models.task_decomposition import _separator
    from ...semantics.motion_evidence import explicit_distance_basis
    from ..manifest_safety import count_attested, explicit_count_limits

    lengths = tuple(dict.fromkeys(m[0] for m in LENGTH.finditer(view.current)))
    counts = sorted(explicit_count_limits(view.current))
    if count_attested(view.current, "all") or (
        counts
        and any(count_attested(s, "all") for s in _separator.split(view.current) if s)
    ):
        counts.append("all")
    bases = tuple(
        dict.fromkeys(
            basis
            for piece in (view.current, *_separator.split(view.current))
            if piece and (basis := explicit_distance_basis(piece))
        )
    )
    limits = {"distance": lengths, "count": tuple(counts), "basis": bases}
    if "all" not in counts:
        limits["selection"] = tuple(v for v in SELECTORS if v != "all")
    choices = {}
    for key, pending in view.by_alias.items():
        roles = menu(pending, view.state)
        choices[key] = {
            role: tuple(f for f in attrs if f not in limits or limits[f])
            for role, attrs in roles.items()
        }
    return choices, limits


@dataclass(frozen=True)
class Item:
    id: str
    quote: str = ""
    instruction: str = ""
    refs: dict[str, str] = field(default_factory=dict)
    edit: dict[str, dict[str, Any]] = field(default_factory=dict)
    after: tuple[str, ...] = ()
    span: tuple[int, int] | None = None


@dataclass(frozen=True)
class Manifest:
    intent: str
    steps: tuple[Item, ...] = ()
    removed: dict[str, str] = field(default_factory=dict)
    quote: str = ""
    question: str | None = None
    protocol: str = PROTOCOL
    missing: dict[str, str] | None = None
    confirmation: bool = False

    def model_dump(self, **kwargs):
        return {
            "protocol": PROTOCOL,
            "intent": self.intent,
            **({"confirmation": True} if self.confirmation else {}),
            **({"quote": self.quote} if self.quote else {}),
            **({"question": self.question} if self.question else {}),
            **({"missing": self.missing} if self.missing else {}),
            **(
                {
                    "steps": [
                        {
                            k: v
                            for k, v in dict(
                                id=i.id,
                                quote=i.quote,
                                instruction=i.instruction,
                                refs=i.refs,
                                after=list(i.after),
                                edit=i.edit,
                            ).items()
                            if v
                        }
                        for i in self.steps
                    ]
                }
                if self.steps
                else {}
            ),
            **(
                {"removed": [{"id": k, "quote": q} for k, q in self.removed.items()]}
                if self.removed
                else {}
            ),
        }


def reference(handles, pending):
    """Links to local results are checked for strict backward dependency after pagination."""
    possible = []
    if handles:
        possible.append(choice(handles))
    prefix = "[np]" if pending else "n"
    possible.append(
        {"type": "string", "pattern": rf"^{prefix}[1-9][0-9]*\.({'|'.join(OUTPUTS)})$"}
    )
    return {"anyOf": possible} if len(possible) > 1 else possible[0]


def _new(ref, *, allow_old=False):
    return closed(
        dict(
            id=NEW_ID,
            quote=PLAIN,
            instruction=PLAIN,
            refs=closed({role: ref for role in ROLES}),
            after=seq(
                {"type": "string", "pattern": r"^[pn][1-9][0-9]*$"}
                if allow_old
                else NEW_ID
            ),
        ),
        ("id", "quote"),
    )


def _resolved_roles(available):
    """One target cannot be both operands of a relation to itself.

    With only a single approved handle there can be just one argument
    assignment. The model can still choose any of the public roles.
    """
    if len(available) == 1:
        return {"anyOf": [closed({k: choice(available)}, (k,)) for k in ROLES]}
    return closed({role: choice(available) for role in ROLES})


def constrain_page(schema, view, previous):
    """A one-item continuation can only read results from its frozen prefix.

    Variable-length pages still receive the regular grammar and the same
    post-parse dependency validation. No language labels are assigned here.
    """
    ids = [row.id for row in previous.steps]
    ordinal = 1 + sum(k.startswith("n") for k in ids)
    legal = [f"{k}.{role}" for k in ids for role in OUTPUTS]
    if previous.intent != "new_task":
        legal.extend(alias for alias in view.pointers if alias not in view.candidates)
    for option in schema["anyOf"]:
        props = option["properties"]
        remaining = [
            k for k in view.by_alias if k not in ids and k not in previous.removed
        ]
        if "removed" in props:
            if remaining:
                props["removed"]["items"]["properties"]["id"] = choice(remaining)
            else:
                props.pop("removed")
        fresh = _new(choice(legal))
        fields = fresh["properties"]
        fields["id"] = choice([f"n{ordinal}"])
        if ids:
            fields["after"] = seq(choice(ids))
        else:
            fields.pop("after")
        if not legal:
            fields.pop("refs")
        items = [fresh]
        if previous.intent == "update" and remaining:
            for item in props["steps"]["items"]["anyOf"]:
                if "instruction" not in item["properties"]:
                    item["properties"]["id"] = choice(remaining)
                    items.append(item)
        props["steps"]["items"] = {"anyOf": items} if len(items) > 1 else fresh


def wire(view, *, locked=None, limit=0, typed_progress=False):
    """Version, task facts and step capabilities are supplied by the caller."""
    options = []
    pending = view.by_alias

    def add(kind, **props):
        if locked is not None and kind != locked:
            return
        required = ["intent"] + (
            [{"clarify": "question"}.get(kind, "steps")] if props else []
        )
        options.append(closed(dict(intent=choice([kind]), **props), required))

    if not locked:
        # Keep the old spelling for archived manifests. In a live prompt
        # "status" also suggests object state, which needs an actual query.
        add("task_progress" if typed_progress else "status")
        add("cancel")
        if view.confirmable and not view.blocked and not view.fresh:
            add("confirm")
    # A new task has no history privilege. It may depend on an earlier local result.
    first = closed(
        dict(id=choice(["n1"]), quote=PLAIN, instruction=PLAIN), ("id", "quote")
    )
    later = _new(reference((), False))
    # An exclusion is a subtraction, not another slot for combining
    # previously created objects. Reuse U's evidence vocabulary. Only
    # narrow this independent task; revisions may inherit old exclusions.
    from ...models.fusion_roles import may_change_members
    from ...models.request_schema import EXCLUSION_CUE
    if not (may_change_members(view.current) or EXCLUSION_CUE.search(view.current)):
        later["properties"]["refs"]["properties"].pop("exclude", None)
    later["properties"]["id"] = {"type": "string", "pattern": "^n([2-9]|[1-9][0-9]+)$"}
    add("new_task", steps=seq({"anyOf": [first, later]}, limit=limit), quote=PLAIN)
    # Unresolved candidates belong to their pending role. They never authorize
    # a different action, even if all the pending actions were withdrawn.
    available = tuple(k for k in view.pointers if k not in view.candidates)
    if not view.fresh and (
        available or any(f.get("steps") for f in view.memory.get("recent", ()))
    ):
        resumed = _new(reference(available, False))
        resumed["properties"]["id"] = later["properties"]["id"]
        head = closed(
            dict(id=choice(["n1"]), quote=PLAIN, instruction=PLAIN), ("id", "quote")
        )
        if available:
            head["properties"]["refs"] = _resolved_roles(available)
        add(
            "follow_up", steps=seq({"anyOf": [head, resumed]}, limit=limit), quote=PLAIN
        )
    candidate = {}
    if pending and not view.fresh and not view.blocked:
        ref = reference(tuple(view.pointers), True)
        fieldsets = {}
        choices, limits = offered_fields(view)
        for roles in choices.values():
            for role, fields in roles.items():
                fieldsets.setdefault(role, {})
                for name in fields:
                    fieldsets[role][name] = (
                        {"enum": list(limits[name])}
                        if name in limits
                        else FIELDS[name].schema(ref)
                    )
        edit = closed({role: closed(fields) for role, fields in fieldsets.items()})
        old = choice(pending)
        # Inserting the first new step can only refer to an existing alias
        # or to a retained pending producer. No n1 -> n1 result references.
        producer = choice(
            [f"{key}.{role}" for key in pending for role in OUTPUTS] + list(available)
        )
        initial = _new(producer, allow_old=True)
        initial["properties"].update(id=choice(["n1"]), after=seq(old))
        more = _new(reference(available, True), allow_old=True)
        more["properties"]["id"] = later["properties"]["id"]
        row = {
            "anyOf": [
                closed(dict(id=old), ("id",)),
                closed(dict(id=old, edit=edit, quote=PLAIN), ("id", "edit", "quote")),
                initial,
                more,
            ]
        }
        candidate = dict(
            steps=seq(row, limit=limit),
            quote=PLAIN,
            # Once a constrained decoder starts the optional list, it must
            # still be possible to express zero withdrawals.
            removed=seq(closed(dict(id=old, quote=PLAIN), ("id", "quote")), minimum=0),
        )
        add("update", **candidate)
        # A question can cite a pending argument. This is diagnostic,
        # not an extra action or a grant to bind an object.
        if fieldsets:
            candidate["missing"] = closed(
                {"id": old, "role": choice(fieldsets)}, ("id", "role")
            )
    if not locked:
        add("clarify", question=PLAIN, **candidate)
    if not options:
        raise ValueError("context_intent_not_available")
    return {"anyOf": options}


def cited_operand_options(view, draft):
    """Narrow the technical retry for extending a single, unchanged transfer.

    If the expansion cites one old operand and one new name, both old
    grants cannot be correct. Only offer the carried role from the draft
    whose type is attested. Do not choose an object, require a reference,
    or reinterpret a pronoun. Ambiguous names confer no such restriction.
    """
    from ...semantics.noun_index import registered_terms

    if not view.prior_terms or len(view.by_alias) != 1:
        return {}
    alias, old = next(iter(view.by_alias.items()))
    if set(draft.get("refs", ())) != {"source", "destination"}:
        return {}
    words = {
        term.casefold(): set(names)
        for term, names in (*view.member_terms, *view.prior_terms)
    }
    terms = registered_terms(draft.get("instruction", ""), words)
    if len(terms) != 2 or any(len(names) != 1 for names in terms.values()):
        return {}
    names = {names[0] for names in terms.values()}
    supplied = {
        term[0]
        for word, term in view.member_terms
        if word in draft["quote"] and len(term) == 1
    }
    if len(names) != 2 or not names.intersection(supplied):
        return {}
    options = {}
    for role, ref in draft["refs"].items():
        ptr = old.roles.get(role)
        if not ptr or len(ptr.kinds) != 1:
            return {}
        if ref != f"{alias}.{role}" and view.pointers.get(ref) != ptr:
            return {}
        if ptr.kinds[0] in names:
            if ptr.kinds[0] in supplied:
                return {}
            options[role] = choice([ref])
    return options if len(options) == 1 else {}


def possible_selection(text, selector):
    """An upper bound for a citation repair, never a grant to select a pair.

    The real candidate set and the authorisation are checked by the compiler.
    """
    if selector == "clear":
        return True
    if selector == "all":
        from ..manifest_safety import count_attested

        return count_attested(text, selector)
    from ..selection_evidence import selection_attested

    return selection_attested(text, selector, supported_pair=True)


def constrain_citation(schema, view, path):
    """Offer quoted names or supported qualifiers on one technical retry.

    No identity or replacement value is chosen here. Use the whole utterance
    for this shared menu. Individual edits must still cite their own clause.
    """
    role, _, key = path.partition(".")
    cited = [
        term for term, names in view.member_terms if names and term in view.current
    ]
    for option in schema["anyOf"]:
        items = option["properties"].get("steps", {}).get("items", {})
        for row in items.get("anyOf", ()):
            edit = row["properties"].get("edit", {}).get("properties", {})
            fields = edit.get(role, {}).get("properties", {})
            if key not in fields:
                continue
            if key == "name" and cited:
                fields[key] = choice(cited)
            if key == "selection":
                options = [
                    s
                    for s in fields[key].get("enum", ())
                    if possible_selection(view.current, s)
                ]
                if options:
                    fields[key] = choice(options)
                else:
                    del fields[key]


def constrain_revision(schema, prior):
    """A repair asks only for differences, leaving the new value to C+D.

    An invariant enum may be restated with a new name, but must not be
    offered as a stand-alone edit. Keep all other intents available.
    This applies only to a single prior step, never across different rows.
    """
    from copy import deepcopy

    from .view import _describe

    arguments = _describe(prior).get("arguments", {})
    for option in schema["anyOf"]:
        props = option["properties"]
        if "update" not in props["intent"]["enum"]:
            continue
        # The normal update and clarify variants share a step definition.
        # A question may restate the confirmed value without executing it.
        props["steps"] = deepcopy(props["steps"])
        for variant in props["steps"]["items"].get("anyOf", ()):
            edit = variant["properties"].get("edit")
            if not edit:
                continue
            for role, fields in list(edit["properties"].items()):
                if role == prior.unresolved:
                    continue
                old = arguments.get(role, {})
                full = fields["properties"]
                delta = dict(full)
                for key, field in full.items():
                    vals = field.get("enum")
                    current = old.get(key)
                    # The memory view lists predicates; the wire carries
                    # one predicate. Match check_delta for a singleton only.
                    if (
                        key == "selection"
                        and isinstance(current, list)
                        and len(current) == 1
                    ):
                        current = current[0]
                    if vals and current in vals:
                        remaining = [v for v in vals if v != current]
                        if remaining:
                            delta[key] = choice(remaining)
                        else:
                            del delta[key]
                if full != delta:
                    alternatives = [closed(delta)]
                    if "name" in full:
                        alternatives.insert(0, closed(full, ("name",)))
                    edit["properties"][role] = {"anyOf": alternatives}


def partition_conflict(schema, key):
    """Repair a contradictory row by offering disjoint branches.

    Both choices remain available to C+D. The compiler never decides which
    one the user intended, nor silently removes conflicting rows. Partition
    just the cited alias to keep the cost independent of the plan length.
    """
    from copy import deepcopy

    def without(field):
        names = field["properties"]["id"]["enum"]
        field["properties"]["id"] = choice(k for k in names if k != key)
        return len(names) > 1

    options = []
    for original in schema["anyOf"]:
        if "update" not in original["properties"]["intent"]["enum"]:
            options.append(original)
            continue
        withdrawn = deepcopy(original)
        kept = deepcopy(original)
        remove = kept["properties"]["removed"]
        if not without(remove["items"]):
            del kept["properties"]["removed"]
        rows = withdrawn["properties"]["steps"]["items"]
        rows["anyOf"] = [
            row
            for row in rows["anyOf"]
            if key not in row["properties"]["id"].get("enum", ()) or without(row)
        ]
        withdrawn["required"].append("removed")
        withdrawn["properties"]["removed"]["minItems"] = 1
        options.extend((kept, withdrawn))
    schema["anyOf"] = options


def validate(raw, schema):
    # Report one local path, without echoing the model output or a large schema.
    if not isinstance(raw, dict):
        raise ValueError("context_schema_invalid")
    first_path = None
    for option in schema["anyOf"]:
        if raw.get("intent") in option["properties"]["intent"]["enum"]:
            problem = next(Draft202012Validator(option).iter_errors(raw), None)
            if problem is None:
                return
            if first_path is None:
                first_path = ".".join(map(str, problem.absolute_path))
    if first_path is not None:
        raise ValueError("context_schema_invalid:" + first_path)
    raise ValueError("context_intent_not_available")
