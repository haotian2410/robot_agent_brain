"""One single-client, task-independent R2 RGB inventory per unseen photo, shared by both arms of the comparison."""

import sys
import time
from pathlib import Path

from jsonschema import ValidationError
from shared45 import digest, freeze, read
from transfer.photos import observe

from grounding.workspace import ROOT


def runs(split):
    images = {}
    for row in read(ROOT / "probes" / (split + ".json")):
        for m, ev in row["modes"].items():
            if m == "sim_truth":
                continue
            p = Path(ev["image"])
            sha = digest(p.read_bytes())
            if sha != ev["image_sha256"]:
                raise ValueError("frame_digest")
            images[sha] = str(p)
    freeze(ROOT / "photos" / (split + "-images.json"), images)
    for n, (sha, path) in enumerate(images.items(), 1):
        folder = ROOT / "photos" / sha
        before = time.perf_counter()
        original = (folder / "observation.json").exists()
        try:
            obs = observe(path, folder, with_meta=True)
        except (ValueError, KeyError, IndexError, ValidationError):
            # Preserve unsuccessful attempts and score both planners against
            # the original denominator without replacing these photos.
            if not (folder / "failure-1.json").exists():
                raise
            freeze(
                folder / "unusable.json",
                {
                    "image_sha256": sha,
                    "attempts": 2,
                    "reason": read(folder / "failure-1.json")["reason"],
                    "latency_ms": sum(
                        read(folder / f"call-{n}.json")["ms"] for n in range(2)
                    ),
                },
            )
            print(split, n, sha[:8], "no valid inventory", flush=True)
            continue
        if not original:
            freeze(
                folder / "wall.json",
                {
                    "wall_ms": (time.perf_counter() - before) * 1000,
                    "latency_ms": obs["latency_ms"],
                    "attempts": obs["attempts"],
                },
            )
        print(
            split,
            n,
            len(images),
            sha[:8],
            round(obs["latency_ms"]),
            obs["attempts"],
            flush=True,
        )


if __name__ == "__main__":
    for split in sys.argv[1:]:
        runs(split)
