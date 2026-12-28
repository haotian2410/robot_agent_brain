"""Experimental local state for one camera workspace, isolated from the action service."""

from __future__ import annotations

import fcntl
import json
import time
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
from uuid import uuid4

import cv2
import numpy as np
from graph_vlm import read_photo, write


def rect_iou(a, b):
    i = max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(
        0, min(a[3], b[3]) - max(a[1], b[1])
    )
    return i / max(1, (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - i)


def intersects(a, b):
    return rect_iou(a, b) > 0


def pixels(box, size):
    return [round(v * size[i % 2] / 1000) for i, v in enumerate(box)]


def changes(before, after):
    """Return 0..1000 change window or None for exact equality; never advance stale geometry."""
    if before is None or before.size != after.size:
        return [0, 0, 1000, 1000]
    delta = cv2.absdiff(np.asarray(before), np.asarray(after)).max(axis=2)
    if not delta.any():
        return None
    h, w = delta.shape
    # Ignore tiny codec jitter. Small coherent changes and high contrast specks
    # remain visible. Overly broad changes, including camera motion, trigger a full scan.
    mask = np.uint8(delta > 24)
    keep = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    keep |= np.uint8(delta > 75)
    if not keep.any():
        if delta.mean() <= 2 and delta.max() <= 12:
            return None
        return [0, 0, 1000, 1000]
    x, y, dx, dy = cv2.boundingRect(keep)
    return [
        max(0, int(1000 * x / w) - 40),
        max(0, int(1000 * y / h) - 40),
        min(1000, int(1000 * (x + dx) / w) + 41),
        min(1000, int(1000 * (y + dy) / h) + 41),
    ]


def enlarge(a, b):
    if a is None:
        return b.copy()
    return [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])]


def remap(rows, region):
    def coord(box):
        return [
            round(region[i % 2] + (region[i % 2 + 2] - region[i % 2]) * v / 1000)
            for i, v in enumerate(box)
        ]

    for item in rows:
        item["bbox_2d"] = coord(item["bbox_2d"])
        for z in item.get("surfaces", []):
            z["bbox_2d"] = coord(z["bbox_2d"])
    return rows


def track_color(image, bbox):
    """Median colour helps disambiguate detector labels without using true IDs."""
    l, t, r, b = pixels(bbox, image.size)
    dx, dy = (r - l) // 4, (b - t) // 4
    if r <= l or b <= t:
        raise ValueError("degenerate_region")
    sample = image.crop((l + dx, t + dy, r - dx, b - dy)).resize((8, 8))
    return np.median(np.asarray(sample), axis=(0, 1)).astype(int).tolist()


def optical_anchors(before, image, previous):
    """Forward/backward sparse flow proposals, used as evidence, never as final geometry."""
    if before is None or before.size != image.size or not previous:
        return {}
    grey = cv2.cvtColor(np.asarray(before), cv2.COLOR_RGB2GRAY)
    new = cv2.cvtColor(np.asarray(image), cv2.COLOR_RGB2GRAY)
    points = cv2.goodFeaturesToTrack(grey, 400, 0.015, 4)
    if points is None:
        return {}
    f, valid, error = cv2.calcOpticalFlowPyrLK(
        grey, new, points, None, winSize=(13, 13), maxLevel=3
    )
    if f is None:
        return {}
    back, rev, _ = cv2.calcOpticalFlowPyrLK(
        new, grey, f, None, winSize=(13, 13), maxLevel=3
    )
    if back is None:
        return {}
    reliable = (
        (valid[:, 0] > 0)
        & (rev[:, 0] > 0)
        & (error[:, 0] < 14)
        & (np.linalg.norm(back - points, axis=2)[:, 0] < 1.5)
    )
    xy = points[:, 0, :] * 1000 / image.size
    shifts = (f[:, 0, :] - points[:, 0, :]) * 1000 / image.size
    result = {}
    for old in previous:
        l, t, r, b = old["last_box"]
        subset = (
            reliable & (xy[:, 0] > l) & (xy[:, 0] < r) & (xy[:, 1] > t) & (xy[:, 1] < b)
        )
        if subset.sum() < 4:
            continue
        vec = np.median(shifts[subset], axis=0)
        inliers = np.linalg.norm(shifts[subset] - vec, axis=1) < 15
        if inliers.mean() < 0.8:
            continue
        result[old["entity_id"]] = [
            round(float(x + vec[i % 2])) for i, x in enumerate([l, t, r, b])
        ]
    return result


