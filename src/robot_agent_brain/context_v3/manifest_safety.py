"""V3.1's only permission check for new steps and declared local revisions.

The compiler owns step identity, field provenance and remaining-set conservation.
These checks can only veto, never choose a route, infer a target or edit a plan.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

from ..contracts.spatial import DIRECTIONAL_LANDINGS
from ..contracts.turn import BrainTurn
from ..models.fusion_domains import is_color_change
from ..models.fusion_roles import may_change_members
from ..models.literal_evidence import ClauseLiterals
from ..models.request_schema import EXCLUSION_CUE
from ..semantics.action_language import (
    _ARRANGEMENT_VERB,
    _ATTRIBUTE_NOUN,
    _NEGATIVE_SCOPE,
    _NO_EDIT,
    _NO_ROBOT,
    isolated_skill_matches,
    motion_conflict,
    prohibited_actions,
)
from ..semantics.action_language import (
    evidence as _action_evidence,
)
from ..semantics.motion_evidence import explicit_distance_basis
from ..semantics.sequence_text import _LEADING_LINK
from ..semantics.spatial_phrases import (
    has_object_relative_language,
    requests_original_scene,
)
from ..session.fusion_memory import is_cancel
from .amendments import _group_extent
from .authority import _IDENTITY_REFERENCE, _MODIFIERS, _cues
from .edit_authority import _VETO_WORD, _allowed, _mentioned, _vetoes
from .selection_evidence import direction_attested, selection_attested

_ROUTES = frozenset({"scene_query", "scene_edit", "scene_layout", "robot_task"})
_RETIRE = frozenset({"remove", "replace"})
_OPPOSITE = {"open": "close", "close": "open"}
_WITHDRAW = re.compile(
    # In a withdrawal the noun "move" is not a second, editor predicate.
    r"\b(?P<goal>(?:drop|forget|cancel)\s+(?:(?:this|that|the|previous|last|my|old|current)\s+){0,3}(?:plans?|moves?|tasks?|steps?))\b"
    r"|撤[销回]|取消|跳过|去掉|\b(?:withdraw|cancel|skip|omit|drop(?=[^.,;]*\b(?:steps?|tasks?|ones?)\b))\b",
    re.IGNORECASE,
)
_STEP = re.compile(
    r"步骤|任务|计划|第[^，,。！？.!? ]{1,5}[步项]|\b(?:steps?|tasks?|plans?)\b",
    re.IGNORECASE,
)
_SHORT_VETO = re.compile(
    r"不(?=[想拿取选抓挑放删动做推拉移开关]|执行)|\bnot\b", re.IGNORECASE
)
_UNDO = re.compile(r"撤[销回]|恢复|还原|\b(?:undo|restore|revert)\b", re.IGNORECASE)
_PAUSE = re.compile(
    r"暂停|暂缓|稍[等后]|等(?:等|一下|一会)|\b(?:wait|pause|stop|hold on)\b",
    re.IGNORECASE,
)
# An ordinal can identify an object without authorizing a pending command.
# Require a scheduling action or an explicit precedence construction. Match
# only the marker itself; unrelated actions must remain visible to the veto.
_ORDER_NOUN = r"(?:顺序|次序|先后)"
_SCHEDULE = r"(?:steps?|tasks?|operations?)"
_SEQUENCE = rf"(?:order|sequence)\b(?!\s+of\b(?!\s+(?:the\s+)?{_SCHEDULE}\b))"
_ORDER = re.compile(
    r"倒序|换序|(?<=[步项件])优先|优先(?=执行|处理|做)"
    r"|先(?=(?:做|处理|执行|完成|安排)第)|先(?=第[一二三四五六七八九十\d]+[步项])"
    r"|第[一二三四五六七八九十\d]+[步项件个]先"
    r"|(?:调换|对调)(?=(?:一下)?\s*(?:[。！,，.]|$))"
    rf"|(?:交换|调换|对调|颠倒|反转|调转)(?=[^，。！？]{{0,18}}(?:{_ORDER_NOUN}|任务|步骤|第.{{1,4}}[步项]))"
    rf"|(?:调整|重新排列?)(?=(?:执行|操作|任务|步骤|的){{0,3}}{_ORDER_NOUN})"
    rf"|(?:换|改变?)(?=[^，。 ]{{0,4}}{_ORDER_NOUN})|(?<={_ORDER_NOUN})(?:调整|改|换|倒|反)"
    rf"|\b(?:change|switch)(?=\s+(?:(?:the|their|our)\s+)?(?:(?:execution|task|step)\s+)?{_SEQUENCE})"
    r"|\b(?:reorder|swap|reverse)(?=\s*(?:(?:them|it|those|both)\s*)?(?:$|[.!;,])"
    rf"|\s+[^.!?;,]{{0,36}}\b(?:{_SCHEDULE}|{_SEQUENCE})\b)"
    r"|\bstart with\b|\b(?:do|run|perform|execute|handle|process)\b"
    r"(?=[^.!?;,]{1,40}\sfirst\b\s*(?:$|[,.;!]|then\b|before\b|and\b))"
    r"|\b(?:step|task|one|last|second)\s+first\b",
    re.IGNORECASE,
)
def evidence(quote):
    from ..semantic_context import ACTIVE
    frame = ACTIVE.get()
    # Only consume a verified selector while authorizing this exact quote.
    if frame and frame.authorizing and frame.selection_evidence and frame.selection_evidence[0] == quote:
        quote = frame.selection_evidence[1]
    return _action_evidence(quote)


_RESUME = re.compile(
    r"继续|照旧|按原计划|执行吧|\b(?:continue|resume|proceed|go ahead)\b", re.IGNORECASE
)
_INSERT = re.compile(
    r"先|再|也|还要|追加|插入|\b(?:before|after|also|then|insert|append)\b",
    re.IGNORECASE,
)
# An explicitly isolated pickup never authorizes a new release/landing.
_PICK = re.compile(
    r"[拿取抓捡夹提]起|[拿抓夹]住|改[拿抓取夹]|\b(?:pick\s*up|pick\b.{0,40}\bup|grasp|grab|lift)\b",
    re.I,
)
_TRANSFER = re.compile(
    r"[放送置移摆丢扔投递交装收推倒寄搬]|[拿抓](?:去|到|进)|\b(?:move|leave|into|onto|in|on|put|place|carry|bring|deliver|give|transfer|drop|set|deposit|pour|empty|take)\b",
    re.I,
)


def _positive(text: str) -> str:
    # A shared quote can withdraw an old action *and* authorize a different one.
    words = _SHORT_VETO.sub("不要", text)
    return _NEGATIVE_SCOPE.sub(" ", words).strip(" ，。,;；!！")


def _protects_plan(quote: str) -> bool:
    """A veto on changing the plan does not revoke the plan itself."""
    return any(
        _STEP.search(span[1])
        and (
            _WITHDRAW.search(span[1])
            or "E" in evidence(span[1])
            or re.search(r"改|动|\b(?:modify|touch)\b", span[1], re.IGNORECASE)
        )
        for span in _NEGATIVE_SCOPE.finditer(quote)
    )


def _withdraws_plan(positive: str) -> bool:
    marker = _WITHDRAW.search(positive)
    if marker and (marker["goal"] or _STEP.search(positive)):
        return True
    # A standalone dismissal can precede a new command even if the
    # model cites both as a single step. Keep its original scope.
    head, *rest = re.split(
        r"[,，。.!！;；\n]|然后|接着|再|\b(?:and|then)\b",
        positive,
        maxsplit=1,
        flags=re.IGNORECASE,
    )
    return bool(rest and is_cancel(head))


def check_disposition(
    *, quote: str, retained: bool, withdrawn: bool, revised: bool
) -> None:
    """Check the prior list independently of the model's citation boundaries."""
    if (withdrawn or revised or not retained) and _protects_plan(quote):
        raise ValueError("context_change_conflict")
    if retained and not withdrawn and _withdraws_plan(_positive(quote)):
        raise ValueError("context_reuse_not_authorized")


