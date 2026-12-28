"""Task-independent crop proposals. Coordinates stay in the source image frame."""

from __future__ import annotations

import cv2
import numpy as np
from graph_state import pixels
from PIL import Image
from protocol45 import area, center, contains, overlap
from stanza_slots import Abstain

MAX_CROPS = 12


def usable(box):
    return (
        len(box) == 4
        and all(type(t) in (int, float) and 0 <= t <= 1000 for t in box)
        and box[2] > box[0]
        and box[3] > box[1]
    )


def uncovered(image, regions, anchors):
    """Only compact, closed and unclaimed RGB contours may suggest a missed item."""
    array = np.asarray(image)
    h, w = array.shape[:2]
    smooth = cv2.GaussianBlur(array, (3, 3), 0)
    edges = np.maximum.reduce([cv2.Canny(ch, 45, 110) for ch in cv2.split(smooth)])
    outline = cv2.morphologyEx(edges, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    contours, _ = cv2.findContours(outline, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    proposed = []
    for contour in contours:
        x, y, u, v = cv2.boundingRect(contour)
        if (
            min(u, v) < max(9, min(w, h) * 0.023)
            or min(x, y, w - x - u, h - y - v) < 2
            or max(u / v, v / u) > 8
            or not 0.0015 <= u * v / (w * h) <= 0.14
        ):
            continue
        compact = cv2.contourArea(contour) / float(u * v)
        if compact < 0.21:
            continue
        b = [round(1000 * t / s) for t, s in zip((x, y, x + u, y + v), (w, h, w, h))]
        if anchors and not any(contains(a, center(b)) for a in anchors):
            continue
        if any(overlap(b, a) > 0.16 * min(area(b), area(a)) for a in regions):
            continue
        proposed.append((u * v * compact, b))
    result = []
    for _, b in sorted(proposed, reverse=True):
        if any(overlap(b, a) > 0.10 * min(area(b), area(a)) for a in result):
            continue
        result.append(b)
    return result


def crops(image, objects):
    if any(not usable(o["bbox_2d"]) for o in objects) or len(
        {o["id"] for o in objects}
    ) != len(objects):
        raise Abstain("invalid_frame_inventory")
    regions = []
    anchors = []
    for o in objects:
        b = o["bbox_2d"]
        if area(b) > 0.48 * 1000**2 or (
            area(b) > 0.20 * 1000**2
            and sum(
                contains(b, center(t["bbox_2d"]))
                for t in objects
                if t is not o and area(t["bbox_2d"]) < 0.20 * area(b)
            )
            >= 2
        ):
            anchors.append(b)
            continue
        if o.get("open_state") is not None:
            # A movable part is not evidence of the identity of a loose object.
            continue
        regions.append({"id": o["id"], "box": b})
    if len(regions) > MAX_CROPS:
        raise Abstain("roi_scope_too_wide")
    for b in uncovered(image, [r["box"] for r in regions], anchors)[
        : min(3, MAX_CROPS - len(regions))
    ]:
        regions.append({"id": None, "box": b})
    for j, r in enumerate(regions, 1):
        x, y, z, w = r["box"]
        p = max(9, round(0.16 * max(z - x, w - y)))
        b = [max(0, x - p), max(0, y - p), min(1000, z + p), min(1000, w + p)]
        r.update(index=j, crop=pixels(b, image.size))
        if min(r["crop"][2] - r["crop"][0], r["crop"][3] - r["crop"][1]) < 6:
            raise Abstain("roi_below_resolution")
    if not regions:
        raise Abstain("no_visible_candidates")
    return regions


def patch(image, region):
    part = image.crop(region["crop"])
    ratio = 224 / max(part.size)
    return part.resize(
        tuple(max(1, round(t * ratio)) for t in part.size), Image.Resampling.LANCZOS
    )


def panel(image, regions):
    """One indexed input tensor. Keep indices outside the underlying photos."""
    import math

    from PIL import ImageDraw, ImageFont

    columns = math.ceil(math.sqrt(len(regions)))
    rows = math.ceil(len(regions) / columns)
    size = 228
    output = Image.new("RGB", (columns * size, rows * (size + 30)), (230, 231, 234))
    draw = ImageDraw.Draw(output)
    font = ImageFont.truetype("DejaVuSans-Bold.ttf", 22)
    for pos, r in enumerate(regions):
        part = patch(image, r)
        x, y = (pos % columns) * size, (pos // columns) * (size + 30)
        draw.rectangle((x + 2, y + 1, x + size - 2, y + 29), fill=(31, 41, 55))
        draw.text(
            (x + size // 2, y + 14),
            str(r["index"]),
            fill="white",
            font=font,
            anchor="mm",
        )
        output.paste(
            part, (x + (size - part.width) // 2, y + 30 + (size - part.height) // 2)
        )
    return output
