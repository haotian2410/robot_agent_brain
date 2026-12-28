"""Stop only a specific process launched here and still using its run log."""

import os
import signal
import sys
import time
from pathlib import Path

from shared45 import R


def stop(port):
    pid = int((R / f"runtime/{port}.pid").read_text())
    root = Path("/proc") / str(pid)
    if not root.exists():
        return
    args = (root / "cmdline").read_bytes().split(b"\0")
    log = (root / "fd/1").resolve()
    if not (
        args[0].endswith(b"/llama-server")
        and str(port).encode() in args
        and log.parent == R / "logs"
        and log.name.startswith(f"serve-{port}-")
    ):
        raise RuntimeError("not owned")
    os.kill(pid, signal.SIGTERM)
    for i in range(100):
        if not root.exists():
            return
        time.sleep(0.1)
    raise TimeoutError(pid)


if __name__ == "__main__":
    for port in sys.argv[1:]:
        stop(port)
