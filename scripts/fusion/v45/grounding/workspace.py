"""Run boundaries for the post-V4.5 grounding experiment."""

import os
from pathlib import Path

from shared45 import R
from transfer.paths import OUT as PREVIOUS

ROOT = Path(os.environ["Q"]).resolve()
if ROOT.parent != R.parent or ROOT in (PREVIOUS, R):
    raise ValueError("Q must be an independent fusion-v45 experiment")
