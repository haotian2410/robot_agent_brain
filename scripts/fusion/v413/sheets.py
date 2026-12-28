"""Local visual audit of raw detection numbers only, before graph assignment."""

import json
import sys
from pathlib import Path

from PIL import Image, ImageDraw

out = Path(sys.argv[1])


def read(p):
    return json.loads(p.read_text())


def frame(path, rows):
    im = Image.open(path).convert("RGB").resize((396, 306))
    dr = ImageDraw.Draw(im)
    for o in rows:
        a, b, c, d = [v * s / 1000 for v, s in zip(o["bbox_2d"], (395, 305, 395, 305))]
        color = ("#2cf1f1", "#ffed12", "#86ff77", "#ff96ee")[o["ref"] % 4]
        dr.rectangle((a, b, c, d), outline=color)
        dr.text(
            (min(373, a + 1), min(284, b + 1)),
            str(o["ref"]),
            fill=color,
            stroke_width=2,
            stroke_fill="black",
            font_size=17,
        )
    return im


def grid(name, data):
    for i, (label, files) in enumerate(data):
        if i % 8 == 0:
            sheet = Image.new("RGB", (1600, 1320), "white")
        x = i % 2 * 800
        y = (i % 8 // 2) * 330
        ImageDraw.Draw(sheet).text((x + 6, y + 3), label, fill="black", font_size=14)
        for j, p in enumerate(files):
            if not p.exists():
                continue
            r = read(p)
            sheet.paste(frame(r["image"], r["objects"]), (x + j * 399, y + 20))
        sheet.save(out / f"{name}-{i // 8}.jpg", quality=92)


old = out / "visual_memory"
grid(
    "comparisons/raw",
    [
        (
            p.parent.name,
            [
                old / "global" / r["hash"] / "result.json"
                for r in read(p)["frames"][::2]
            ],
        )
        for p in sorted((old / "replays").glob("*/result.json"))[5:15]
    ],
)
grid(
    "new/raw",
    [
        (
            str(r["index"]),
            [out / f"new/{r['index']:02d}/{j}/result.json" for j in (0, 1)],
        )
        for r in read(out / "new/frozen.json")
    ],
)

if (out / "refresh/frozen.json").exists():
    grid(
        "refresh/raw",
        [
            (
                str(r["index"]),
                [out / f"refresh/{r['index']:02d}/{j}/result.json" for j in (0, 1)],
            )
            for r in read(out / "refresh/frozen.json")
        ],
    )
