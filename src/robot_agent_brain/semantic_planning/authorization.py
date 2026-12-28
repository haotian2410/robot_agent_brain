"""One classifier decision for a transfer. Only the binder can produce a proposal.

The previous two readouts still share an embedding. A negative motion constraint,
an incompatible domain or a bad argument cannot be waived by a high model score.
No expression here resolves an object, replaces a user role or chooses a task.
"""

from __future__ import annotations

import re

from robot_agent_brain.models.task_decomposition import isolated_constraint
from robot_agent_brain.semantics.action_language import (
    _INTRODUCED_OBJECT,
    _NO_ROBOT,
    prohibited_actions,
)
from robot_agent_brain.semantics.task_domain_policy import explicit_dual_arm

from .lexical import _QUESTION
from .parser import Abstain

TASK_MIN = 0.12
DOMAIN_MIN = 0.30
TRANSFER = "PickAndPlace"


def combined(g, visual):
    """Allow two agreeing heads to pool surplus margin, never overrule a label.

    Require both first choices, at least half of each previous threshold, and a
    geometric mean of normalized margins >= 1. Only a grounded, affirmative,
    one-source transfer can complete this deferred decision.
    """
    if g["raw_task"] != TRANSFER or visual or g.get("domain") != "robot_task":
        return False
    a, b = g["margin"] / TASK_MIN, g["domain_margin"] / DOMAIN_MIN
    return min(a, b) >= 0.5 and a * b >= 1.0


def constraint_veto(text):
    """Conflict-only policy. An absent robot keyword isn't a conflicting order."""
    if isolated_constraint(text) or explicit_dual_arm(text):
        return "not_independent"
    if _NO_ROBOT.search(text) or prohibited_actions(text) != set():
        return "negated_or_limited"
    if _INTRODUCED_OBJECT.search(text):
        return "requires_new_instance"
    if _QUESTION.search(text):
        return "indirect_or_query"
    return None


_NON_COMMAND = re.compile(
    r"(?<!帮)我(?:们)?(?:把|将|刚|已)|有人|曾经|早就|(?:了|过)[吧呢啊呀嘛]?[。.!！]?$|"
    r"先不|刚才|刚刚|等[我你他她]|暂缓|暂停|编辑器|新[的建]|若是|只有|只要|一旦|"
    r"\b(?:already|later|earlier|before|after|when|if|new|same|back|was|were|editor|wait|never)\b|"
    r'["“”「」]',
    re.IGNORECASE,
)


def check_speech(text, tokens):
    if _NON_COMMAND.search(text):
        raise Abstain("context_or_non_command")
    for tok in tokens:
        if (
            tok.dep == "nsubj"
            and tok.pos == "PRON"
            and tok.key.casefold()
            in {
                "i",
                "we",
                "they",
                "he",
                "she",
                "somebody",
                "someone",
                "他",
                "她",
                "他们",
                "我们",
            }
        ):
            raise Abstain("reported_subject")


def decide(raw, text, visual):
    pooled = raw["task"] == "standard" and combined(raw, visual)
    task = TRANSFER if pooled else raw["task"]
    guard = constraint_veto(text) if task != "standard" else None
    candidate = "standard" if guard else task
    return dict(
        raw,
        pooled=pooled,
        authorized=candidate,
        binding_required=candidate == TRANSFER,
        guard=guard,
    )