def check_preface(*, prefix: str) -> None:
    """A global citation cannot cut a veto or question off its operand."""
    # A closed clause may withdraw the old action or introduce a new one.
    # Give a dangling negator an operand so the shared scope rule sees it.
    words = prefix.rstrip()
    tail = re.split(r"[,，。.!！;；?？\n]", words.rstrip(",，。.!！;；?？"))[-1].strip()
    veto = _NEGATIVE_SCOPE.search(tail + " *")
    if not words.endswith(tail):
        if veto and veto[1].strip() == "*":
            raise ValueError("context_action_ambiguous")
        return
    if (
        veto
        or _SHORT_VETO.search(tail)
        or _VETO_WORD.search(_WITHDRAW.sub(" ", tail))
        or _WITHDRAW.fullmatch(tail)
        and not _withdraws_plan(tail)
        or tail.endswith("不")
        or set(evidence(tail)) == {"Q"}
    ):
        raise ValueError("context_action_ambiguous")


def _motion(text: str, *, preference=False, bound_subject=False) -> bool:
    words = _positive(_VETO_WORD.sub("不要", text))
    signals = set(_cues(words) if preference else evidence(words))
    if bound_subject and signals in ({"E"}, {"E", "R"}):
        # A leading revision marker before an explicit motion verb is
        # discourse, not an edit. Keep the full original text for vetoes.
        prefix = re.match(r"^(?:算了[，,、\s]+)?(?:改成|改为|改用)\s*", words)
        if prefix:
            rest = words[prefix.end():]
            cues = evidence(rest)
            if set(cues) == {"R"} and any(rest.startswith(verb) for verb in cues["R"]):
                signals = {"R"}
    return bool(
        words
        and not _NO_ROBOT.search(text)
        and not motion_conflict(words, signals)
    )


