"""Isolation boundary. T is a fresh run, R is the read-only V4.5 benchmark."""

import os
from pathlib import Path

from shared45 import R

OUT = Path(os.environ["T"]).resolve()
if OUT.parent != R.parent or OUT == R:
    raise RuntimeError("set T to a separate fusion-v45 run")
PROJECT = Path(__file__).resolve().parents[4]
