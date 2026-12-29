"""Shared robot world. Writers serialize on SQLite, never on a Python instance.

One materialized state per workspace, with append-only physical deltas. No RGB or
task predictions enter those deltas. Camera coordinates are usable only through
the active robot view, never by virtue of being the last recorded observation.
"""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing, contextmanager
from copy import deepcopy
from pathlib import Path

from pydantic import TypeAdapter, ValidationError

from .association import (
    _iou,
    compatibility,
    pose_conflict,
    propose,
    review_conflicts,
    unresolved_peers,
)
from .types import Key, WorldEvent, WorldSnapshot

__all__ = ["WorldError", "WorldEvent", "WorldSnapshot", "WorldStore", "_iou"]


class WorldError(ValueError):
    def __init__(self, code, status=409):
        super().__init__(code)
        self.code = code
        self.status = status


_key = TypeAdapter(Key)


def _identifier(value):
    try:
        return _key.validate_python(value, strict=True)
    except ValidationError:
        raise WorldError("invalid_identifier", 422) from None


def _encode(obj):
    return json.dumps(
        obj, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")
    )


def _new_robot():
    return {
        "region_id": None,
        "hands": {},
        "pose": None,
        "observation_id": None,
        "camera_id": None,
        "image_ref": None,
        "image_size": None,
        "visible_ids": [],
        "pending": [],
    }


def _invalidate(robot):
    robot.update(
        observation_id=None,
        camera_id=None,
        image_ref=None,
        image_size=None,
        visible_ids=[],
        pending=[],
    )


def _transition(entity, new):
    location = entity["location"]
    if location.get("target") and (
        location.get("target"),
        location.get("relation"),
    ) != (new.get("target"), new.get("relation")):
        entity["previous_location"] = location
    entity.update(location=new, state="confirmed")


LOCKED = {
    "grasp_confirmed",
    "placement_confirmed",
    "entity_corrected",
    "control_observation",
}


def protected(row):
    return (
        row.get("location_source") in LOCKED
        or row.get("identity_source") in ("control", "correction")
        or row.get("mechanism_source") in LOCKED
    )


