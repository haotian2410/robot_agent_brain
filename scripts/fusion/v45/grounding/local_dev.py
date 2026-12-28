"""Preflight with independent crops. Test both present and absent hypotheses."""

import os
from pathlib import Path

from shared45 import digest, save

from grounding.local import LocalVerifier
from grounding.workspace import ROOT


def main():
    verify = LocalVerifier(ROOT / "audit" / "dev_local")
    tests = [
        (
            "B061_041",
            [
                [25, 95, 58, 132],
                [68, 84, 132, 135],
                [88, 83, 117, 127],
                [150, 88, 206, 150],
            ],
            [("pot", [4]), ("spoon", [3]), ("scissors", [])],
        ),
        (
            "B001_027",
            [
                [60, 53, 96, 103],
                [160, 23, 195, 83],
                [195, 44, 223, 96],
                [28, 110, 80, 165],
                [104, 141, 164, 198],
            ],
            [("can", [1, 2, 3]), ("pear", [])],
        ),
        (
            "B032_044",
            [[101, 125, 141, 174], [84, 54, 106, 78], [197, 119, 231, 154]],
            [("plush toy", [1]), ("camera", [])],
        ),
    ]
    out = []
    for name, boxes, checks in tests:
        p = Path(os.environ["B"]) / "data" / (name + ".jpg")
        frame = {
            "path": str(p),
            "source": "real",
            "camera_id": "dev",
            "image_sha256": digest(p.read_bytes()),
            "observation_id": "dev-" + name,
            "objects": [
                {"id": i + 1, "bbox_2d": [round(v * 1000 / 256) for v in b]}
                for i, b in enumerate(boxes)
            ],
        }
        for term, expect in checks:
            tr = {}
            got = verify.verify(frame, term, tr)
            out.append(
                {
                    "term": term,
                    "expect": expect,
                    "got": got["result"],
                    "time_ms": got["model_ms"],
                }
            )
            print(term, expect, got["result"], round(got["model_ms"]), flush=True)
    save(ROOT / "audit/patch-preflight.json", out)


if __name__ == "__main__":
    main()
