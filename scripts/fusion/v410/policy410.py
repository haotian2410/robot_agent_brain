"""V4.10 only runs in a process-local simulation lab, with execution disabled."""
from contextlib import contextmanager

from policy49 import activate as base
import roles410
import slots410
import support410


@contextmanager
def activate():
    with base(), roles410.activate(), slots410.activate(), support410.activate():
        yield
