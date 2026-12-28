"""Independent calibration of the box registration check via synthetic drift."""

import os
from pathlib import Path

import numpy as np
from graph_state import rect_iou
from graph_vlm import read_photo
from shared45 import freeze

from grounding.registration import snap
from grounding.workspace import ROOT

DEV = {
    "B061_041": [[25, 95, 58, 132], [68, 84, 132, 135], [150, 88, 206, 150]],
    "B001_027": [
        [60, 53, 96, 103],
        [160, 23, 195, 83],
        [195, 44, 223, 96],
        [28, 110, 80, 165],
        [104, 141, 164, 198],
    ],
    "B032_044": [[101, 125, 141, 174], [84, 54, 106, 78], [197, 119, 231, 154]],
    "B051_015": [[92, 35, 157, 85], [182, 168, 204, 207]],
    "D030_002": [[169, 80, 209, 109]],
}


def check():
    logs = []
    for name, boxes in DEV.items():
        image = np.asarray(
            read_photo(Path(os.environ["B"]) / "data" / (name + ".jpg"))[0]
        )
        for i, g in enumerate(boxes):
            for dx, dy in [
                (0, 0),
                (-0.45, 0),
                (0.45, 0),
                (0, 0.45),
                (0, -0.45),
                (-0.3, -0.3),
                (0.3, 0.3),
                (0.35, -0.35),
                (-0.35, 0.35),
            ]:
                prior = [
                    round(g[k] + (g[k % 2 + 2] - g[k % 2]) * (dx, dy)[k % 2])
                    for k in range(4)
                ]
                if (
                    min(prior) < 0
                    or prior[2] > image.shape[1]
                    or prior[3] > image.shape[0]
                ):
                    continue
                new = snap(image, prior, boxes[:i] + boxes[i + 1 :]) or prior
                logs.append(
                    {
                        "key": name,
                        "expected": g,
                        "prior": prior,
                        "updated": new,
                        "before": rect_iou(g, prior),
                        "after": rect_iou(g, new),
                    }
                )
    freeze(ROOT / "audit/shift_calibrated.json", logs)
    print(
        "boxes",
        len(logs),
        "adjusted",
        sum(e["prior"] != e["updated"] for e in logs),
        "better",
        sum(e["after"] > e["before"] for e in logs),
        "worse",
        sum(e["after"] < e["before"] for e in logs),
        "clean moved",
        sum(e["before"] == 1 and e["after"] < 1 for e in logs),
        "mean iou",
        np.mean([e["before"] for e in logs]),
        np.mean([e["after"] for e in logs]),
    )


if __name__ == "__main__":
    check()