class _Graph:
    """Apply one validated event to a private, transaction-local snapshot."""

    def __init__(self, state, rid, at, source="brain", review=None):
        self.source = source
        self.review = review or {}
        self.reasons = {}
        self.alternatives = {}
        self.state = state
        self.entities = {e["entity_id"]: e for e in state["entities"]}
        self.robots = state["robots"]
        self.robot = self.robots.setdefault(rid, _new_robot())
        self.rid, self.at = rid, at
        self.bindings = {}

    def entity(self, eid):
        row = self.entities.get(eid)
        if not row or row["state"] == "removed":
            raise WorldError("entity_unavailable", 422)
        return row

    def invalidate(self, eid, *, keep_view=None):
        for robot in self.robots.values():
            if eid in robot["visible_ids"] and robot is not keep_view:
                _invalidate(robot)

    def region(self, region):
        if region is not None:
            self.state["regions"].setdefault(region, {"region_id": region})

    def location(self, eid, location):
        self.region(location.get("region_id"))
        cursor = location.get("target")
        # Metric directions can be reciprocal. Only support/containment is a tree.
        containment = location.get("relation") in ("inside", "on")
        seen = {eid}
        while cursor is not None:
            if cursor in seen:
                raise WorldError("invalid_location_cycle", 422)
            seen.add(cursor)
            parent = self.entity(cursor)["location"]
            if not containment or parent.get("relation") not in ("inside", "on"):
                break
            cursor = parent.get("target")
        return location

    def relocate_contents(self, root, *, uncertain=False):
        """Containment and support propagate a carrier's region, never its pose."""
        children = {}
        for row in self.entities.values():
            loc = row["location"]
            if row["state"] != "removed" and loc.get("relation") in ("inside", "on"):
                children.setdefault(loc.get("target"), []).append(row)
        region = self.entity(root)["location"].get("region_id")
        stack = [root]
        while stack:
            for child in children.pop(stack.pop(), ()):
                eid = child["entity_id"]
                child["location"].update(region_id=region)
                child["location"].pop("pose", None)
                child["location"].pop("nav_ref", None)
                if uncertain or region is None:
                    child.update(state="unverified", location_source="unknown")
                self.invalidate(eid)
                stack.append(eid)

    def move(self, region, pose=None):
        self.region(region)
        self.robot.update(region_id=region, pose=pose)
        for eid in self.robot["hands"].values():
            if eid is not None:
                self.entity(eid)["location"]["region_id"] = region
                self.relocate_contents(eid)
        _invalidate(self.robot)

    def navigation_confirmed(self, changes):
        self.move(changes["region_id"], changes.get("pose"))
        self.state["regions"][changes["region_id"]].update(changes)

    def view_invalidated(self, changes):
        _invalidate(self.robot)

    def associate(self, changes):
        """Build proposals against the previous frame only, before inserting any new object."""
        rows = changes["objects"]
        if len({o["local_id"] for o in rows}) != len(rows):
            raise WorldError("duplicate_local_id", 422)
        explicit = [o["entity_id"] for o in rows if o.get("entity_id")]
        if len(explicit) != len(set(explicit)):
            raise WorldError("duplicate_entity_id", 422)
        view = self.robot
        same_camera = (
            view["observation_id"] is not None
            and changes["camera_id"] == view["camera_id"]
        )
        if changes.get("reuse"):
            if not same_camera or len(rows) != len(view["visible_ids"]):
                raise WorldError("stale_view")
            # For frames with unresolved detections even small changes demand
            # a fresh inventory. Never drop or renumber an unresolved row.
            if view["pending"] and (
                not view["image_ref"] or changes.get("image_ref") != view["image_ref"]
            ):
                raise WorldError("stale_view")
            for item in rows:
                eid = item.get("entity_id")
                if eid not in view["visible_ids"]:
                    raise WorldError("stale_view")
                old = self.entities[eid]["last_observation"]
                if (item["local_id"], item["bbox_2d"]) != (
                    old["local_id"],
                    old["bbox_2d"],
                ):
                    raise WorldError("stale_view")
        controller = self.source == "control" and not changes.get("reuse")
        for item in rows:
            local = item["local_id"]
            if "entity_id" in item:
                old = self.entity(item["entity_id"])
                if not controller and compatibility(item, old) not in (
                    "exact",
                    "alias",
                ):
                    raise WorldError("identity_conflict")
                if (
                    old["location"].get("relation") == "held_by"
                    and old["location"]["robot_id"] != self.rid
                ):
                    raise WorldError("held_by_other_robot")
                self.bindings[str(local)] = item["entity_id"]
                self.reasons[local] = (
                    "control_binding" if controller else "retained_view"
                )
        pool, winners = propose(rows, self.entities, view, self.bindings, same_camera)
        pending = deepcopy(view["pending"]) if changes.get("reuse") else []
        for item in rows:
            local = item["local_id"]
            if str(local) in self.bindings:
                continue
            self.alternatives[local] = pool[local]
            if local in winners:
                eid, self.reasons[local] = winners[local]
            elif not pool[local]:
                eid = len(self.entities) + 1
                self.entities[eid] = {
                    "entity_id": eid,
                    "attributes": {},
                    "state": "confirmed",
                    "location": {"region_id": view["region_id"]},
                    "location_source": "visual",
                }
                self.state["entities"].append(self.entities[eid])
                self.reasons[local] = "new_entity"
            else:
                pending.append(
                    {
                        "local_id": local,
                        "candidates": pool[local],
                        "reason": "identity_unconfirmed",
                        "detection": item,
                    }
                )
                continue
            self.bindings[str(local)] = eid
        # A review is internal evidence tied to the same immutable snapshot
        # and frame. It cannot create a binding outside the proposal set.
        reserved = set(self.bindings.values())
        taken = reserved.copy()
        visible = set(view["visible_ids"]) if same_camera else set()
        proposals = pending[:]
        for row in proposals:
            if visible and not changes.get("reuse"):
                conflicts = review_conflicts(row, self.entities, visible, reserved)
                if conflicts:
                    row["conflicts"] = conflicts
            local = row["local_id"]
            if local not in self.review:
                continue
            row["reviewed"] = True
            eid = self.review[local]
            if eid is None:
                continue
            if (
                eid not in row["candidates"]
                or eid in taken
                or self.entity(eid)["location"].get("relation") == "held_by"
                or pose_conflict(row.get("detection") or {}, self.entity(eid))
            ):
                raise WorldError("identity_conflict")
            conflict = row.get("conflicts", {}).get(str(eid))
            if conflict or unresolved_peers(
                row, eid, proposals, self.review, self.entities, reserved
            ):
                row["reason"] = conflict or "ambiguous_peers"
                continue
            self.bindings[str(local)] = eid
            self.reasons[local] = "visual_review"
            self.alternatives[local] = row["candidates"]
            taken.add(eid)
            pending.remove(row)
            if changes.get("reuse"):
                rows.append(row["detection"])
        return pending

    def observation(self, changes):
        view = self.robot
        if "region_id" in changes and changes["region_id"] != view["region_id"]:
            self.move(changes["region_id"])
        changes = deepcopy(changes)
        pending = self.associate(changes)
        observed = dict(
            robot_id=self.rid,
            at_ns=self.at,
            **{
                k: changes[k]
                for k in ("camera_id", "observation_id", "image_ref")
                if k in changes
            },
        )
        visible = []
        for unresolved in pending:
            for candidate in unresolved["candidates"]:
                if (
                    candidate in view["visible_ids"]
                    and candidate not in self.bindings.values()
                ):
                    row = self.entity(candidate)
                    if row["location"].get("relation") != "held_by" and not protected(
                        row
                    ):
                        row["state"] = "unverified"
        for item in changes["objects"]:
            eid = self.bindings.get(str(item["local_id"]))
            if not eid:
                continue
            entity = self.entity(eid)
            visible.append(eid)
            # A second robot cannot borrow another camera's frame-local coordinates.
            for rid, other in self.robots.items():
                if rid != self.rid and eid in other["visible_ids"]:
                    other["visible_ids"].remove(eid)
            entity["last_observation"] = dict(
                observed,
                **{
                    k: item[k]
                    for k in ("local_id", "bbox_2d", "mask_ref", "surfaces")
                    if k in item
                },
            )
            reason = self.reasons[item["local_id"]]
            entity["association_reason"] = reason
            if reason != "retained_view":
                entity["identity_candidates"] = self.alternatives.get(
                    item["local_id"], []
                )
                entity["observed_kind"] = item["kind"]
                entity["observed_label"] = item["label"]
                if reason == "control_binding" or entity.get("identity_source") not in (
                    "control",
                    "correction",
                ):
                    entity["identity_source"] = {
                        "control_binding": "control",
                        "visual_review": "visual_review",
                    }.get(reason, "visual")
                if "kind" in entity and compatibility(item, entity) == "exact":
                    equivalent = [
                        word
                        for word in (item["kind"], item["label"])
                        if word not in (entity["kind"], entity["label"])
                        and compatibility({"kind": word, "label": word}, entity)
                        == "exact"
                    ]
                    if equivalent:
                        entity["aliases"] = list(
                            dict.fromkeys(entity.get("aliases", []) + equivalent)
                        )[:64]
                entity.setdefault("kind", item["kind"])
                entity.setdefault("label", item["label"])
                if item.get("aliases"):
                    entity["aliases"] = list(
                        dict.fromkeys(entity.get("aliases", []) + item["aliases"])
                    )[:64]
                if item.get("support") not in (None, "unknown"):
                    entity["support"] = item["support"]
                entity["attributes"].update(
                    {k: v for k, v in item["attributes"].items() if k != "color"}
                )
                color = item.get("color") or item["attributes"].get("color")
                if (
                    isinstance(color, str)
                    and color.strip()
                    and color.casefold() != "unknown"
                ):
                    prior = entity.get("color", "unknown").casefold()
                    entity["observed_color"] = color
                    if prior not in ("unknown", color.casefold()):
                        entity["color_conflict"] = True
                    else:
                        entity["color"] = entity["attributes"]["color"] = color
                if "open_state" in item and entity.get("mechanism_source") not in (
                    "mechanism_confirmed",
                    "entity_corrected",
                ):
                    entity["open_state"] = item["open_state"]
                    entity["mechanism_source"] = "visual"
            held = entity["location"].get("relation") == "held_by"
            if held and (
                "location" in item
                or entity["location"].get("region_id") != view["region_id"]
            ):
                raise WorldError("observation_conflicts_with_grasp")
            entity["state"] = "confirmed"
            if held or entity.get("location_source") in LOCKED:
                continue
            location = dict(item.get("location", {}))
            location.setdefault("region_id", view["region_id"])
            if "target_local_id" in location:
                target = self.bindings.get(str(location.pop("target_local_id")))
                if target and target != eid:
                    location["target"] = target
                else:
                    continue  # unresolved support cannot erase a known location
            if (
                "location" in item
                or entity["location"].get("region_id") != view["region_id"]
            ):
                _transition(entity, self.location(eid, location))
                entity["location_source"] = (
                    "control_observation" if reason == "control_binding" else "visual"
                )
        view.update(
            {
                k: changes.get(k)
                for k in ("camera_id", "observation_id", "image_ref", "image_size")
            }
        )
        view.update(visible_ids=visible, pending=pending)

    def hands_confirmed(self, changes, *, observed_in=None):
        # The trusted camera adapter reports what is already in this image.
        # A subsequent grasp event, by contrast, invalidates the pre-motion view.
        if observed_in is not None and observed_in != self.robot["observation_id"]:
            raise WorldError("stale_hand_evidence")
        old, new = self.robot["hands"], changes["hands"]
        held = [eid for eid in new.values() if eid is not None]
        if len(set(held)) != len(held):
            raise WorldError("duplicate_hold")
        for eid in held:
            if any(
                eid in robot["hands"].values()
                for rid, robot in self.robots.items()
                if rid != self.rid
            ):
                raise WorldError("held_by_other_robot")
        for arm, eid in old.items():
            if eid is not None and eid not in held:
                entity = self.entity(eid)
                entity.update(
                    location={"region_id": self.robot["region_id"]}, state="unverified"
                )
                entity["location_source"] = "unknown"
                self.relocate_contents(eid, uncertain=True)
                # Retain a frame-local association for a subsequent trusted
                # report on the same image. Unverified locations remain
                # excluded from ordinary planning and visual targeting.
                self.invalidate(eid, keep_view=self.robot if observed_in else None)
        for arm, eid in new.items():
            if eid is not None and old.get(arm) != eid:
                entity = self.entity(eid)
                _transition(
                    entity,
                    {
                        "relation": "held_by",
                        "robot_id": self.rid,
                        "arm": arm,
                        "region_id": self.robot["region_id"],
                    },
                )
                self.entity(eid).update(
                    identity_source=self.source, location_source="grasp_confirmed"
                )
                self.relocate_contents(eid)
                keep = (
                    self.robot
                    if observed_in and eid in self.robot["visible_ids"]
                    else None
                )
                self.invalidate(eid, keep_view=keep)
        self.robot["hands"] = new

    def grasp_confirmed(self, changes):
        arm, eid = changes["arm"], changes["entity_id"]
        if self.robot["hands"].get(arm) not in (None, eid):
            raise WorldError("gripper_occupied")
        self.hands_confirmed({"hands": {**self.robot["hands"], arm: eid}})

    def placement_confirmed(self, changes):
        eid, arm = changes["entity_id"], changes["arm"]
        if self.robot["hands"].get(arm) != eid:
            raise WorldError("holding_not_confirmed")
        location = {k: v for k, v in changes.items() if k not in ("arm", "entity_id")}
        location.setdefault("region_id", self.robot["region_id"])
        self.robot["hands"][arm] = None
        _transition(self.entity(eid), self.location(eid, location))
        self.entity(eid).update(
            location_source="placement_confirmed", identity_source=self.source
        )
        _invalidate(self.robot)
        self.relocate_contents(eid)
        self.invalidate(changes["target"])
        self.invalidate(eid)

    def mechanism_confirmed(self, changes):
        self.entity(changes["entity_id"]).update(
            open_state=changes["open_state"],
            mechanism_source="mechanism_confirmed",
            identity_source=self.source,
        )
        self.invalidate(changes["entity_id"])

    def execution_failed(self, changes):
        # An error alone does not undo an already confirmed grasp or placement.
        # Only the affected roles explicitly reported as uncertain lose evidence.
        arm = changes.get("arm")
        if arm:
            self.hands_confirmed(
                {"hands": {k: v for k, v in self.robot["hands"].items() if k != arm}}
            )
        if eid := changes.get("entity_id"):
            row = self.entity(eid)
            if row["location"].get("relation") != "held_by" and not protected(row):
                row["state"] = "unverified"
            self.invalidate(eid)
        _invalidate(self.robot)

    def entity_removed(self, changes):
        eid = changes["entity_id"]
        entity = self.entity(eid)
        if entity["location"].get("relation") == "held_by":
            raise WorldError("cannot_remove_held_entity")
        self.invalidate(eid)
        entity["state"] = "removed"
        for child in self.entities.values():
            if child["state"] != "removed" and child["location"].get("target") == eid:
                child["state"] = "unverified"
                self.invalidate(child["entity_id"])

    def entity_corrected(self, changes):
        eid = changes["entity_id"]
        entity = self.entity(eid)
        if not (changes.keys() - {"entity_id", "reason"}):
            raise WorldError("empty_correction", 422)
        if dest := changes.get("reassign_to"):
            if dest == eid:
                raise WorldError("invalid_correction", 422)
            canonical = self.entity(dest)
            if canonical["location"].get("relation") == "held_by":
                raise WorldError("cannot_reassign_held_entity")
            self.entity_removed(changes)
            entity["corrected_to"] = dest
            canonical["last_observation"] = entity["last_observation"]
            self.invalidate(dest)
            entity = canonical
            eid = dest
        if "location" in changes:
            if entity["location"].get("relation") == "held_by":
                raise WorldError("holding_conflict")
            _transition(entity, self.location(eid, changes["location"]))
            entity["location_source"] = "entity_corrected"
            self.relocate_contents(eid)
            self.invalidate(eid)
        entity.update(
            {k: changes[k] for k in ("kind", "label", "open_state") if k in changes}
        )
        entity["identity_source"] = "correction"
        if "open_state" in changes:
            entity["mechanism_source"] = "entity_corrected"
        if "color" in changes.get("attributes", {}):
            entity["color_conflict"] = False
        entity["attributes"].update(changes.get("attributes", {}))
        if "color" in entity["attributes"]:
            entity["color"] = entity["attributes"]["color"]