def _editing(text: str, signals: dict) -> bool:
    return is_color_change(text) or any(
        term.casefold().strip() not in _MODIFIERS for term in signals.get("E", ())
    )


def explicit_count_limits(text: str) -> frozenset[int]:
    """All cited cardinalities, without deciding which noun owns a number."""
    words = _positive(text).casefold()
    limits = {
        int(n) for n, _ in ClauseLiterals(words).quantities if n > 0 and n == int(n)
    }
    if re.search(r"俩|\bboth\b", words):
        limits.add(2)
    return frozenset(limits)


def count_attested(text: str, value: int | str) -> bool:
    """A bounded group cannot grant an unbounded all, including via selection."""
    limits = explicit_count_limits(text)
    if value == "all":
        return not limits and selection_attested(_positive(text), "all")
    return type(value) is int and value in limits


def _reference_evidence(
    literals: ClauseLiterals, role: str, fields: dict, named_refs: frozenset[str]
) -> bool:
    """A declared handle alone is not a user's reference."""
    if "ref" in fields and "relation" not in fields:
        # A spatial phrase is evidence for a selector, never for an
        # arbitrary frozen object. Only independently checked names, IDs
        # or genuine references may license a bare handle.
        refs = literals.references
        return bool(
            role in named_refs
            and literals.text
            or refs.ids
            or refs.history
            or literals.mentions_holding
            or _IDENTITY_REFERENCE.search(literals.text)
        )
    if "relation" in fields:
        return bool(
            "ref" in fields
            and role in named_refs
            and literals.text
            or has_object_relative_language(literals.text)
            and not literals.placement[0]
            or re.search(
                r"[里内上]$|\b(?:in|on|into|onto)\b", literals.text, re.IGNORECASE
            )
        )
    return False


def _amendment(
    quote: str, changes: dict, named_refs: frozenset[str], compared: frozenset[str]
) -> None:
    """Require positive operand evidence when borrowing a dangerous capability."""
    text = _positive(quote)
    literals = ClauseLiterals(text)
    for role, fields in changes.items():
        if not fields:
            raise ValueError("context_change_evidence_missing")
        if "undo" in fields:
            if not _UNDO.search(text) or len(fields) != 1:
                raise ValueError("context_change_evidence_missing")
            continue
        if "exclude" in fields:
            if not (
                EXCLUSION_CUE.search(quote)
                or _WITHDRAW.search(quote)
                or _SHORT_VETO.search(quote)
                or _NEGATIVE_SCOPE.search(quote)
            ):
                raise ValueError("context_change_evidence_missing")
            if len(fields) == 1:
                continue
        selector = fields.get("selection") or fields.get("first")
        if "count" in fields and not count_attested(quote, fields["count"]):
            raise ValueError("context_change_evidence_missing")
        if selector == "clear":
            selector = None
        elif selector and not (
            count_attested(quote, selector)
            if selector == "all"
            else selection_attested(text, selector, supported_pair=role in compared)
        ):
            raise ValueError("context_change_evidence_missing")
        relation = fields.get("relation")
        axis = relation if relation in DIRECTIONAL_LANDINGS else fields.get("direction")
        if axis and not direction_attested(text, axis):
            raise ValueError("context_change_evidence_missing")
        if (
            relation
            and not axis
            and any(direction_attested(text, key) for key in DIRECTIONAL_LANDINGS)
        ):
            raise ValueError("context_change_evidence_missing")
        if "basis" in fields and fields["basis"] != explicit_distance_basis(text):
            raise ValueError("context_change_evidence_missing")
        # The compiler checks actual values, aliases and reference ownership.
        if not (
            selector
            or axis
            or "count" in fields
            or "basis" in fields
            and fields["basis"] == explicit_distance_basis(text)
            or "name" in fields
            and fields["name"].casefold() in text.casefold()
            or "distance" in fields
            and literals.lengths
            or ("color" in fields or "paint" in fields)
            and literals.colors
            or _reference_evidence(literals, role, fields, named_refs)
        ):
            raise ValueError("context_change_evidence_missing")


