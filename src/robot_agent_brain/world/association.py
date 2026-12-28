"""Frame-level evidence matching. No user text, colour scores or simulator data."""

from __future__ import annotations

from collections import defaultdict
from functools import lru_cache
from math import dist

from ..semantic_planning.visual_names import name_key


@lru_cache(maxsize=4096)
def category(text):
    return name_key(text.replace("_", " ").replace("-", " ")).strip()


def compatibility(item, old):
    """Only verified synonyms are interchangeable. Shared words are retrieval hints."""
    a, b = category(item["kind"]), category(old["kind"])
    if not a or not b:
        return "conflict"
    if a == b:
        return "exact"
    if a in {category(w) for w in old.get("aliases", ())}:
        return "alias"
    # An omitted modifier or a coarser noun may also be a component of
    # the whole. Never infer identity from a token intersection alone.
    if set(a.split()) & set(b.split()) or (
        category(item["label"]) and category(item["label"]) == category(old["label"])
    ):
        return "related"
    return "conflict"


def _iou(a, b):
    overlap = max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(
        0, min(a[3], b[3]) - max(a[1], b[1])
    )
    return overlap / (
        (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - overlap
    )


def geometry(a, b):
    sizes = [(r[2] - r[0], r[3] - r[1]) for r in (a, b)]
    ratio = min(min(v) / max(v) for v in zip(*sizes))
    centers = [[(r[i] + r[i + 2]) / 2 for i in (0, 1)] for r in (a, b)]
    diagonal = min(dist((0, 0), s) for s in sizes)
    offset = dist(*centers) / diagonal
    overlap = _iou(a, b)
    score = 0.65 * overlap + 0.20 * max(0, 1 - offset) + 0.15 * ratio
    return score, overlap >= 0.36 and ratio >= 0.5 and offset <= 0.43


def _mutual(scores):
    """Accept only mutual winners with separation on BOTH sides of the frame."""
    by_local, by_entity = defaultdict(list), defaultdict(list)
    for (local, eid), value in scores.items():
        by_local[local].append(value)
        by_entity[eid].append(value)

    def cutoff(group):
        return max(0.49, sorted(group, reverse=True)[1] + 0.13 if len(group) > 1 else 0)

    left = {k: cutoff(v) for k, v in by_local.items()}
    right = {k: cutoff(v) for k, v in by_entity.items()}
    return {k: e for (k, e), v in scores.items() if v >= max(left[k], right[e])}


def pose_conflict(item, old):
    """Crops must not overrule metric evidence in the same reference frame."""
    a = item.get("location", {}).get("pose")
    b = old["location"].get("pose")
    return bool(
        a
        and b
        and a["frame_id"] == b["frame_id"]
        and dist(a["xyz_m"], b["xyz_m"]) > 0.04
    )


def propose(rows, entities, view, bindings, same_camera):
    """Resolve strong matches first, then use already bound supports as evidence."""
    visible = set(view["visible_ids"]) if same_camera else set()
    reserved = set(bindings.values())
    by_local = {r["local_id"]: r for r in rows}
    scores, reasons, evidence = {}, {}, {}
    contenders = {}
    pool = defaultdict(list)
    potential = defaultdict(list)
    displaced = defaultdict(list)
    for item in rows:
        local = item["local_id"]
        if str(local) in bindings:
            continue
        location = item.get("location", {})
        for eid, old in entities.items():
            if old["state"] == "removed" or eid in reserved:
                continue
            previous = old["location"]
            if previous.get("region_id") != view["region_id"]:
                continue
            match = compatibility(item, old)
            value, aligned = 0.0, False
            if eid in visible:
                value, aligned = geometry(
                    old["last_observation"]["bbox_2d"], item["bbox_2d"]
                )
            pose, other = location.get("pose"), previous.get("pose")
            metric = bool(pose and other and pose["frame_id"] == other["frame_id"])
            close = metric and not pose_conflict(item, old)
            # An invalidated view has no usable pixels. A recently placed
            # object with a changed name might otherwise be allocated twice.
            target = location.get("target") or bindings.get(
                str(location.get("target_local_id"))
            )
            parent = by_local.get(location.get("target_local_id"))
            # A placed instance is not a candidate for every new object in
            # this region. Require corroboration from the reported support.
            placed = (
                old.get("location_source") == "placement_confirmed"
                and eid not in visible
                and previous.get("target") in entities
                and location.get("relation") == previous.get("relation")
                and (
                    target == previous["target"]
                    or (
                        not target
                        and parent
                        and compatibility(parent, entities[previous["target"]])
                        != "conflict"
                    )
                )
            )
            if match == "conflict" and value < 0.41 and not (close or placed):
                # After a placement, both the object AND its support may
                # change names. Equal support type is useful for deferral
                # only, never for assigning an ID or reusing old pixels.
                if (
                    eid in visible
                    and not metric
                    and previous.get("relation") in ("on", "inside")
                    and previous["relation"] == location.get("relation")
                    and not old.get("support")
                ):
                    a, b = old["last_observation"]["bbox_2d"], item["bbox_2d"]
                    scale = [(a[i + 2] - a[i]) / (b[i + 2] - b[i]) for i in (0, 1)]
                    if all(0.75 <= v <= 1 / 0.75 for v in scale):
                        displaced[local].append(eid)
                support = entities.get(previous.get("target"), {})
                if (
                    not target
                    and parent
                    and not metric
                    and old.get("location_source") == "placement_confirmed"
                    and eid not in visible
                    and previous.get("relation") == location.get("relation")
                    and parent.get("support") not in (None, "unknown")
                    and parent["support"] == support.get("support")
                    and support.get("state") == "confirmed"
                ):
                    potential[local].append(eid)
                continue
            key = local, eid
            pool[local].append(eid)
            if previous.get("relation") == "held_by" or (metric and not close):
                continue
            if match not in ("exact", "alias"):
                continue
            evidence[key] = (previous, location)
            if close or aligned:
                scores[key] = 1.1 if close else value
                reasons[key] = "same_frame_pose" if close else "unique_geometry"
            elif value > 0.35:
                # A runner-up just outside the hard geometry gate can
                # veto a marginal winner but cannot win a binding.
                contenders[key] = min(value, 0.489)
    first = _mutual(contenders | scores)
    supports = {**{int(k): v for k, v in bindings.items()}, **first}
    for key, (previous, loc) in evidence.items():
        target = loc.get("target") or supports.get(loc.get("target_local_id"))
        if not target or not previous.get("target"):
            continue
        if target != previous["target"] or loc.get("relation") != previous.get(
            "relation"
        ):
            if entities[key[1]].get("location_source") == "placement_confirmed":
                scores.pop(key, None)
            continue
        if key in scores:
            scores[key] += 0.10
        elif entities[key[1]].get("location_source") == "placement_confirmed" or (
            previous.get("relation") in ("inside", "on")
            and entities[key[1]]["state"] == "confirmed"
            and entities.get(target, {}).get("location_source")
            in ("grasp_confirmed", "placement_confirmed", "entity_corrected")
        ):
            scores[key] = 0.65
            reasons[key] = "confirmed_support"
    final = _mutual(contenders | scores)
    # A provisional support which lost the global competition is not evidence.
    for local, eid in list(final.items()):
        src = evidence[local, eid][1].get("target_local_id")
        if (
            src in first
            and first[src] != final.get(src)
            and (local, eid) not in first.items()
        ):
            del final[local]
    # A compatible footprint on a similar support, with an unchanged
    # reference in view, can nominate a missing item for review even if
    # both its class and its position changed. It never wins a match.
    if any(reasons[l, e] == "unique_geometry" for l, e in final.items()):
        taken = set(final.values())
        for local, possible in displaced.items():
            if not pool[local]:
                pool[local] = [eid for eid in possible if eid not in taken]
    for local, possible in potential.items():
        if not pool[local]:
            pool[local] = possible
    # A disjoint detection cannot reuse a winner in this frame. Keep
    # overlapping detections unresolved to avoid duplicating one object.
    occupied = {eid: by_local[local]["bbox_2d"] for local, eid in final.items()}
    for local, possible in pool.items():
        if local not in final:
            pool[local] = [
                eid
                for eid in possible
                if eid not in occupied
                or _iou(by_local[local]["bbox_2d"], occupied[eid]) > 0
            ]
    return pool, {l: (e, reasons[l, e]) for l, e in final.items()}


def review_conflicts(row, entities, visible, reserved):
    """Preserve contradictory full-frame evidence before a delayed crop review."""
    current = row["detection"]
    a = current["bbox_2d"]
    candidates = (set(row["candidates"]) & visible) - reserved
    conflicts = {}
    aligned = set()
    weak = set()
    for eid in candidates:
        old = entities[eid]
        b = old["last_observation"]["bbox_2d"]
        value, matches = geometry(a, b)
        if matches and value >= 0.65:
            aligned.add(eid)
        pose = current.get("location", {}).get("pose")
        if pose and pose["frame_id"] == old["location"].get("pose", {}).get("frame_id"):
            continue  # metric contradiction checked separately in the store
        areas = [(box[2] - box[0]) * (box[3] - box[1]) for box in (a, b)]
        overlap = max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(
            0, min(a[3], b[3]) - max(a[1], b[1])
        )
        if min(areas) < 0.25 * max(areas) and overlap >= 0.85 * min(areas):
            conflicts[str(eid)] = "partial_extent"
        elif value < 0.35:
            weak.add(eid)
    if aligned:
        conflicts.update({str(e): "competing_geometry" for e in weak})
    return conflicts


def unresolved_peers(row, eid, pending, review, entities, reserved):
    """A partial permutation of several indistinguishable peers is inconclusive."""
    item = row.get("detection")
    if not item or item.get("location", {}).get("pose"):
        return False
    peers = {
        e
        for e in row["candidates"]
        if e not in reserved and compatibility(item, entities[e]) in ("exact", "alias")
    }
    return (
        eid in peers
        and len(peers) > 1
        and any(
            other is not row
            and not review.get(other["local_id"])
            and other.get("detection")
            and compatibility(other["detection"], entities[eid]) in ("exact", "alias")
            and eid in other["candidates"]
            and len(peers.intersection(other["candidates"])) > 1
            for other in pending
        )
    )
