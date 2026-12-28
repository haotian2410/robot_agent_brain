"""Repeat R2 and R3 in the same AB/BA order and the same private environment.

R2 /old and /new are the historical on-disk record layout reused by the scorers.
Changing a runner reference is always scoped to this isolated script.
"""

from contextlib import ExitStack
from unittest.mock import patch
import sys

import session_pairs as runner
import paired_modules as modules
import boundary_probes as probes
from runtime46 import Dual
from fastedit_r2 import Revised
from fastedit_r3 import FastEdit
from guard_r3 import LocalLab, WithEvidence
from guarded46 import GuardedLab
from lock_r3 import checked, dataset
from paths46 import ROOT, read
from bench46 import warm

original = runner.schedules
extra = {"spoken", "cautions", "transitions", "contrast"}


def schedules(suite):
    if suite in extra:
        for item in dataset(suite):
            doc = read(ROOT / "inputs/scenes" / (item["scene"] + ".json"))
            yield (
                doc,
                [(item["id"], q) for q in item.get("steps", [item["text"]])],
                item.get("new_task", False),
                item.get("restart", False),
            )
    elif suite == "supplement":
        # The original authoring tool uses its R2 scratch directory to
        # check disjointness. The exact data file is already locked here.
        from paths46 import lines

        for item in lines(ROOT / "round2/supplement.jsonl"):
            doc = read(ROOT / "inputs/scenes" / (item["scene"] + ".json"))
            yield doc, [(item["id"], item["text"])], False, False
    else:
        yield from original(suite)


class Session(runner.Local):
    def __init__(self, tag, cls, work):
        self.lab = (LocalLab if tag == "new" else GuardedLab)(work)
        self.engine = cls(self.lab.svc.app)
        self.tag = tag
        warm(self.engine, self.lab, work)

    def restart(self):
        with patch.object(runner, "GuardedLab", type(self.lab)):
            super().restart()

    def run(self, *args, **kwargs):
        with patch.object(runner, "Dual", WithEvidence if self.tag == "new" else Dual):
            return super().run(*args, **kwargs)


def run(suites):
    checked()
    with ExitStack() as stack:
        for module in (runner, modules, probes):
            for name, ref in (
                ("Engine", Revised),
                ("Revised", FastEdit),
                ("checked", checked),
            ):
                stack.enter_context(patch.object(module, name, ref))
        for name, ref in (("Local", Session), ("schedules", schedules)):
            stack.enter_context(patch.object(runner, name, ref))
        full = []
        for name in suites:
            if name in ("history", "robot"):
                modules.main(name)
            elif name == "probes":
                probes.run()
            else:
                full.append(name)
        if full:
            runner.main(full)


def repeat_variant(suites):
    """Re-run the corrected candidate against an independent session store.

    The initial interleaved benchmark and this verification are reported
    separately. Never combine the timing samples of these runs.
    """
    from locked_r2 import R2
    from paths46 import save
    import prefix46

    key = checked()
    candidate = Session("new", FastEdit, R2 / "new/runtime")
    try:
        for suite in suites:
            group_list = list(schedules(suite))
            for i, data in enumerate(group_list):
                result = candidate.run(suite, *data, key)
                print(suite, i + 1, len(group_list), data[1][0][0], result, flush=True)
            if suite == "continuation":
                prefix46.OUT = R2 / "new" / suite
                save(prefix46.OUT.with_suffix(".json"), prefix46.evaluate())
    finally:
        candidate.close()


if __name__ == "__main__":
    if sys.argv[1:2] == ["--repeat-new"]:
        repeat_variant(sys.argv[2:])
    else:
        run(sys.argv[1:])