def check_step(
    *,
    quote: str,
    instruction: str,
    route: str,
    prior_route: str | None = None,
    changes: dict | None = None,
    previous: str = "",
    named_refs: frozenset[str] = frozenset(),
    compared: frozenset[str] = frozenset(),
    has_subject: bool = False,
) -> None:
    """Check an individual new clause or a revised operand before activation."""
    if route not in _ROUTES or (changes and route != prior_route):
        raise ValueError("context_change_conflict")
    if not quote.strip() or not instruction.strip():
        raise ValueError("context_empty_step")
    # A route or a mention of an old instruction alone confers no permission.
    inherited = previous if changes else ""
    positive = _positive(quote)
    original = requests_original_scene(positive)
    if requests_original_scene(instruction) and not (
        original or requests_original_scene(inherited)
    ):
        raise ValueError("context_original_not_authorized")
    if (
        changes
        and requests_original_scene(quote)
        and not (original and requests_original_scene(inherited))
    ):
        raise ValueError("context_original_not_authorized")
    if route == "scene_query":
        return
    signals = evidence(quote)
    # A leading preference marker by itself is not an interrogative.
    # A second alternative or an actual question must still not authorize work.
    preference = (
        (
            changes
            or (
                has_subject
                and route == "robot_task"
                and _IDENTITY_REFERENCE.search(positive)
                and set(_cues(positive)) == {"R"}
            )
        )
        and signals.get("Q") == ["还是"]
        and quote.strip().startswith("还是")
        and quote.count("还是") == 1
        and not re.search(r"[?？]|[吗么呢]|或者", quote)
    )
    if (
        ("Q" in signals and (changes or len(signals) == 1) and not preference)
        or is_cancel(quote)
        or _PAUSE.search(quote)
        or not changes
        and _withdraws_plan(positive)
        and not evidence(_WITHDRAW.sub(" ", positive))
    ):
        raise ValueError("context_action_ambiguous")
    if not changes:
        clause = instruction.casefold().strip(" ，。,;；!！")
        if (
            clause
            and clause not in positive.casefold()
            and any(
                clause in span[1].casefold() for span in _NEGATIVE_SCOPE.finditer(quote)
            )
        ):
            raise ValueError("context_negation_dropped")
    # An attribute noun is a router hint, not an imperative. It occurs in
    # reports as well as edits, and cannot on its own authorize a write.
    if (
        set(signals) == {"E"}
        and all(_ATTRIBUTE_NOUN.fullmatch(term) for term in signals["E"])
        and not ClauseLiterals(quote).colors
    ):
        raise ValueError("context_write_not_authorized")
    editing = _editing(quote, signals)
    narrowing = bool(
        changes
        and all(set(fields) <= {"undo", "exclude"} for fields in changes.values())
    )
    if route == "robot_task":
        if changes:
            if (
                not _motion(inherited)
                or editing
                and not narrowing
                or set(signals) == {"L"}
                and _ARRANGEMENT_VERB.search(quote)
                or _NO_ROBOT.search(quote)
            ):
                raise ValueError("context_motion_not_authorized")
            _amendment(quote, changes, named_refs, compared)
        elif not _motion(quote, preference=bool(preference), bound_subject=has_subject) or not _motion(
            instruction, preference=bool(preference), bound_subject=has_subject
        ):
            raise ValueError("context_motion_not_authorized")
        elif quote != instruction and any(
            isolated_skill_matches(quote, source)
            and isolated_skill_matches(instruction, opposite)
            for source, opposite in _OPPOSITE.items()
        ):
            raise ValueError("context_action_conflict")
        return
    if not narrowing and (
        set(signals) == {"R"}
        or route == "scene_edit"
        and set(signals) == {"L"}
        and (not changes or _ARRANGEMENT_VERB.search(quote))
        or route == "scene_layout"
        and set(signals) == {"E"}
        and editing
    ):
        raise ValueError("context_action_conflict")
    if not changes and not evidence(positive) and not _allowed(quote):
        if route == "scene_edit" and _mentioned(quote):
            raise ValueError("context_edit_effect_not_authorized")
        raise ValueError("context_write_not_authorized")
    if route == "scene_edit":
        prior = _allowed(inherited) if inherited else set()
        claimed = _allowed(instruction)
        granted = _allowed(quote)
        if changes and claimed - prior:
            raise ValueError("context_operation_changed")
        if changes:
            if not prior and granted and editing and not narrowing:
                raise ValueError("context_edit_effect_not_authorized")
            if not narrowing and (
                prior & _vetoes(quote)
                or ("R" in signals or editing)
                and not prior <= granted
            ):
                raise ValueError("context_edit_effect_not_authorized")
            _amendment(quote, changes, named_refs, compared)
        if claimed - (granted | prior):
            raise ValueError("context_edit_effect_not_authorized")