def _delta(before, after):
    old, new = {}, {}
    for name in ("robots", "regions"):
        old[name], new[name] = {}, {}
        for key, row in after[name].items():
            if row != before[name].get(key):
                if key in before[name]:
                    old[name][key] = before[name][key]
                new[name][key] = row
    old["entities"], new["entities"] = [], []
    for i, row in enumerate(after["entities"]):
        if i < len(before["entities"]):
            if row == before["entities"][i]:
                continue
            old["entities"].append(before["entities"][i])
        new["entities"].append(row)
    return old, new


def _legacy_sources(db, state):
    """Reconstruct per-field provenance only from committed deltas, never predictions.

    The old log stays immutable. Backfill is materialized with the next real
    write, so even an archived world can be inspected without a migration.
    """
    legacy = {
        e["entity_id"]: e for e in state["entities"] if "location_source" not in e
    }
    if not legacy:
        return
    for e in legacy.values():
        e.update(location_source="unknown", identity_source="unknown")
    for body, delta in db.execute(
        "SELECT body,delta FROM world_events WHERE world=? AND revision<=? ORDER BY revision",
        (state["world_id"], state["world_revision"]),
    ):
        event = json.loads(body)
        typ = event["event_type"]
        change = json.loads(delta)
        before = {r["entity_id"]: r for r in change["before"]["entities"]}
        for prior in change["after"]["entities"]:
            eid = prior["entity_id"]
            if eid not in legacy:
                continue
            e = legacy[eid]
            if typ == "observation":
                if e["identity_source"] == "unknown":
                    e["identity_source"] = "visual"
                if (
                    event["source"] == "control"
                    and not event["changes"].get("reuse")
                    and any(
                        item.get("entity_id") == eid
                        for item in event["changes"]["objects"]
                    )
                ):
                    e["identity_source"] = "control"
                if e["location_source"] == "unknown":
                    e["location_source"] = "visual"
                continue
            if typ == "entity_corrected":
                e["identity_source"] = "correction"
            if (
                typ in ("mechanism_confirmed", "entity_corrected")
                and "open_state" in event["changes"]
            ):
                e["mechanism_source"] = typ
                e["open_state"] = prior["open_state"]
            if typ in (
                "hands_confirmed",
                "placement_confirmed",
                "grasp_confirmed",
                "execution_failed",
                "navigation_confirmed",
            ) or (typ == "entity_corrected" and "location" in event["changes"]):
                if (
                    typ == "execution_failed"
                    and before.get(eid, {}).get("location") == prior["location"]
                ):
                    continue
                if prior["location"].get("relation") == "held_by":
                    src = "grasp_confirmed"
                elif typ in ("hands_confirmed", "execution_failed"):
                    src = "unknown"
                else:
                    src = typ
                e["location_source"] = src
                if src == "unknown":
                    e["location"] = prior["location"]
                if src in LOCKED:
                    e["identity_source"] = (
                        "correction" if src == "entity_corrected" else event["source"]
                    )
                    e["location"] = prior["location"]
                    e.pop("previous_location", None)
                    if "previous_location" in prior:
                        e["previous_location"] = prior["previous_location"]


