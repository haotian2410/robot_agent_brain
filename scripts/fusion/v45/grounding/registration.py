"""Register approximate small-object boxes against independent, local RGB edges.

No class template or positional offset is assumed. Reject a snap if independent
masks disagree, another object competes for that contour, or order would change.
"""

from __future__ import annotations

from math import hypot

import cv2
import numpy as np
from graph_state import pixels, rect_iou
from graph_vlm import read_photo
from protocol45 import area, center, contains
from stanza_slots import Abstain

from grounding.regions import usable


def masks(rgb):
    blur = cv2.GaussianBlur(rgb, (3, 3), 0)
    # Different measurements of the same silhouette: strongest colour edge,
    # foreground vs outer-band colour, and separate chromatic/brightness clusters.
    edge = np.maximum.reduce([cv2.Canny(t, 38, 88) for t in cv2.split(blur)])
    yield "edge", cv2.morphologyEx(edge, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    rim = np.concatenate((blur[0], blur[-1], blur[:, 0], blur[:, -1]), axis=0).astype(
        np.float32
    )
    bg = np.median(rim, axis=0)
    contrast = np.abs(blur.astype(np.float32) - bg).max(axis=2).astype(np.uint8)
    hsv = cv2.cvtColor(blur, cv2.COLOR_RGB2HSV)
    for k, layer in (
        ("contrast", contrast),
        ("saturation", hsv[:, :, 1]),
        ("value", hsv[:, :, 2]),
    ):
        if np.ptp(layer) < 28:
            continue
        _, binary = cv2.threshold(layer, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
        yield k, binary
        if k != "contrast":
            yield k, 255 - binary


def candidates(image, prior):
    x, y, r, b = prior
    w, h = r - x, b - y
    height, width = image.shape[:2]
    if (
        min(w, h) < 7
        or max(w / width, h / height) > 0.40
        or w * h / (width * height) > 0.055
    ):
        return
    x0, y0 = max(0, x - w), max(0, y - h)
    rgb = image[y0 : min(b + h, height), x0 : min(r + w, width)]
    for technique, mask in masks(rgb):
        contours, _ = cv2.findContours(mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        for seg in contours:
            x1, y1, d, e = cv2.boundingRect(seg)
            if (
                min(x1, y1, mask.shape[1] - x1 - d, mask.shape[0] - y1 - e) <= 0
                or not 0.57 <= d / w <= 1.80
                or not 0.57 <= e / h <= 1.80
                or cv2.contourArea(seg) < 0.32 * d * e
            ):
                continue
            q = [x0 + x1, y0 + y1, x0 + x1 + d, y0 + y1 + e]
            offset = hypot(
                (center(q)[0] - center(prior)[0]) / w,
                (center(q)[1] - center(prior)[1]) / h,
            )
            if offset > 0.81 or rect_iou(q, prior) < 0.20:
                continue
            yield technique, q


def snap(image, prior, others):
    pool = list(candidates(image, prior))
    votes = []
    for _, q in pool:
        group = {k: p for k, p in pool if rect_iou(p, q) > 0.62}
        if len(group) < 2:
            continue
        b = [round(n) for n in np.median(list(group.values()), axis=0)]
        if any(
            0.22 * area(b) <= area(p) <= 4.5 * area(b)
            and (rect_iou(b, p) >= rect_iou(b, prior) * 0.7 or contains(b, center(p)))
            for p in others
        ):
            continue
        votes.append((len(group) + 0.65 * rect_iou(prior, b), b))
    if not votes:
        return None
    votes.sort(reverse=True)
    value, b = votes[0]
    if any(score >= value - 0.45 and rect_iou(p, b) < 0.45 for score, p in votes):
        return None
    if rect_iou(prior, b) > 0.53:
        return None
    return b


def register(image, objects):
    w, h = image.size
    rgb = np.asarray(image)
    boxes = [pixels(o["bbox_2d"], image.size) for o in objects]
    edits = {}
    for idx, (obj, b) in enumerate(zip(objects, boxes, strict=True)):
        if (
            obj.get("open_state")
            or obj.get("surfaces")
            or obj.get("support") in {"multiple_surfaces", "compartments"}
        ):
            continue
        result = snap(rgb, b, boxes[:idx] + boxes[idx + 1 :])
        if not result:
            continue
        scaled = [round(n * 1000 / t) for n, t in zip(result, (w, h, w, h))]
        if not usable(scaled):
            continue
        edits[obj["id"]] = scaled
    # Resolve competing snaps before publishing. A refinement may not exchange two
    # instances, even when both old detections were poor.
    output = []
    for o in objects:
        oid = o["id"]
        candidate = edits.get(oid)
        if candidate:
            for other in objects:
                if other is o:
                    continue
                p = edits.get(other["id"], other["bbox_2d"])
                if rect_iou(candidate, p) > 0.40:
                    candidate = None
                    break
                if other["kind"] == o["kind"] and any(
                    (a - b) * (c - d) < 0
                    for a, b, c, d in zip(
                        center(o["bbox_2d"]),
                        center(other["bbox_2d"]),
                        center(candidate),
                        center(p),
                    )
                ):
                    candidate = None
                    break
        output.append(dict(o, bbox_2d=candidate or o["bbox_2d"]))
    return output


def register_frame(frame):
    if frame.get("source") not in ("sim_vision", "real") or not frame.get("path"):
        raise Abstain("registration_requires_rgb")
    image, sha = read_photo(frame["path"])
    if sha != frame["image_sha256"]:
        raise Abstain("stale_registration_frame")
    objects = register(image, frame["objects"])
    updates = {
        str(x["id"]): {"before": o["bbox_2d"], "after": x["bbox_2d"]}
        for o, x in zip(frame["objects"], objects, strict=True)
        if x["bbox_2d"] != o["bbox_2d"]
    }
    return dict(frame, objects=objects, adjusted_boxes=updates)