def _actions(turn: BrainTurn) -> tuple[str, ...]:
    if turn.task_intent:
        return tuple(op.task_type.value for op in turn.task_intent.operations)
    if turn.scene_edit:
        return tuple(op.operation for op in turn.scene_edit.operations)
    return ()


@dataclass(frozen=True)
class StepAuthority:
    """A request-private, immutable result of checking one quoted action.

    Never deserialize authority from a checkpoint, the model or a browser.
    A typed operation must still prove its effect against this exact grant.
    """

    owner: str
    step: str
    revision: int
    quote: str
    instruction: str
    route: str
    previous: str
    delta_json: str

    @classmethod
    def authorize(cls, owner, part, arguments):
        check_step(**arguments)
        return cls(
            owner=owner,
            step=part.key,
            revision=part.origin.revision,
            quote=arguments["quote"],
            instruction=arguments["instruction"],
            route=arguments["route"],
            previous=arguments.get("previous", ""),
            delta_json=json.dumps(arguments.get("changes"), sort_keys=True),
        )

    def verify(self, owner, part, turn, previous):
        if (
            owner != self.owner
            or part.key != self.step
            or part.origin.revision != self.revision
            or part.instruction != self.instruction
            or part.route != self.route
            or turn.turn_kind != self.route
        ):
            raise ValueError("context_action_conflict")
        if turn.status == "accepted":
            _check_effect(
                turn=turn,
                quote=self.quote,
                instruction=self.instruction,
                old=self.previous,
                changes=json.loads(self.delta_json),
                previous=previous,
            )


def check_operation(
    *,
    quote: str,
    instruction: str,
    turn: BrainTurn,
    previous: BrainTurn | None = None,
    changes: dict | None = None,
    route: str | None = None,
    prior_route: str | None = None,
    previous_instruction: str = "",
    previous_quote: str = "",
    named_refs: frozenset[str] = frozenset(),
    compared: frozenset[str] = frozenset(),
) -> None:
    """Check the actual U payload before its operations are merged or committed."""
    if turn.status != "accepted":
        return
    if route is not None and route != turn.turn_kind:
        raise ValueError("context_action_conflict")
    old = (
        previous_quote
        or previous_instruction
        or (previous.instruction if previous else "")
    )
    check_step(
        quote=quote,
        instruction=instruction,
        route=turn.turn_kind,
        changes=changes,
        prior_route=prior_route or (previous.turn_kind if previous else None),
        previous=old,
        named_refs=named_refs,
        compared=compared,
    )
    _check_effect(
        turn=turn,
        quote=quote,
        instruction=instruction,
        old=old,
        changes=changes,
        previous=previous,
    )