class WorldStore:
    """File-backed SQLite, using one connection per operation across web workers."""

    def __init__(self, path):
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=10)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
            CREATE TABLE IF NOT EXISTS worlds (
                world TEXT PRIMARY KEY,
                state TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS world_events (
                world TEXT NOT NULL, revision INTEGER NOT NULL, event TEXT NOT NULL,
                stream TEXT, sequence INTEGER, observation TEXT,
                body TEXT NOT NULL, receipt TEXT NOT NULL, delta TEXT NOT NULL,
                PRIMARY KEY(world,revision), UNIQUE(world,event), UNIQUE(world,observation));
            CREATE INDEX IF NOT EXISTS world_event_order
                ON world_events(world,stream,sequence);
            CREATE INDEX IF NOT EXISTS world_command_history
                ON world_events(world,json_extract(body,'$.request_id'),revision)
                WHERE json_extract(body,'$.source')='control';
            CREATE TABLE IF NOT EXISTS world_predictions (
                world TEXT NOT NULL, request TEXT NOT NULL, body TEXT NOT NULL,
                PRIMARY KEY(world,request));
            """)

    @contextmanager
    def _db(self, write=False):
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db

    @staticmethod
    def _read(db, world_id, write=False):
        row = db.execute(
            "SELECT state FROM worlds WHERE world=?", (_identifier(world_id),)
        ).fetchone()
        if not row:
            raise WorldError("world_not_found", 404)
        state = json.loads(row[0])
        if state["retired"] and write:
            raise WorldError("world_retired")
        _legacy_sources(db, state)
        return state

    def ensure(self, world_id, mode="real"):
        _identifier(world_id)
        if mode not in ("real", "sim_vision"):
            raise WorldError("invalid_world_mode", 422)
        initial = {
            "world_id": world_id,
            "mode": mode,
            "world_revision": 0,
            "retired": False,
            "entities": [],
            "robots": {},
            "regions": {},
        }
        with self._db(write=True) as db:
            db.execute(
                "INSERT OR IGNORE INTO worlds VALUES(?,?)", (world_id, _encode(initial))
            )
            state = self._read(db, world_id, write=True)
            if state["mode"] != mode:
                raise WorldError("world_mode_conflict")
            return state

    def retire(self, world_id):
        with self._db(write=True) as db:
            state = self._read(db, world_id)
            if state["mode"] != "sim_vision":
                raise WorldError("persistent_workspace")
            state["retired"] = True
            db.execute(
                "UPDATE worlds SET state=? WHERE world=?", (_encode(state), world_id)
            )

    def snapshot(self, world_id):
        with self._db() as db:
            return self._read(db, world_id)

    def events(self, world_id, after=0, limit=100):
        if (
            type(after) != int
            or not 0 <= after < 2**63
            or type(limit) != int
            or not 1 <= limit <= 1000
        ):
            raise WorldError("invalid_event_range", 422)
        with self._db() as db:
            self._read(db, world_id)
            return [
                {**json.loads(row[0]), **json.loads(row[1])}
                for row in db.execute(
                    "SELECT body,delta FROM world_events WHERE world=? AND revision>? ORDER BY revision LIMIT ?",
                    (world_id, after, limit),
                )
            ]

    def command_events(self, world_id, request_ids):
        """Only confirmed or failed control events belonging to this conversation."""
        if not request_ids:
            return []
        if len(request_ids) > 8 or isinstance(request_ids, str):
            raise WorldError("invalid_request_list", 422)
        ids = [_identifier(i) for i in request_ids]
        with self._db() as db:
            self._read(db, world_id)
            result = []
            for row in db.execute(
                """
                SELECT revision,body FROM world_events
                WHERE world=? AND json_extract(body,'$.source')='control'
                AND json_extract(body,'$.request_id') IN (SELECT value FROM json_each(?))
                AND json_extract(body,'$.event_type') IN
                    ('grasp_confirmed','hands_confirmed','placement_confirmed',
                     'navigation_confirmed','mechanism_confirmed','execution_failed')
                ORDER BY revision""",
                (world_id, _encode(ids)),
            ):
                event = json.loads(row[1])
                result.append(
                    {
                        "request_id": event["request_id"],
                        "command_id": event.get("command_id"),
                        "event_type": event["event_type"],
                        "robot_id": event["robot_id"],
                        "world_revision": row[0],
                        "changes": event["changes"],
                    }
                )
            return result

    def predict(self, world_id, request_id, body):
        """A plan remains an immutable, separate record even after feedback."""
        _identifier(request_id)
        data = _encode(body)
        if not isinstance(body, dict) or len(data.encode()) > 1024 * 1024:
            raise WorldError("invalid_prediction", 422)
        with self._db(write=True) as db:
            state = self._read(db, world_id, write=True)
            previous = db.execute(
                "SELECT body FROM world_predictions WHERE world=? AND request=?",
                (world_id, request_id),
            ).fetchone()
            if previous:
                if previous[0] != data:
                    raise WorldError("prediction_conflict")
                return
            if (
                body.get("world_id", world_id) != world_id
                or body.get("world_revision", state["world_revision"])
                != state["world_revision"]
            ):
                raise WorldError("stale_prediction")
            db.execute(
                "INSERT INTO world_predictions VALUES(?,?,?)",
                (world_id, request_id, data),
            )

    def prediction(self, world_id, request_id):
        with self._db() as db:
            row = db.execute(
                "SELECT body FROM world_predictions WHERE world=? AND request=?",
                (_identifier(world_id), _identifier(request_id)),
            ).fetchone()
            return json.loads(row[0]) if row else None

    def apply(
        self, world_id, event, *, persist_image=None, review=None, observed_in=None
    ):
        with self._db(write=True) as db:
            return self._apply(
                db,
                world_id,
                event,
                persist_image=persist_image,
                review=review,
                observed_in=observed_in,
            )

    def camera_snapshot(
        self, world_id, rid, revision, *, observation=None, review=None, evidence=None
    ):
        """Publish a frame and its hand report together or roll back both events.

        Inventory and crop review have completed before acquiring the write lock.
        The local-id lookup must see exactly the version that will be committed.
        """
        from .feedback import resolve_hands

        with self._db(write=True) as db:
            state = self._read(db, world_id, write=True)
            if state["world_revision"] != revision:
                raise WorldError("stale_world_revision")
            if observation is not None:
                self._apply(db, world_id, observation, review=review)
                state = self._read(db, world_id)
            if evidence is not None:
                row = db.execute(
                    """SELECT json_extract(body,'$.handoff.commands') FROM world_predictions
                       WHERE world=? AND json_extract(body,'$.robot_id')=?
                       AND json_extract(body,'$.world_revision')=?
                       ORDER BY rowid DESC LIMIT 1""",
                    (world_id, rid, revision),
                ).fetchone()
                hands = resolve_hands(
                    state, rid, evidence, json.loads(row[0]) if row and row[0] else []
                )
                self._apply(
                    db,
                    world_id,
                    {
                        "event_id": "hands-" + evidence["observation_id"],
                        "event_type": "hands_confirmed",
                        "source": "control",
                        "robot_id": rid,
                        "base_revision": state["world_revision"],
                        "changes": {"hands": hands},
                    },
                    observed_in=state["robots"][rid]["observation_id"]
                    if any(hands.values())
                    else None,
                )
                state = self._read(db, world_id)
            return state

    def _apply(
        self, db, world_id, event, *, persist_image=None, review=None, observed_in=None
    ):
        try:
            validated = WorldEvent.validate_python(event, strict=True)
            data = validated.model_dump(mode="json", exclude_none=True)
            body = _encode(data)
            if len(body.encode()) > 1024 * 1024:
                raise WorldError("event_too_large", 413)
        except ValidationError:
            raise WorldError("invalid_world_event", 422) from None
        rid, eid, seq = validated.robot_id, validated.event_id, validated.sequence
        stream = _encode([validated.source, rid, validated.request_id])
        obs = data["changes"].get("observation_id")
        state = self._read(db, world_id, write=True)
        previous = db.execute(
            "SELECT body,receipt FROM world_events WHERE world=? AND event=?",
            (world_id, eid),
        ).fetchone()
        if previous:
            if previous[0] != body:
                raise WorldError("event_conflict")
            return dict(json.loads(previous[1]), duplicate=True)
        if state["world_revision"] != validated.base_revision:
            raise WorldError("stale_world_revision")
        if seq is not None:
            last = db.execute(
                "SELECT max(sequence) FROM world_events WHERE world=? AND stream=?",
                (world_id, stream),
            ).fetchone()[0]
            if last is not None and last >= seq:
                raise WorldError("stale_sequence")
        if (
            obs
            and db.execute(
                "SELECT 1 FROM world_events WHERE world=? AND observation=?",
                (world_id, obs),
            ).fetchone()
        ):
            raise WorldError("observation_reused")
        at = time.time_ns()
        before = deepcopy(state)
        graph = _Graph(state, rid, at, data["source"], review)
        # The discriminated input union limits dispatch to known event types.
        if validated.event_type == "hands_confirmed":
            graph.hands_confirmed(data["changes"], observed_in=observed_in)
        else:
            getattr(graph, validated.event_type)(data["changes"])
        state["world_revision"] += 1
        try:
            WorldSnapshot.model_validate(state)
        except ValidationError:
            raise WorldError("invalid_graph_update", 422) from None
        # Reject invalid events before touching media. A failed write rolls
        # back the graph, so a published view never points at a partial file.
        if persist_image is not None and persist_image() != data["changes"].get(
            "image_ref"
        ):
            raise WorldError("image_mismatch", 422)
        old, new = _delta(before, state)
        version = state["world_revision"]
        receipt = {
            "world_id": world_id,
            "event_id": eid,
            "world_revision": version,
            "bindings": graph.bindings,
            "duplicate": False,
        }
        delta = {
            "world_id": world_id,
            "world_revision": version,
            "at_ns": at,
            "before": old,
            "after": new,
        }
        db.execute(
            "UPDATE worlds SET state=? WHERE world=?", (_encode(state), world_id)
        )
        db.execute(
            "INSERT INTO world_events VALUES(?,?,?,?,?,?,?,?,?)",
            (
                world_id,
                version,
                eid,
                stream,
                seq,
                obs,
                body,
                _encode(receipt),
                _encode(delta),
            ),
        )
        return receipt
