"""Resolve trusted frame-local hand evidence without inferring execution from a plan."""

from .association import compatibility, propose
from .perception import visible
from .store import WorldError


def validate_feedback(evidence, observation_id, arms):
    if (
        not isinstance(evidence, dict)
        or evidence.get("observation_id") != observation_id
    ):
        raise WorldError("stale_hand_evidence")
    hands = evidence.get("hands")
    if (
        not isinstance(hands, dict)
        or not hands
        or not hands.keys() <= {f"arm{i + 1}" for i in range(arms)}
    ):
        raise WorldError("invalid_hand_entity")
    occupied = [local for local in hands.values() if local is not None]
    if any(type(local) is not int or local <= 0 for local in occupied) or len(
        set(occupied)
    ) != len(occupied):
        raise WorldError("invalid_hand_entity")
    stable = evidence.get("entity_ids", {})
    if not isinstance(stable, dict) or any(
        hands.get(arm) is None or type(eid) is not int or eid <= 0
        for arm, eid in stable.items()
    ):
        raise WorldError("invalid_hand_entity")


def associate_hands(snapshot, rid, changes, evidence):
    """Include this robot's held objects in *frame-wide* identity competition.

    An arm identifies a current detection, not a historical object. Normal RGB
    association excludes held objects. Only relax that exclusion in a private
    projection, never in the shared graph or for another robot's holds.
    """
    if evidence is None:
        return
    if evidence["observation_id"] != changes["observation_id"]:
        raise WorldError("stale_hand_evidence")
    view = snapshot["robots"].get(rid, {})
    rows = changes["objects"]
    detections = {row["local_id"]: row for row in rows}
    occupied = set(evidence["hands"].values()) - {None}
    if not occupied <= detections.keys():
        raise WorldError("invalid_hand_entity")
    held = set(view.get("hands", {}).values()) - {None}
    if not held and not occupied:
        return
    if not view:
        return
    entities = {e["entity_id"]: e for e in snapshot["entities"]}
    for eid in held:
        old = entities[eid]
        entities[eid] = dict(old, location={"region_id": view["region_id"]})
    bindings = {str(r["local_id"]): r["entity_id"] for r in rows if r.get("entity_id")}
    same_camera = bool(
        view["observation_id"] and view["camera_id"] == changes["camera_id"]
    )
    pool, winners = propose(rows, entities, view, bindings, same_camera)
    for local, (eid, _) in winners.items():
        if eid in held:
            detections[local]["entity_id"] = eid

    # A moving gripper can defeat geometric matching. Only carry a unique
    # compatible identity over a displacement, never break a tie by arm/order.
    taken = set(bindings.values()) | {eid for eid, _ in winners.values()}
    for local in occupied:
        if local in winners or str(local) in bindings:
            continue
        row = detections[local]
        possible = [
            eid
            for eid in pool[local]
            if eid not in taken
            and compatibility(row, entities[eid]) in ("exact", "alias")
        ]
        if len(possible) != 1:
            continue
        eid = possible[0]
        # An acquisition can displace the newly held item as well as the
        # previous load. Only accept an unopposed match from this active view.
        if eid not in held and not (
            same_camera
            and eid in view["visible_ids"]
            and entities[eid]["state"] == "confirmed"
        ):
            continue
        if any(
            other != local
            and eid in candidates
            and other not in winners
            and compatibility(detections[other], entities[eid]) in ("exact", "alias")
            for other, candidates in pool.items()
        ):
            continue
        row["entity_id"] = eid
    for row in rows:
        if row.get("entity_id") in held:
            # A photo alone cannot certify the released object's new support.
            row.pop("location", None)


def _reference_only(commands, prior):
    """Detect local numbering mistakes involving a passive placement reference."""
    targets, sources = set(), set()
    for command in commands:
        params = command["parameters"]
        skill = command["skill_name"]
        source = params.get("PickUp", params.get("source", params)).get("entity_id")
        if skill in ("PlaceOn", "PickAndPlace") and source in prior:
            targets.add(params.get("PlaceOn", params).get("entity_id"))
        if skill == "PourWater":
            sources.add(params["target"].get("entity_id"))
        sources.add(source)
    return targets - sources - {None}


def resolve_hands(snapshot, rid, evidence, commands):
    """Translate the complete report once, only through the active view."""
    view = snapshot["robots"].get(rid, {})
    index = {
        o["local_id"]: o["id"] for o in visible(snapshot, rid, for_hand_binding=True)
    }
    prior = set(view.get("hands", {}).values()) - {None}
    passive = _reference_only(commands, prior)
    hands = {}
    for arm, local in evidence["hands"].items():
        if local is None:
            hands[arm] = None
            continue
        eid = index.get(local)
        stable = evidence.get("entity_ids", {}).get(arm)
        if eid is None or (stable is not None and stable != eid):
            raise WorldError("invalid_hand_entity")
        # A local-only report switching a load to its own passive support
        # needs corroboration. Never infer what was picked up from prediction.
        if (
            stable is None
            and view["hands"].get(arm)
            and eid not in prior
            and eid in passive
        ):
            raise WorldError("invalid_hand_entity")
        hands[arm] = eid
    return hands
