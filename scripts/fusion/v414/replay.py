"""Replay a graph-first request, using a frozen camera only if explicitly requested."""

import sys
from argparse import Namespace
from pathlib import Path

from scripts.fusion.v412 import replay_single as suite

original = suite.plan


def run(**kw):
    current = kw.pop("images")
    result = original(**kw, images=[], graph_first=True, allow_view=True)
    if result["status"] == "needs_view":
        result = original(**kw, images=current, graph_first=True)
        result["view_needed"] = True
    return result


if __name__ == "__main__":
    suite.plan = run
    suite.run(Namespace(out=Path(sys.argv[1]), ids=None))
