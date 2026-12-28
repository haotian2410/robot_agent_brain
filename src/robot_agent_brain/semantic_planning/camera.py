"""Per-frame, planning-only adapter. No simulation scene or catalog input."""

from __future__ import annotations

from hashlib import sha256
from typing import TYPE_CHECKING

import httpx

from ..v4.light import normalize
from ..v4.vision import ask, px, write
from .parser import Abstain
from .points import PROMPT, SINGLE, evidence
from .proximity import resolve

if TYPE_CHECKING:
    from .engine import Engine


class CameraProbe:
    """Only used on independent turns with frame-local empty-hand attestations."""

    def __init__(self, engine: Engine, meta):
        self.engine = engine
        self.meta = meta
        self.tokens = None
        self.trace = {"lane": "full"}
        self.unlocated = None

    def probe(self, text):
        try:
            gate, self.tokens = self.engine.parse(text, self.trace, visual=True)
            return gate["operation"]
        except (Abstain, ValueError, LookupError, httpx.HTTPError) as exc:
            self.trace["reason"] = str(exc)[:100]
            return "standard"

    def fill(self, text, task, obs, arms):
        if (
            any(obs.get(k) != v for k, v in self.meta.items())
            or not self.tokens
            or len({o["id"] for o in obs["objects"]}) != len(obs["objects"])
        ):
            raise ValueError("stale_observation")
        try:
            values = self.engine.ground(
                task, text, self.tokens, obs, arms, self.trace, visual=True
            )
            slots = self.trace["robot_slots"]
            missing = slots["missing"]
            if slots.get("verify_access"):
                raise Abstain("mechanism_access_unconfirmed")
            if missing:
                # Unknown identity is NOT permission to choose arbitrarily. Multiple
                # matches, crossed modifiers and unseen preconditions stay full.
                if set(missing.values()) != {"not_observed"}:
                    raise Abstain("ambiguous_instance")
                if any(
                    row.get("id") == values.get("d")
                    and row.get("open_state") in {"closed", "unknown"}
                    for row in obs["objects"]
                ):
                    raise Abstain("mechanism_access_unconfirmed")
                self.unlocated = (task, text, values, slots)
                self.trace["lane"] = "camera_review"
                return None
            if values.get("r") == "near" and any(o.get("_history_only") for o in obs["objects"]):
                raise Abstain("missing_position")
            params = resolve(values, obs["objects"], text)
            plan = normalize(params, task, obs["objects"], arms, text)
            self.trace.update(lane="camera", operation=task)
            return plan
        except (Abstain, ValueError, LookupError) as exc:
            self.trace["reason"] = str(exc)[:100]
            return None

    def review(self, mode, planner):
        """Never serialize a missing operand as a guessed Command or a state change."""
        task, text, params, slots = self.unlocated
        planner._check_frame()
        folder = planner.folder
        meta = dict(self.meta, version=1, path=str((folder / "original.rgb").resolve()))
        items = planner.observation["objects"]
        index = {row["id"]: row for row in items}
        arms = params["arm"]

        def point(coords, source):
            return {
                "point_xy": coords,
                "pixel_xy": px(coords, self.meta["image_size"]),
                "coordinate_system": "image_normalized_1000",
                "source": source,
            }

        def role(field):
            oid = params[field]
            if oid is not None and (type(oid) is not int or oid not in index):
                raise ValueError("foreign_object")
            row = index.get(oid)
            center = None
            if row:
                x, y, right, bottom = row["bbox_2d"]
                center = point([(x + right) / 2, (y + bottom) / 2], "detected_center")
            return {
                "target": oid,
                "entity_id": oid,
                "binding_status": "observed" if row else "unresolved",
                "target_semantics": slots["operands"][field],
                "target_2d": center,
                "needs_localization": not row,
                "reason": slots["missing"].get(field),
            }

        args = role("s")
        step = {"step": 1, "skill": task, "arm": arms, "item": params["s"]}
        visual = False
        if task == "PickAndPlace":
            dest = role("d")
            visual = params.get("m") == "visual"
            dest.update(
                placement_mode=params["m"], needs_placement=visual, placement_2d=None
            )
            step.update(target=dest["target"])
            if visual:
                step.update(relation="visual_placement", description=text)
                dest.update(support_id=dest["target"], placement_description=text)
                raw = ask(
                    planner.model,
                    folder,
                    "placement-1",
                    PROMPT + "只返回 point_xy，无法确定时返回空数组。",
                    {
                        "instruction": text,
                        "objects": evidence(planner.observation),
                        "roles": slots["operands"],
                    },
                    planner.images,
                    SINGLE,
                )
                if raw["point_xy"]:
                    dest.update(
                        placement_2d=point(raw["point_xy"], "vlm_estimate"),
                        needs_placement=False,
                    )
            else:
                step.update(relation=params["r"])
                dest["relation"] = params["r"]
            args = {"PickUp": args, "PlaceOn": dest}
        command = {
            "command_id": "1",
            "skill_name": task,
            "arm": arms,
            "depends_on": [],
            "parameters": args,
        }
        review = {
            "schema_version": "visual_task_review/2"
            if visual
            else "visual_task_review/1",
            "status": "review_required",
            "executed": False,
            "dispatchable": False,
            "requires_control_review": True,
            "task_description": text,
            "observation": meta,
            "commands": [command],
            "runtime_mode": mode,
            "request_id": folder.name,
            "fingerprint": sha256(
                (meta["observation_id"] + "\0" + text).encode()
            ).hexdigest(),
        }
        write(
            folder / "objects.json",
            dict(
                planner.observation,
                observation=meta,
                objects=[dict(row, entity_id=row["id"]) for row in items],
            ),
        )
        write(folder / "task.review.json", review)
        # No execution row, no predicted holding and no cross-frame ID in memory.
        result = dict(
            runtime_mode=mode,
            **self.meta,
            executed=False,
            dispatchable=False,
            status="review_required",
            requires_control_review=True,
            visual_placement=visual,
            light_task=True,
            predicted={},
            task_skills=[step],
            semantic_steps=[],
        )
        write(folder / "manifest.tmp", result)
        (folder / "manifest.tmp").replace(folder / "manifest.json")
        return result
