"""One extra prompt ablation for the non-catalog pending-goal path, never a new router."""

from unittest.mock import patch
from collections import Counter
import sys
from robot_agent_brain.context_v3.manifest import reader
from continuity46 import repeat
from guarded46 import GuardedLab
from judge46 import load
from paths46 import ROOT, freeze, read
from review46 import memory

GUIDANCE = (
    "待办的操作类型不可作为参数修改。请区分回答待办与另起任务。"
    "若本轮给出独立、对象齐全、不依赖待办的新动作，且与待办的操作类型不同，"
    "使用 new_task 原样提交新动作。不要为了保留待办而把新动作改写成旧动作的参数修订。"
    "若仅补充、修正原动作的条件，使用 update，保留未修改字段。取消与状态询问仍按原协议。"
)


class PurposeLab(GuardedLab):
    def turn(self, text, *, hook=None, **kwargs):
        prompt = reader._prompt

        def instruct(view):
            base = prompt(view)
            if (
                not view.pending
                or view.fresh
                or view.blocked
                or any("catalog_choice" in r for r in view.memory.get("pending", []))
            ):
                return base
            if hook:
                hook.trace["clarify_intent_prompt"] = True
            return base + "\n" + GUIDANCE

        with patch.object(reader, "_prompt", instruct):
            return super().turn(text, hook=hook, **kwargs)


def execute(name, attempt=None):
    lab = {"control": GuardedLab, "purpose": PurposeLab}[name]
    folder = "diagnostic/pending/" + name
    affected = sorted(
        case["id"]
        for case in memory()
        if load(ROOT / ("primary/memory/records/" + case["id"] + ".json"))["turns"][1]["route"].get(
            "reason"
        )
        == "pending_goal"
    )
    if attempt is not None:
        assert attempt in (2, 3) and name == "purpose"
        affected = [
            r["id"] for r in read(ROOT / "diagnostic/pending/control/results.json") if not r["correct"]
        ]
        folder += "-repeat-" + str(attempt)
        if attempt % 2:
            affected.reverse()
    freeze(
        ROOT / folder / "config.json", dict(ids=affected, prompt=GUIDANCE if name == "purpose" else None)
    )
    repeat("C", folder, affected, lab_type=lab)
    rows = memory(folder, partial=True)
    assert len(rows) == len(affected)
    for row in rows:
        a, b = load(ROOT / folder / "records" / (row["id"] + ".json"))["turns"]
        assert not a["route"].get("clarify_intent_prompt")
        row["extra"] = b["route"].get("clarify_intent_prompt", False)
        row["intent"] = (
            b["result"]["metrics"].get("context_decomposition", {}).get("decision", {}).get("intent")
        )
        row["proof"] = folder + "/records/" + row["id"] + ".json"
    freeze(ROOT / folder / "results.json", rows)
    print(Counter((r["correct"], r["extra"]) for r in rows))


if __name__ == "__main__":
    if sys.argv[1] == "repeat":
        for n in (2, 3):
            execute("purpose", n)
    else:
        execute(sys.argv[1])
