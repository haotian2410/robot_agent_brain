"""Freeze a manual centre landmark in each of two frames before inference."""

import hashlib
import json
import sys
from pathlib import Path

out = Path(sys.argv[1]) / "new"
pairs = json.loads((out / "list.json").read_text())


def digest(f):
    return hashlib.sha256(Path(f).read_bytes()).hexdigest()


rows = []
for line in (out / "anchor.txt").read_text().splitlines():
    i, name, *points = line.split()
    paths = pairs[int(i)]
    rows.append(
        {
            "index": int(i),
            "name": name,
            "paths": paths,
            "sha": [digest(f) for f in paths],
            "moved": len(points) == 4,
            "centres": [
                [round(1000 * int(x) / 306), round(1000 * int(y) / 227)]
                for x, y in (points[:2], points[-2:])
            ],
        }
    )
assert len(rows) == 40 and len({x for r in rows for x in r["sha"]}) == 80
with (out / "frozen.json").open("x") as f:
    json.dump(rows, f, ensure_ascii=False, indent=2)
print(sum(r["moved"] for r in rows))