def _check_effect(*, turn, quote, instruction, old, changes, previous):
    """The U payload can narrow or implement a grant, never promote it."""
    actions = _actions(turn)
    if (
        changes
        and previous
        and previous.status == "accepted"
        and (previous.turn_kind != turn.turn_kind or actions != _actions(previous))
    ):
        from .manifest.membership import verified_withdrawal

        if not verified_withdrawal(previous, turn, changes):
            raise ValueError("context_operation_changed")
    if turn.task_intent:
        if "pick_and_place" in actions:
            stated = _positive(quote)
            if _PICK.search(stated) and not _TRANSFER.search(stated):
                raise ValueError("context_motion_not_authorized")
        denied = prohibited_actions(quote, prior_action=True)
        if denied and denied.intersection(actions):
            raise ValueError("context_negation_dropped")
        if any(
            action in _OPPOSITE
            and isolated_skill_matches(old if changes else quote, _OPPOSITE[action])
            for action in actions
        ):
            raise ValueError("context_action_conflict")
    if turn.scene_edit:
        prior = old if changes else ""
        was_original = (
            previous.scene_edit.scene_basis == "original"
            if changes and previous and previous.scene_edit
            else requests_original_scene(prior)
        )
        if (turn.scene_edit.scene_basis == "original") != (
            was_original or requests_original_scene(_positive(quote))
        ):
            raise ValueError("context_original_not_authorized")
        effects = _RETIRE.intersection(actions)
        inherited = _allowed(prior) if prior else set()
        if changes and effects - inherited:
            raise ValueError("context_operation_changed")
        if effects - (_allowed(quote) | inherited) or effects - (
            _allowed(instruction) | inherited
        ):
            raise ValueError("context_edit_effect_not_authorized")


def check_removal(*, quote: str, previous: str, replacement: bool = False) -> None:
    """Validate the withdrawal evidence. The manifest supplies the exact old UID."""
    positive = _positive(quote)
    if not previous.strip() or set(evidence(quote)) == {"Q"} or _protects_plan(quote):
        raise ValueError("context_removal_not_authorized")
    # Maintaining a state can withdraw its contrary action, never add a
    # different action or revoke an unrelated step.
    preserved = re.search(
        r"\b(?:keep|leave)\s+[^.,?!;]{0,64}?\b(open|closed|shut)\b|保持[^，。?!；]{0,10}(打开|开启|关闭|关上)",
        positive,
        re.I,
    )
    if preserved and not re.search(r"[?？]", quote):
        condition = (preserved.group(1) or preserved.group(2)).casefold()
        if isolated_skill_matches(
            previous, "close" if condition in {"open", "打开", "开启"} else "open"
        ):
            return
    if (
        is_cancel(quote)
        or _WITHDRAW.search(positive)
        or _STEP.search(positive)
        and "remove" in _allowed(positive)
    ):
        return
    # A veto on a withdrawal itself is not permission to drop an item.
    negated = positive != quote.strip(" ，。,;；!！")
    if negated and (
        _WITHDRAW.search(quote)
        or _STEP.search(quote)
        and "E" in evidence(quote)
        or "remove" in (_mentioned(quote) - _allowed(previous))
    ):
        raise ValueError("context_removal_not_authorized")
    if replacement and any(
        t.casefold() in _MODIFIERS for t in evidence(positive).get("E", ())
    ):
        return
    if negated:
        denied = prohibited_actions(quote, prior_action=True)
        if not denied or any(
            isolated_skill_matches(previous, skill) for skill in denied
        ):
            return
    raise ValueError("context_removal_not_authorized")


def _restated_constraint(quote: str, previous: str, signals: dict) -> bool:
    """In a proven pure permutation no argument or operation can change."""
    current = ClauseLiterals(quote)
    if not (
        current.references.history
        or _IDENTITY_REFERENCE.search(quote)
        or re.search(r"原[有来本先]", quote)
    ):
        return False
    old = ClauseLiterals(previous)
    if (
        current.references.ids - old.references.ids
        or set(current.colors) - set(old.colors)
        or current.lengths
    ):
        return False
    if "Q" in signals:
        # The ambiguous connective can mark preservation. Never drop a
        # question mark, an alternative action or a second order decision.
        if signals["Q"] != ["还是"] or quote.count("还是") != 1:
            return False
        left, _, right = quote.partition("还是")
        if evidence(left) or _ORDER.search(left) and _ORDER.search(right):
            return False
        signals = evidence(right)
    return (
        set(signals) == {"R"} and len(signals["R"]) == 1 and "R" in evidence(previous)
    )


