"""Run-owned, restartable, checksummed GGUF staging for the offline V4.4 sweep."""
import concurrent.futures as cf
import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

G = 1 << 30
BLOCK = 16 << 20
RESERVE = 2 * G


def atomic(p, data):
    tmp = p.with_name(p.name + ".pending")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2))
    tmp.replace(p)


class Pool:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.dir = self.root / "downloads"
        self.dir.mkdir(exist_ok=True)
        if self.dir.is_symlink():
            raise RuntimeError("unsafe directory")
        self.spec = json.loads((self.root / "weights.json").read_text())
        self.log = self.root / "storage_audit.json"
        self.lock = threading.Lock()

    def event(self, event, **extra):
        with self.lock, (self.dir / ".lock").open("a") as guard:
            fcntl.flock(guard, fcntl.LOCK_EX)
            rows = json.loads(self.log.read_text()) if self.log.exists() else []
            rows.append(dict(time=time.time(), event=event,
                             free_bytes=shutil.disk_usage(self.root).free, **extra))
            atomic(self.log, rows)

    def check(self, pending=0):
        return shutil.disk_usage(self.root).free >= pending + RESERVE

    def wait(self, pending=0):
        while (self.root / "pause-download").exists() or not self.check(pending):
            self.event("paused", pending=pending)
            time.sleep(15)

    def paths(self, name):
        if name not in self.spec or Path(name).name != name:
            raise ValueError(name)
        return [self.dir / (name + suffix) for suffix in (".gguf", ".part", ".owner.json", ".chunks")]

    def assert_owner(self, name):
        final, part, meta, chunks = self.paths(name)
        if any(p.is_symlink() for p in (final, part, meta, chunks)) or not meta.exists():
            raise RuntimeError("foreign file")
        own = json.loads(meta.read_text())
        path = final if final.exists() else part
        st = path.stat()
        if (st.st_dev, st.st_ino, own["sha256"]) != (own["dev"], own["inode"], self.spec[name]["sha256"]) or st.st_nlink != 1:
            raise RuntimeError("candidate ownership changed")
        return path

    def download(self, name):
        final, part, meta, chunks = self.paths(name)
        spec = self.spec[name]
        size = spec["size"]
        if not any(p.exists() or p.is_symlink() for p in (final, part, meta, chunks)):
            self.wait(size)
            with part.open("xb") as f:
                st = os.fstat(f.fileno())
                atomic(meta, dict(dev=st.st_dev, inode=st.st_ino, sha256=spec["sha256"]))
        path = self.assert_owner(name)
        if path == part:
            self.wait(max(0, size - path.stat().st_blocks * 512))
            with path.open("r+b") as f:
                fd = f.fileno()
                os.posix_fallocate(fd, 0, size)
                done = set()
                if chunks.exists():
                    for line in chunks.read_text().splitlines():
                        if len(line.split()) == 2:
                            s, h = line.split()
                            if hashlib.sha256(os.pread(fd, BLOCK, int(s))).hexdigest() == h:
                                done.add(int(s))
                self.event("allocated", model=name, size=size, resumed=len(done))

                def fetch(start):
                    stop = min(size, start + BLOCK) - 1
                    for i in range(6):
                        self.wait()
                        p = subprocess.run(["curl", "-fLsS", "--connect-timeout", "10",
                            "--max-time", "100", "--range", f"{start}-{stop}",
                            "--max-filesize", str(stop-start+1), "-w", "%{response_code}",
                            spec["url"]], capture_output=True)
                        if p.returncode == 0 and len(p.stdout) == stop-start+4 and p.stdout[-3:] == b"206":
                            data = p.stdout[:-3]
                            if os.pwrite(fd, data, start) != len(data):
                                raise OSError("short write")
                            return start, hashlib.sha256(data).hexdigest()
                        time.sleep(min(2**i, 16))
                    raise OSError((name, start, p.returncode, p.stderr[:150]))
                missing = [i for i in range(0, size, BLOCK) if i not in done]
                with chunks.open("a") as record, cf.ThreadPoolExecutor(10) as pool:
                    it = iter(missing)
                    futures = {pool.submit(fetch, s) for s in [next(it, None) for _ in range(10)] if s is not None}
                    while futures:
                        ready, futures = cf.wait(futures, return_when=cf.FIRST_COMPLETED)
                        for future in ready:
                            offset, digest = future.result()
                            print(offset, digest, file=record, flush=True)
                            done.add(offset)
                            if len(done) % 24 == 0:
                                self.event("progress", model=name, blocks=len(done))
                                print(name, len(done), "blocks", flush=True)
                            nxt = next(it, None)
                            if nxt is not None:
                                futures.add(pool.submit(fetch, nxt))
                os.fsync(fd)
        with path.open("rb") as f:
            h = hashlib.file_digest(f, "sha256").hexdigest()
        if h != spec["sha256"] or path.stat().st_size != size:
            self.event("hash_failed", model=name, sha256=h)
            raise RuntimeError("GGUF integrity failure")
        if path != final:
            path.rename(final)
        self.event("verified", model=name, sha256=h, bytes=size)
        print(name, "verified", flush=True)

    def clean(self):
        for name in self.spec:
            final, part, meta, chunks = self.paths(name)
            if not meta.exists():
                continue
            file = self.assert_owner(name)
            if final.exists() and part.exists():
                raise RuntimeError("unexpected duplicate")
            file.unlink()
            chunks.unlink(missing_ok=True)
            meta.unlink()
            self.event("removed", model=name)


if __name__ == "__main__":
    pool = Pool(os.environ["R"])
    with (pool.dir / ".active").open("a") as claim:
        fcntl.flock(claim, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if sys.argv[1:] == ["clean"]:
            pool.clean()
        else:
            errors = {}
            for model in sys.argv[1:] or pool.spec:
                try:
                    pool.download(model)
                except Exception as exc:
                    errors[model] = str(exc)
                    pool.event("download_failed", model=model, reason=str(exc))
                    print(model, exc, flush=True)
            if errors:
                raise SystemExit(1)
