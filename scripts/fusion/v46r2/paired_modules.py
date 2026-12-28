"""Recheck the frozen 354-turn archive and robot cases independently, without model generation."""

from collections import Counter
from locked_r2 import checked, ROOT, R2
from runtime46 import Engine
from fastedit_r2 import Revised
from paths46 import save
from review46 import history, robot
from history46 import run
import bench46


def main(suite):
    checked()
    for tag, cls in (("new", Revised), ("old", Engine)):
        folder = "round2/" + tag
        if suite == "history":
            run(ROOT / folder / "history", engine_type=cls)
            out = history(folder + "/history")
            if tag == "new":
                save(ROOT / "audit/history.json", out)
            print(tag, len(out), Counter(v["alignment"] for v in out))
        elif suite == "robot":
            previous = bench46.Engine
            try:
                bench46.Engine = cls
                bench46.robot(R2 / tag)
            finally:
                bench46.Engine = previous
            out = robot(folder)
            print(tag, len(out), Counter((v["policy"], v["v46"]["policy_ok"]) for v in out))
        else:
            raise ValueError(suite)
        save(R2 / tag / (suite + ".json"), out)


if __name__ == "__main__":
    import sys

    for s in sys.argv[1:] or ["history", "robot"]:
        main(s)