def explicit_resumption(quote: str) -> bool:
    """A necessary signal only. A negation, pause or question can still veto."""
    return bool(_RESUME.search(quote))


def _unchanged(quote):
    """Neither form of resumption has a field for changing an operand."""
    literals = ClauseLiterals(quote)
    if (
        any(
            m.search(quote)
            for m in (
                _NEGATIVE_SCOPE,
                _SHORT_VETO,
                _VETO_WORD,
                _PAUSE,
                _NO_ROBOT,
                EXCLUSION_CUE,
                _WITHDRAW,
            )
        )
        or re.search(r"[?？]|吗\s*[。.!！]?$", quote.rstrip())
        or is_cancel(quote)
        or requests_original_scene(quote)
        or literals.lengths
        or literals.colors
        or literals.references.ids
        or literals.actors
        or may_change_members(quote)
        or re.search(
            r"换|不(?:继续|对)|呢[。.!！ ]*$|\b(?:different|no)\b", quote, re.IGNORECASE
        )
        or explicit_count_limits(quote) - {1}
        or any(direction_attested(quote, key) for key in DIRECTIONAL_LANDINGS)
        or any(
            selection_attested(quote, key)
            for key in (
                "leftmost",
                "rightmost",
                "frontmost",
                "backmost",
                "highest",
                "lowest",
                "nearest",
                "farthest",
                "middle",
            )
        )
    ):
        raise ValueError("context_reuse_not_authorized")


def check_confirmation(quote, prior):
    """Confirm a single bound proposal without changing its skill or operands."""
    if not _IDENTITY_REFERENCE.search(quote) and not (
        explicit_resumption(quote) and set(evidence(quote)) == {"R"}
    ):
        check_reuse(quote=quote, previous=prior.instruction, permutation=False)
        return
    _unchanged(quote)
    if evidence(quote):
        check_step(
            quote=quote,
            instruction=prior.instruction,
            route="robot_task",
            has_subject=True,
        )
        turn = BrainTurn.model_validate(prior.canonical)
        # A restated verb must match the original evidence or the one
        # canonical pickup. A general robot cue alone proves neither.
        verbs = {v.casefold() for v in _cues(quote).get("R", ())}
        old = {v.casefold() for v in evidence(prior.instruction).get("R", ())}
        if "grasp" in _actions(turn):
            verbs -= {
                "拿",
                "抓",
                "取",
                "夹",
                "提",
                "捡",
                "pick",
                "grasp",
                "grab",
                "lift",
            }
        if verbs - old:
            raise ValueError("context_reuse_not_authorized")
        _check_effect(
            turn=turn,
            quote=quote,
            instruction=prior.instruction,
            old=prior.instruction,
            changes=None,
            previous=None,
        )
        if _TRANSFER.search(quote) and "grasp" in _actions(turn):
            raise ValueError("context_reuse_not_authorized")


def check_reuse(*, quote: str, previous: str, permutation: bool, resume_pattern=None) -> None:
    """Only an explicit permutation or resumption may activate an all-old list."""
    from ..semantic_context import ACTIVE
    frame = ACTIVE.get()
    if frame and frame.authorizing and frame.retry_grant:
        from ..semantic_planning.lifecycle import _RETRY
        resume_pattern = _RETRY
    grant = _ORDER if permutation else resume_pattern or _RESUME
    if not permutation:
        _unchanged(quote)
    if (
        not previous.strip()
        or not grant.search(quote)
        or is_cancel(quote)
        or _PAUSE.search(quote)
        # The general edit detector permits polite questions. A question
        # cannot independently authorize replay of an entire pending plan.
        or re.search(r"[?？]|吗\s*[。.!！]?$", quote.rstrip())
    ):
        raise ValueError("context_reuse_not_authorized")
    # Never strip matched phrases before checking questions. A marker for
    # precedence may itself contain an alternative or a negative.
    if (
        _NEGATIVE_SCOPE.search(quote)
        or _SHORT_VETO.search(quote)
        or _VETO_WORD.search(quote)
        or re.search(r"不[要用][,.。，!！ ]*$", quote)
    ):
        raise ValueError("context_reuse_not_authorized")
    signals = evidence(quote)
    markers = [hit.span() for hit in grant.finditer(quote)]
    if permutation and any(
        quote[:start].rstrip().endswith(("不", "别", "勿")) for start, _ in markers
    ):
        raise ValueError("context_reuse_not_authorized")

    def independent(token):
        # Some short verb detectors tokenize across the boundary of a
        # schedule marker. A second, distinct occurrence must still veto.
        return any(
            not any(hit.start() < end and hit.end() > start for start, end in markers)
            for hit in re.finditer(re.escape(token), quote, re.I)
        )

    extra = any(
        k == "Q" or independent(token)
        for k, words in signals.items()
        for token in words
    )
    if extra and not (permutation and _restated_constraint(quote, previous, signals)):
        raise ValueError("context_reuse_not_authorized")