def match(rows, previous, image, same_camera, moved, dirty, flow=None):
    """One-to-one links only. A second compatible candidate prevents automatic rebinding."""
    options = []
    for new in rows:
        box = new["bbox_2d"]
        rgb = track_color(image, box)
        matches = []
        ambiguous = []
        for old in previous:
            eid = old["entity_id"]
            old_box = old["last_box"]
            oldc, newc = old.get("color", "unknown"), new.get("color", "unknown")
            anchor = (flow or {}).get(eid)
            aligned = anchor is not None and rect_iou(anchor, box) >= 0.48
            near = same_camera and (rect_iou(old_box, box) >= 0.48 or aligned)
            same_appearance = (
                max(abs(a - b) for a, b in zip(old["appearance"], rgb)) <= 60
            )
            names_agree = old["kind"] == new["kind"] or (
                old.get("label") and old.get("label") == new.get("label") and aligned
            )
            if not names_agree or (oldc != newc and "unknown" not in (oldc, newc)):
                # A contradictory label on the same footprint cannot create a
                # trustworthy new entity without additional verification.
                if near:
                    ambiguous.append(eid)
                continue
            ambiguous.append(eid)
            # Unless the previous observation is still spatially anchored,
            # recognise motion only with independent confirmation and appearance.
            if (near and (same_appearance or eid in moved)) or (
                eid in moved and same_appearance and same_camera
            ):
                matches.append(eid)
        # Simultaneous changes to same-kind/colour objects invalidate geometry-only
        # correspondences: their identities may have swapped during the interval.
        if len(set(ambiguous) & dirty) > 1:
            matches = []
        options.append((matches, ambiguous, rgb))
    counts = {}
    for possible, _, _ in options:
        for entity in possible:
            counts[entity] = counts.get(entity, 0) + 1
    for new, (possible, related, rgb) in zip(rows, options):
        match_id = (
            possible[0] if len(possible) == 1 and counts[possible[0]] == 1 else None
        )
        yield new, match_id, related, rgb


def initial(scope, arm_count):
    return {
        "scope": scope,
        "counter": 0,
        "generation": 0,
        "version": -1,
        "frame": None,
        "entities": {},
        "pending": [],
        "confirmed_hands": {f"arm{i + 1}": "unknown" for i in range(arm_count)},
        "predictions": {},
        "receipts": {},
        "events": [],
        "dirty": [],
        "force": False,
    }


