"""Run serial CPU screening without modifying service defaults."""

import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from hashlib import file_digest
from pathlib import Path

import httpx
from bench43 import planner, root, suite
from candidate_storage import Budget

port = 8112
url = f"http://127.0.0.1:{port}"
models = json.loads((root / "weights.json").read_text())
budget = Budget(root)


def sample(p, tag, stop):
    f = Path(f"/proc/{p.pid}")
    with (root / "performance" / f"{tag}.rss").open("w") as out:
        while not stop.wait(1):
            if p.poll() is not None:
                break
            try:
                data = (f / "stat").read_text().split()
                print(
                    time.time(),
                    sum(map(int, data[13:15])),
                    int(data[23]) * os.sysconf("SC_PAGE_SIZE"),
                    file=out,
                    flush=True,
                )
                if (
                    root / "performance" / f"{tag}.server.log"
                ).stat().st_size > 16 << 20:
                    p.terminate()
                    return
            except OSError:
                break


def load(name, tag, fn):
    if not budget.file.exists():
        budget.download(name)
    elif not budget.file.with_suffix(".owner").exists():
        raise ValueError("unowned candidate")
    with budget.file.open("rb") as f:
        if file_digest(f, "sha256").hexdigest() != models[name]["sha256"]:
            raise ValueError("wrong weight")
    with socket.socket() as test:
        test.bind(("127.0.0.1", port))
    cmd = [
        str(Path.home() / "llama.cpp/build/bin/llama-server"),
        "-m",
        str(budget.file),
        "--alias",
        name,
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--threads",
        "6",
        "--threads-batch",
        "8",
        "--parallel",
        "1",
        "--reasoning",
        "off",
        "--jinja",
        "--ctx-size",
        "16384",
        "-ngl",
        "0",
        "--device",
        "none",
        "--no-context-shift",
        "--no-webui",
        "--cache-ram",
        "0",
        "--log-verbosity",
        "2",
    ]
    with (root / "performance" / f"{tag}.server.log").open("wb") as log:
        p = subprocess.Popen(
            cmd, env=dict(os.environ, CUDA_VISIBLE_DEVICES=""), stdout=log, stderr=log
        )
        stop = threading.Event()
        t = threading.Thread(target=sample, args=(p, tag, stop))
        t.start()
        try:
            for _ in range(120):
                if p.poll() is not None:
                    raise RuntimeError("startup failed")
                try:
                    if (
                        httpx.get(
                            url + "/health", timeout=2, trust_env=False
                        ).status_code
                        == 200
                    ):
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(1)
            else:
                raise TimeoutError("startup")
            if (
                httpx.get(url + "/v1/models", trust_env=False).json()["models"][0][
                    "name"
                ]
                != name
            ):
                raise RuntimeError("alias")
            fn(tag, port)
        finally:
            p.terminate()
            try:
                p.wait(30)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
            stop.set()
            t.join()


def experiment(tag, port):
    suite(tag, port)
    for mode in ("given", "joint"):
        best = json.loads(
            (root / "model_comparison" / f"{tag}-{mode}.json").read_text()
        )["best"]
        stress(tag, port, mode, best)
        try:
            name = httpx.get(url + "/v1/models", trust_env=False).json()["models"][0][
                "name"
            ]
            env = dict(
                os.environ,
                LU=url + "/v1",
                LM=name,
                LP=best,
                LR="joint" if mode == "joint" else "jev",
                RUN=tag + mode,
            )
            subprocess.run([sys.executable, str(root / "fast.py")], env=env, check=True)
        except (
            ValueError,
            RuntimeError,
            OSError,
            httpx.HTTPError,
            subprocess.SubprocessError,
            KeyError,
        ):
            traceback.print_exc()


def stress(tag, port, mode, best):
    l = planner(
        port,
        httpx.get(f"http://127.0.0.1:{port}/v1/models", trust_env=False).json()[
            "models"
        ][0]["name"],
    )
    l.cfg.light_prompt = best
    rows = json.loads((root / "test.json").read_text())

    def issue(i):
        row = rows[i]
        t = time.monotonic()
        v, (log, _body, raw) = l.fill(
            row["text"],
            row["task"] if mode == "given" else None,
            row["objects"],
            row["arms"],
        )
        return {
            "index": i,
            "plan": v,
            "log": log,
            "raw": raw,
            "seconds": time.monotonic() - t,
        }

    with (root / "performance" / f"{tag}-{mode}.jsonl").open("w") as f:
        for n in [1, 1, 1, 4, 8]:
            start = time.monotonic()
            with ThreadPoolExecutor(n) as ex:
                r = list(
                    ex.map(
                        issue,
                        [0, 44, 80, 121, 185, 220, 240, 400][: 8 if n == 1 else n],
                    )
                )
            print(
                json.dumps(
                    {"clients": n, "wall": time.monotonic() - start, "results": r},
                    ensure_ascii=False,
                ),
                file=f,
                flush=True,
            )
            if any(x["log"].get("error") == "ReadTimeout" for x in r):
                time.sleep(60)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    for tag, name in zip(("4b", "9b", "gemma"), models):
        if tag not in sys.argv[1:]:
            continue
        try:
            load(name, tag, experiment)
        except (
            ValueError,
            RuntimeError,
            OSError,
            httpx.HTTPError,
            subprocess.SubprocessError,
            KeyError,
        ):
            traceback.print_exc()
        finally:
            budget.clean()
