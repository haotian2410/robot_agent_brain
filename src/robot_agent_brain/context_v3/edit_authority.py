"""V3 permissions for operations that retire object identities.

JEV selects a domain. Within the edit domain neither a completion nor U may
introduce a destructive effect. Multiple operands can share one predicate.
"""

from __future__ import annotations

import re

from ..models.fusion_domains import is_color_change
from ..semantics.action_language import _ATTRIBUTE_NOUN, _NEGATIVE_SCOPE, _NO_EDIT, _NO_ROBOT, evidence
from ..semantics.recovery_selection import bare_comparison

# Subsets of the shared edit glossary. A generic change, move or appearance
# predicate does not imply the right to retire an instance.
_PREDICATES = {
    "remove": {
        "删除", "移除", "去除", "去掉", "删掉", "删去", "删了", "删光", "全删", "都删", "删",
        "清掉", "清除", "清空", "remove", "delete", "erase", "clear",
    },
    "replace": {"替换", "更换", "换成", "换为", "换掉", "replace", "swap out"},
}
# The common negative spans cover 不要/别/禁止/don't/without. A short veto
# or a request to undo a deletion also cannot grant a destructive effect.
_VETO_WORD = re.compile(
    r"不(?:准|允许|可|能|再|得|是)|不(?=删|移除|换|替换|更换|清空)|并非|而非|勿|严禁|撤销|取消|恢复|还原|停止|暂停"
    r"|\b(?:undo|restore|cancel|stop|skip|cannot|mustn['’]t|shouldn['’]t|not|instead of|rather than)\b",
    re.IGNORECASE,
)
_NO_OBJECT = re.compile(r"\b(?:nothing|neither|none)\b", re.IGNORECASE)


def _mentioned(text):
    # Normalize the monosyllabic verb only for this evidence lookup.
    words = evidence(re.sub(r"删(?!除|掉|去|了|光|的|过)", "删除", text))
    if "Q" in words:
        return set()
    terms = {word.casefold() for word in words.get("E", ())}
    return {effect for effect, forms in _PREDICATES.items() if forms & terms}


def _vetoes(text):
    if _NO_EDIT.search(text) or _NO_OBJECT.search(text):
        return set(_PREDICATES)
    # An operator can explicitly exclude robot actuation while asking for
    # a direct editor action. Do not attach that veto to the editor verb.
    spans = _NEGATIVE_SCOPE.finditer(_VETO_WORD.sub("不要", _NO_ROBOT.sub(" ", text)))
    return {effect for span in spans for effect in _mentioned(span[1])}


def _allowed(text):
    effects = _mentioned(text)
    if not effects:
        return effects
    attribute = _ATTRIBUTE_NOUN.search(text)
    if attribute and re.match(r"(?:$|(?:from|of)\b)", text[attribute.end():].strip("，。,!！. "), re.I):
        return set()
    if "replace" in effects and (
        is_color_change(re.sub(r"\b(?:replace|swap out)\b", "change", text, flags=re.I))
        or attribute or bare_comparison(text)
    ):
        effects.discard("replace")
    return effects - _vetoes(text)


def _inherited(prior, source, completed, *, slot=False):
    if prior is None or prior.route != "scene_edit" or _NEGATIVE_SCOPE.search(source) or _VETO_WORD.search(source):
        return set()
    # A slot amendment can retain the original effect. A new predicate
    # cannot borrow that authority even when the same noun was mentioned.
    selector = bare_comparison(source)
    if not selector and (evidence(source) or not (slot or source.strip("，。,!！. ") in completed)):
        return set()
    granted = _allowed(prior.instruction)
    if prior.canonical:
        edit = prior.canonical.get("scene_edit") or {}
        granted &= {op["operation"] for op in edit.get("operations", ())}
    return granted


def check_completion(snapshot, decision, current, pending):
    """Compare the C+D wording with its own source, before any child starts."""
    prior = (
        snapshot.pending[0]
        if snapshot.pending and decision.intent in {"continue", "revise"} and decision.replace_scope == "first"
        else None
    )
    for step, part in zip(decision.steps, current, strict=True):
        if part.route != "scene_edit" or step.instruction == step.source_text:
            continue
        required = _allowed(step.instruction)
        if not required:
            continue
        granted = _allowed(step.source_text)
        if step.step == 1 and required - granted:
            granted |= _inherited(prior, step.source_text, step.instruction)
        if required - granted:
            raise ValueError("context_edit_effect_not_authorized")

    for i, part in enumerate(pending):
        if part.route != "scene_edit":
            continue
        required = _allowed(part.instruction)
        if not required:
            continue
        if required & _vetoes(snapshot.current):
            raise ValueError("context_edit_effect_not_authorized")
        if i == 0 and decision.change and required - (
            _allowed(snapshot.current) | _inherited(prior, snapshot.current, part.instruction, slot=True)
        ):
            raise ValueError("context_edit_effect_not_authorized")


def check_effects(turn, instruction):
    """Check the accepted typed operations, including reused canonical turns."""
    if turn.status != "accepted" or not turn.scene_edit:
        return
    effects = {op.operation for op in turn.scene_edit.operations}.intersection(_PREDICATES)
    if effects and effects - _allowed(instruction):
        raise ValueError("context_edit_effect_not_authorized")