class VisualGraph:
    """A graph scoped by mode and workspace. Local visual IDs expire on any new frame.
    The request owner supplies a monotonic sequence number and unique camera ID.
    """

    def __init__(self, path, session, mode, arms=1):
        if mode not in ("real", "sim_vision") or not session or arms not in (1, 2):
            raise ValueError("invalid_graph_scope")
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.scope = {"session": session, "mode": mode, "arms": arms}

    @contextmanager
    def _open(self):
        with self.path.with_suffix(".lock").open("a") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            d = (
                json.loads(self.path.read_text())
                if self.path.exists()
                else initial(self.scope, self.scope["arms"])
            )
            if d["scope"] != self.scope:
                raise ValueError("foreign_graph_scope")
            yield d

    def snapshot(self):
        with self._open() as d:
            return d

    @staticmethod
    def _invalidate(d, ids):
        for eid in ids:
            e = d["entities"][str(eid)]
            if eid not in d["dirty"]:
                d["dirty"].append(eid)
            e["observation"] = None
            e["status"] = "unknown"
            e.pop("location", None)
            if "open_state" in e:
                e["open_state"] = "unknown"
        # Invalidate the previous export at the evidence boundary.
        if d["frame"]:
            for k, pairs in d["frame"].get("image_axes", {}).items():
                d["frame"]["image_axes"][k] = [
                    pair for pair in pairs if pair[0] not in ids
                ]
            d["frame"]["objects"] = [
                item for item in d["frame"]["objects"] if item["entity_id"] not in ids
            ]

    def reset(self):
        with self._open() as prev:
            next_state = initial(prev["scope"], self.scope["arms"])
            next_state.update(
                counter=prev["counter"],
                version=prev["version"],
                generation=prev["generation"] + 1,
                events=prev["events"] + [{"type": "reset", "version": prev["version"]}],
            )
            write(self.path, next_state)

    def predict(self, request_id, observation_id, effects, *, require_clear=False):
        """Save a preview only. A prediction cannot change an entity, a hand or a box."""
        with self._open() as d:
            if (
                "reading" in d
                or not d["frame"]
                or observation_id != d["frame"]["observation_id"]
            ):
                raise ValueError("stale_prediction")
            if require_clear and (
                d["dirty"]
                or d["pending"]
                or d["force"]
                or any(v != "empty" for v in d["confirmed_hands"].values())
            ):
                raise ValueError("state_changed_while_planning")
            p = {"observation_id": observation_id, "effects": effects}
            if request_id in d["predictions"] and d["predictions"][request_id] != p:
                raise ValueError("prediction_reused")
            d["predictions"][request_id] = p
            write(self.path, d)

    def feedback(
        self,
        request_id,
        observation_id,
        status,
        *,
        affected=(),
        hands=None,
        locations=None,
        mechanisms=None,
    ):
        """Only an explicit receipt can make a physical claim; a success flag is insufficient."""
        packet = {
            "observation_id": observation_id,
            "status": status,
            "affected": list(affected),
            "hands": hands,
            "locations": locations or {},
            "mechanisms": mechanisms or {},
        }
        packet = json.loads(json.dumps(packet))
        with self._open() as d:
            if request_id in d["receipts"]:
                if d["receipts"][request_id] != packet:
                    raise ValueError("feedback_conflict")
                return False
            if (
                "reading" in d
                or not d["frame"]
                or observation_id != d["frame"]["observation_id"]
                or status not in ("success", "failed", "missing")
            ):
                raise ValueError("stale_or_invalid_feedback")
            if (
                request_id in d["predictions"]
                and d["predictions"][request_id]["observation_id"] != observation_id
            ):
                raise ValueError("feedback_plan_mismatch")
            updated = d["confirmed_hands"].copy()
            uncertain = status != "success"
            if hands is not None and set(hands) != set(updated):
                raise ValueError("incomplete_hand_set")
            previous = [v for v in updated.values() if type(v) is int]
            for a in updated:
                updated[a] = "unknown" if hands is None or uncertain else hands[a]
                if (
                    updated[a] not in ("unknown", "empty")
                    and type(updated[a]) is not int
                ):
                    raise ValueError("bad_hand_identity")
            held = [v for v in updated.values() if type(v) is int]
            if len(held) != len(set(held)):
                raise ValueError("duplicate_hold")
            changed = set(affected) | set(held + previous)
            for group in ("locations", "mechanisms"):
                changed.update(int(e) for e in packet[group])
            if any(type(i) is not int or str(i) not in d["entities"] for i in changed):
                raise ValueError("invalid_feedback_entity")
            if not changed and (uncertain or hands is None):
                changed = {int(k) for k in d["entities"]}
                d["force"] = True
            self._invalidate(d, changed)
            d["confirmed_hands"] = updated
            for i in held:
                d["entities"][str(i)]["status"] = "held"
            if not uncertain:
                for eid, location in packet["locations"].items():
                    if (
                        int(eid) in held
                        or location["relation"]
                        not in ("inside", "on", "left", "right", "front", "behind")
                        or str(location["target"]) not in d["entities"]
                        or int(eid) == location["target"]
                    ):
                        raise ValueError("inconsistent_location")
                    d["entities"][eid]["location"] = dict(
                        location, request_id=request_id
                    )
                for eid, state in packet["mechanisms"].items():
                    if state not in ("open", "closed", "unknown"):
                        raise ValueError("invalid_mechanism_state")
                    d["entities"][eid]["open_state"] = state
            d["receipts"][request_id] = packet
            d["events"].append({"type": "feedback", "request_id": request_id})
            write(self.path, d)
            return True

    def refresh(self, path, version, camera, detect, *, camera_moved=False):
        """detect(image_path, local_bool) returns fresh objects, normalized to its own image."""
        if camera is None or type(version) is not int:
            raise ValueError("invalid_frame_identity")
        with self._open() as d:
            if version <= d["version"] or version < d.get("reading", -1):
                raise ValueError("out_of_order_frame")
            # A failed refresh must revoke the old export. Retry can resume the
            # same sequence number using new evidence, but not a prior number.
            d["reading"] = version
            write(self.path, d)
            image, digest = read_photo(path)
            prev = d["frame"]
            same_camera = prev and camera == prev["camera_id"] and not camera_moved
            before = None
            if same_camera:
                try:
                    candidate, old_hash = read_photo(prev["path"])
                    if old_hash == prev["image_sha256"]:
                        before = candidate
                except (OSError, ValueError):
                    pass
            same_camera = bool(before and before.size == image.size)
            changed = changes(before, image)
            old = list(d["entities"].values())
            area = changed
            if d["force"] or (d["pending"] and changed is not None):
                area = [0, 0, 1000, 1000]
            for eid in d["dirty"]:
                area = enlarge(area, d["entities"][str(eid)]["last_box"])
            if area is None:
                route = "reuse"
            else:
                for entity in old:
                    box = entity["last_box"]
                    if (
                        entity["observation"]
                        and not entity.get("support")
                        and intersects(area, box)
                    ):
                        area = enlarge(area, box)
                route = (
                    "local"
                    if (area[2] - area[0]) * (area[3] - area[1]) < 650000
                    else "global"
                )
            obs_id = uuid4().hex
            previous = prev["objects"] if prev else []
            if route == "reuse":
                rows = deepcopy(previous)
            else:
                held = {v for v in d["confirmed_hands"].values() if type(v) is int}
                moved = set(d["dirty"])
                dirty = moved | {
                    e["entity_id"]
                    for e in old
                    if changed and intersects(changed, e["last_box"])
                }
                kept = []
                if route == "local":
                    crop = self.path.parent / f"roi-{version}.png"
                    image.crop(pixels(area, image.size)).save(crop)
                    scoped = remap(deepcopy(detect(crop, True)), area)
                    kept = [o for o in previous if not intersects(area, o["bbox_2d"])]
                    # A partially cropped support may enclose the entire ROI. Never
                    # keep an old box on uncertainty: fall back if an anchor is lost.
                    clipped = [
                        o
                        for o in previous
                        if o.get("support")
                        and intersects(area, o["bbox_2d"])
                        and not (
                            area[0] <= o["bbox_2d"][0]
                            and area[1] <= o["bbox_2d"][1]
                            and o["bbox_2d"][2] <= area[2]
                            and o["bbox_2d"][3] <= area[3]
                        )
                    ]
                    if not scoped or clipped:
                        route = "local_then_global"
                        kept = []
                if route != "local":
                    scoped = deepcopy(detect(path, False))
                rows = kept
                moved = {
                    i
                    for i in moved
                    if d["entities"][str(i)].get("location")
                    or d["entities"][str(i)].get("open_state") in ("open", "closed")
                }
                retained = {o["entity_id"] for o in kept}
                candidates = [e for e in old if e["entity_id"] not in retained]
                for e in candidates:
                    e["observation"] = None
                    if e["entity_id"] not in held:
                        e["status"] = "unknown"
                    if e["entity_id"] not in moved:
                        e.pop("location", None)
                        if "open_state" in e:
                            e["open_state"] = "unknown"
                d["pending"] = []
                flow = optical_anchors(before, image, candidates) if same_camera else {}
                for item, eid, possible, appearance in match(
                    scoped, candidates, image, same_camera, moved, dirty, flow
                ):
                    if (eid is None and possible) or eid in held:
                        d["pending"].append(
                            {
                                "item": item,
                                "candidates": possible,
                                "reason": "identity_unconfirmed",
                            }
                        )
                        continue
                    if eid is None:
                        d["counter"] += 1
                        eid = d["counter"]
                    existing = d["entities"].get(str(eid), {})
                    if (
                        eid in moved
                        and existing.get("open_state") in ("open", "closed")
                        and item.get("open_state") in ("open", "closed")
                        and existing["open_state"] != item["open_state"]
                    ):
                        existing["open_state"] = "unknown"
                        d["pending"].append(
                            {
                                "item": item,
                                "candidates": [eid],
                                "reason": "mechanism_conflict",
                            }
                        )
                        continue
                    rows.append(dict(item, entity_id=eid))
                    existing.update(
                        entity_id=eid,
                        kind=item["kind"],
                        label=item["label"],
                        appearance=appearance,
                        last_box=item["bbox_2d"],
                        color=item.get("color", "unknown"),
                        support=item.get("support"),
                    )
                    if item.get("open_state") and not (
                        eid in moved and item["open_state"] == "unknown"
                    ):
                        existing["open_state"] = item["open_state"]
                    d["entities"][str(eid)] = existing
            for j, item in enumerate(rows, 1):
                item["id"] = j
                entity = d["entities"][str(item["entity_id"])]
                entity.update(
                    status="visible",
                    observation={
                        "observation_id": obs_id,
                        "local_id": j,
                        "bbox_2d": item["bbox_2d"],
                    },
                )
            # These orderings are projected relations only. Do not infer physical
            # containment, contact, or free space from overlap in a single view.
            image_axes = {
                name: sorted(
                    (
                        [
                            r["entity_id"],
                            (r["bbox_2d"][axis] + r["bbox_2d"][axis + 2]) / 2,
                        ]
                        for r in rows
                    ),
                    key=lambda pair: pair[1],
                )
                for axis, name in enumerate(("horizontal_centers", "vertical_centers"))
            }
            frame = {
                "image_axes": image_axes,
                "observed_at_ns": time.time_ns(),
                "source": self.scope["mode"],
                "observation_id": obs_id,
                "camera_id": camera,
                "version": version,
                "image_sha256": digest,
                "path": str(Path(path).resolve()),
                "objects": rows,
                "route": route,
                "changed": changed,
                "region": area,
                "unresolved": len(d["pending"]),
            }
            if read_photo(path)[1] != digest:
                raise ValueError("image_changed_while_reading")
            d.pop("reading")
            d.update(frame=frame, version=version, dirty=[], force=False)
            d["events"].append(
                {
                    "type": "frame",
                    "version": version,
                    "route": route,
                    "observation_id": obs_id,
                }
            )
            write(self.path, d)
            return frame

    def eligibility(
        self, observation_id, *, pending_goal=False, requires_history=False
    ):
        """Semantic continuation and state evidence are independent gates."""
        d = self.snapshot()
        if (
            "reading" in d
            or not d["frame"]
            or d["frame"]["observation_id"] != observation_id
        ):
            return False, "stale_frame"
        if pending_goal or requires_history:
            return False, "context_required"
        if d["dirty"] or d["pending"] or d["force"]:
            return False, "unconfirmed_visual_target"
        if any(v != "empty" for v in d["confirmed_hands"].values()):
            return False, "hands_not_confirmed_empty"
        return True, "ok"

    def binding(self, entity_id, observation_id):
        """Resolve only in the latest frame. Holding facts alone never invent pixel boxes."""
        d = self.snapshot()
        if (
            "reading" not in d
            and d["frame"]
            and d["frame"]["observation_id"] == observation_id
        ):
            e = d["entities"].get(str(entity_id))
            if (
                e
                and e["observation"]
                and e["observation"]["observation_id"] == observation_id
            ):
                return e["observation"]["local_id"]
        raise ValueError("unconfirmed_binding")
