"""One disposable, pinned GGUF per experiment. No shared download cache."""

import concurrent.futures
import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

G = 1 << 30


class Budget:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.events = self.root / "storage_audit.json"
        self.file = self.root / "candidate.gguf"
        self.lock = threading.Lock()

    def check(self, stage, pending=0):
        with self.lock, (self.root / ".audit.lock").open("a") as guard:
            fcntl.flock(guard, fcntl.LOCK_EX)
            used = int(subprocess.check_output(["du", "-sb", self.root]).split()[0])
            free = shutil.disk_usage(self.root).free
            size = self.file.stat().st_size if self.file.exists() else 0
            ok = (
                free - pending >= 25 * G
                and used + pending <= 12 * G
                and used - size < 1.5 * G
            )
            history = (
                json.loads(self.events.read_text()) if self.events.exists() else []
            )
            history.append(
                {
                    "at": time.time(),
                    "stage": stage,
                    "used": used,
                    "free": free,
                    "weight": size,
                    "ok": ok,
                }
            )
            tmp = self.events.with_suffix(".tmp")
            tmp.write_text(json.dumps(history))
            tmp.replace(self.events)
            if not ok:
                raise RuntimeError("storage_limit")

    def download(self, name):
        spec = json.loads((self.root / "weights.json").read_text())[name]
        size = spec["size"]
        self.check(name, size)
        with self.file.open("xb") as f:
            self.file.with_suffix(".owner").write_text(str(os.fstat(f.fileno()).st_ino))
            os.posix_fallocate(f.fileno(), 0, size)

            def chunk(start):
                if not start % (64 << 20):
                    self.check(name + str(start))
                end = min(size, start + (16 << 20)) - 1
                for trial in range(4):
                    data = subprocess.run(
                        [
                            "curl",
                            "-fsSL",
                            "--max-time",
                            "120",
                            "--range",
                            f"{start}-{end}",
                            "--max-filesize",
                            str(end - start + 1),
                            spec["url"],
                        ],
                        capture_output=True,
                        check=False,
                    )
                    if not data.returncode and len(data.stdout) == end - start + 1:
                        if os.pwrite(f.fileno(), data.stdout, start) != len(
                            data.stdout
                        ):
                            raise OSError("short write")
                        return
                    time.sleep(1 + trial)
                raise OSError(
                    (start, data.returncode, len(data.stdout), data.stderr[:130])
                )

            with concurrent.futures.ThreadPoolExecutor(12) as pool:
                for i, _ in enumerate(pool.map(chunk, range(0, size, 16 << 20))):
                    if i % 16 == 0:
                        print(name, i * (16 << 20), size, flush=True)
        with self.file.open("rb") as f:
            sha = hashlib.file_digest(f, "sha256").hexdigest()
        if sha != spec["sha256"]:
            raise OSError("checksum error " + sha)
        self.check(name + " verified " + sha)

    def clean(self):
        owner = self.file.with_suffix(".owner")
        if not owner.exists():
            return
        if self.file.is_symlink() or owner.read_text() != str(self.file.stat().st_ino):
            raise RuntimeError("unowned weight")
        self.file.unlink()
        owner.unlink()
        self.check("removed")


if __name__ == "__main__":
    import sys

    b = Budget(os.environ["R"])
    try:
        b.download(sys.argv[1])
    except BaseException:
        b.clean()
        raise
