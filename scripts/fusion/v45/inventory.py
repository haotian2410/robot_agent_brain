"""Freeze only authorized RGB inputs. No paths or eval fields reach the VLM."""

import hashlib
import json
import os
import sys
import time
from pathlib import Path

import httpx
from graph_vlm import observe
from jsonschema import ValidationError

R = Path(os.environ["R"])


def key(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def dump(paths):
    for f in sorted(set(map(str, paths))):
        if not Path(f).is_file():
            continue
        p = R / "single_task/frames" / key(f)
        if (p / "observation.json").exists():
            continue
        try:
            x = observe(f, p, with_meta=True)
            print(f, len(x["objects"]), x.get("latency_ms"), flush=True)
        except (
            httpx.HTTPError,
            ValueError,
            ValidationError,
            OSError,
            IndexError,
            KeyError,
            TypeError,
        ) as e:
            print(f, repr(e), flush=True)


if __name__ == "__main__":
    dump(sys.argv[1:])
    while True:
        files = [R / "single_task" / f"{s}.jsonl" for s in ("dev", "eval", "negative")]
        try:
            dump(
                obj["image"]
                for file in files
                if file.exists()
                for line in file.read_text().splitlines()
                for m, obj in json.loads(line)["modes"].items()
                if m != "sim_truth" and obj and obj.get("image")
            )
        except json.JSONDecodeError:
            pass
        if all(f.is_file() for f in files):
            break
        time.sleep(10)
