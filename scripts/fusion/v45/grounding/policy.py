"""One classifier decision for a transfer. Only the binder can produce a proposal.

The previous two readouts still share an embedding. A negative motion constraint,
an incompatible domain or a bad argument cannot be waived by a high model score.
No expression here resolves an object, replaces a user role or chooses a task.
"""

from __future__ import annotations

import re

from heads45 import classify, protect
from stanza_slots import Abstain
from transfer.lexical import _QUESTION
from transfer.train import Branch

from robot_agent_brain.models.task_decomposition import isolated_constraint
from robot_agent_brain.semantics.action_language import (
    _INTRODUCED_OBJECT,
    _NO_ROBOT,
    evidence,
    prohibited_actions,
)
from robot_agent_brain.semantics.task_domain_policy import explicit_dual_arm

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


def veto(text, visual):
    blocker = constraint_veto(text)
    if blocker:
        return blocker
    # In camera-only modes do not invoke domain classification or load scene prompts.
    if not visual:
        conflicts = {"E", "L", "Q"}.intersection(evidence(text))
        if conflicts:
            return "domain_conflict_" + "".join(sorted(conflicts))
    return None


def decision(base, text, visual, *, pool=True):
    """Use the R2 readout, with no call to the old affirmative gate on transfers."""
    row = {k: v for k, v in base.items() if k not in ("guard", "authorized")}
    pooled = pool and row["task"] == "standard" and combined(row, visual)
    task = TRANSFER if pooled else row["task"]
    if task == TRANSFER:
        blocker = veto(text, visual)
        candidate = "standard" if blocker else task
    else:
        candidate, blocker = protect(task, text, visual)
    # 'authorized' names the legacy OneTask slot for the selected parser, not
    # permission to dispatch. The compiled preview is always non-executable.
    return dict(
        row,
        pooled=pooled,
        authorized=candidate,
        guard=blocker,
        binding_required=candidate == TRANSFER,
    )


class GroundedBranch(Branch):
    def decode(self, x, text, visual, original=None):
        if original is not None:
            raise ValueError("unsupported_readout")
        raw = classify(
            x,
            self.weights[visual],
            TASK_MIN,
            None if visual else self.domain,
            DOMAIN_MIN,
        )[0]
        return decision(raw, text, visual)


# Grammar must not interpret past statements, quotations, negated predicates
# or context changes as direct commands. Reuse the slot-level disjunction,
# quantity and unsupported-modifier checks. These cues never pick a skill.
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