def check_completed_motion(snapshot, plan):
    """A bare replacement magnitude cannot grant a second relative move.

    A matched prior move, even if its displacement is known, is no longer
    pending. Only an explicit new action is authorized by this update.
    """
    for p in plan.actions:
        if p.route != "scene_edit":
            continue
        quote = plan.source(p.key)
        if not ClauseLiterals(quote).lengths or any(
            token.casefold().strip() not in _MODIFIERS
            for token in evidence(quote).get("E", ())
        ):
            continue
        recent = snapshot.memory.get("recent", [])
        for row in reversed(recent):
            if row.get("outcome") != "scene_updated":
                continue
            if any("translate" in f["operations"] for f in row.get("steps", [])):
                raise ValueError("context_committed_distance_unclear")
            break


def check_retained(
    *, quote: str, retained: tuple[str, ...], current: tuple[str, ...]
) -> None:
    """A read or an independent edit cannot launch an unrelated pending write.

    Called only for updates mixing reused steps with new or amended steps.
    Individual vetoes and role exclusions belong to their declared steps.
    """
    writes = set(retained) - {"scene_query"}
    if not writes:
        return
    active = set(current) - {"scene_query"}
    if not active or is_cancel(quote) or _PAUSE.search(quote):
        raise ValueError("context_reuse_not_authorized")
    if "robot_task" in writes and _NO_ROBOT.search(quote):
        raise ValueError("context_motion_not_authorized")
    if writes.intersection({"scene_edit", "scene_layout"}) and _NO_EDIT.search(quote):
        raise ValueError("context_write_not_authorized")
    if writes - active:
        # Distinct domains can be coordinated explicitly. A short operand
        # answer already passed its same-step authorization in check_step.
        text = _positive(quote)
        linked = (
            _LEADING_LINK.match(text)
            or _INSERT.search(text)
            or _RESUME.search(text)
            or _ORDER.search(text)
        )
        if not linked and (
            _editing(text, evidence(text)) or _allowed(text) or _motion(text)
        ):
            raise ValueError("context_reuse_not_authorized")


def check_cancel(*, quote: str, pending: int) -> None:
    """Never let a targeted withdrawal or a new task disappear into cancel."""
    if is_cancel(quote):
        return
    positive = _positive(quote)
    # Mask the cancellation itself: the Chinese verb contains a character
    # shared with a physical action. Preserve any separate imperative.
    remaining = _WITHDRAW.sub(" ", positive)
    withdrawal = (
        _WITHDRAW.search(positive)
        or _NEGATIVE_SCOPE.search(quote)
        or _SHORT_VETO.search(quote)
    )
    if (
        not withdrawal
        or _protects_plan(quote)
        or _WITHDRAW.search(quote)
        and not _WITHDRAW.search(positive)
        or evidence(remaining)
        or _RESUME.search(remaining)
    ):
        raise ValueError("context_cancel_scope_invalid")
    if pending > 1:
        _, count = _group_extent(positive)
        whole = selection_attested(positive, "all") or re.search(
            r"全取消|整个(?:目标|任务|计划)|\b(?:everything|whole (?:plan|task))\b",
            positive,
            re.IGNORECASE,
        )
        if (
            not whole
            or EXCLUSION_CUE.search(positive)
            or count is not None
            and count != pending
        ):
            raise ValueError("context_cancel_scope_invalid")
