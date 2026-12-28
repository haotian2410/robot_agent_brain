"""Opt-in, non-executable visual Task handoff. No control API imports."""

import fcntl
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from graph_vlm import read_photo
from protocol45 import near
from shared45 import digest, read, save
from stanza_slots import Abstain

from grounding.local import LocalVerifier
from grounding.policy import TRANSFER
from grounding.review.inventory import collect, separate
from grounding.review.points import center_point, estimate
from grounding.review.slots import ReviewSlots
from grounding.runner import GroundedPreview
from grounding.workspace import ROOT

SCHEMA = "visual_task_review/1"
POINT_KEYS = {"s": "source_xy", "d": "reference_xy"}


def assemble(task, text, args, trace, frame, image, call, *, estimate_missing=False):
    """Each operand gets its own binding. A missing role never drops its sibling."""
    table = {o["id"]: o for o in frame["objects"]}
    if len(table) != len(frame["objects"]) or task not in {
        TRANSFER,
        "PickUp",
        "Open",
        "Close",
    }:
        raise Abstain("invalid_task_or_observation")
    pair = task == TRANSFER
    verify_access = bool(pair and trace.get("verify_access"))
    if pair and args["s"] is not None and args["s"] == args["d"]:
        raise Abstain("same_instance")
    parts = {}
    requested = []
    for k in ("s", "d") if pair else ("s",):
        oid = args[k]
        row = table.get(oid)
        if oid is not None and (type(oid) != int or oid <= 0 or row is None):
            raise Abstain("foreign_object")
        sem = trace["operands"][k]
        if not sem["name"].strip():
            raise Abstain("empty_operand")
        if (
            k == "d"
            and row
            and args.get("r") == "inside"
            and (
                row.get("open_state") == "closed"
                or (row.get("open_state") == "unknown" and not verify_access)
            )
        ):
            raise Abstain("mechanism_prerequisite")
        if task in ("Open", "Close") and row and row.get("open_state") == "unknown":
            raise Abstain("unknown_mechanism")
        hint = center_point(row, image.size) if row else None
        matched = bool(row and hint)
        reason = None if matched else trace["missing"].get(k, "missing_box")
        if reason == "not_observed" and sem["name"] in trace.get("unboxed_terms", []):
            reason = "missing_box"
        parts[k] = {
            "target": oid if matched else None,
            "entity_id": row["entity_id"] if matched else None,
            "target_semantics": sem,
            "binding_status": "observed" if matched else "unresolved",
            "target_2d": hint,
            "needs_localization": not matched,
            "reason": reason,
        }
        # A term absent from the inventory may go straight to control. Weak matches
        # can receive a nonbinding hint; genuine ambiguity is never resolved by order.
        if (
            not matched
            and reason not in {"ambiguous_instance", "ambiguous_position"}
            and (estimate_missing or reason in {"missing_box", "unconfirmed_match"})
        ):
            requested.append(POINT_KEYS[k])
    placement = False
    if pair:
        ref = parts["d"]
        placement = args["m"] == "visual" or args["r"] == "near"
        support = ref["target"]
        if args["r"] == "near":
            support = None
            if parts["s"]["target"] and ref["target"]:
                try:
                    _, support = near(table, parts["s"]["target"], ref["target"], False)
                except ValueError:
                    pass
        ref.update(
            relation=args["r"],
            placement_mode="visual" if placement else "relation",
            placement_2d=None,
            needs_placement=placement,
        )
        if placement:
            ref.update(support_id=support, placement_description=text)
            if support or args["r"] != "near" or ref["target"]:
                requested.append("placement_xy")
    context = {
        k: dict(
            v["target_semantics"],
            center=v["target_2d"]["point_xy"] if v["target_2d"] else None,
        )
        for k, v in parts.items()
    }
    # Check a missing precondition and ask for optional points in the same
    # image call. A point can never stand in for an opening or a matched ID.
    if verify_access:
        context["d"].pop("open_state", None)
        if not parts["d"]["target"] and "reference_xy" not in requested:
            requested.append("reference_xy")
    hints, info = estimate(
        call, image, text, context, requested, verify_access=verify_access
    )
    for k, part in parts.items():
        hint = hints.get(POINT_KEYS[k])
        if hint:
            part.update(binding_status="estimated", target_2d=hint)
    if placement and "placement_xy" in hints:
        parts["d"].update(placement_2d=hints["placement_xy"], needs_placement=False)
    params = {"PickUp": parts["s"], "PlaceOn": parts["d"]} if pair else parts["s"]
    return {
        "command_id": "1",
        "skill_name": task,
        "arm": args["arm"],
        "depends_on": [],
        "parameters": params,
    }, info


class PointReview(GroundedPreview):
    """An explicit opt-in experiment. All output is advisory, never Commands."""

    def __init__(
        self, session, mode, arms=1, *, root=None, recognize=None, point_call=None
    ):
        if mode not in ("sim_vision", "real"):
            raise ValueError("requires_camera_session")
        super().__init__(
            session,
            mode,
            arms,
            root=root or ROOT / "runtime/review",
            recognize=recognize,
        )
        self.point_call = point_call or LocalVerifier.http
        self.detector = recognize or (
            lambda p, l: collect(Path(p), l, self.dir / "observations")
        )

    def observe(self, image, version, camera_id, *, camera_moved=False):
        weak = []

        def detect(path, local):
            known, missing = separate(self.detector(path, local))
            weak[:] = missing
            return known

        with (self.dir / "turn.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            frame = self.graph.refresh(
                image, version, camera_id, detect, camera_moved=camera_moved
            )
            if weak:
                save(
                    self.dir / "unboxed" / digest(frame["observation_id"]),
                    {"image_sha256": frame["image_sha256"], "terms": weak},
                )
            return frame

    def _unboxed(self, frame):
        path = self.dir / "unboxed" / digest(frame["observation_id"])
        if not path.is_file():
            return []
        names = read(path)
        if names["image_sha256"] != frame["image_sha256"]:
            raise Abstain("stale_rgb")
        return names["terms"]

    def _load_slots(self):
        return ReviewSlots()

    def _verify(self, frame, pending, continuation):
        obs = frame["observation_id"]
        ok, reason = self.graph.eligibility(
            obs, pending_goal=pending, requires_history=continuation
        )
        if not ok:
            raise Abstain(reason)
        if (
            frame["source"] != self.mode
            or digest(Path(frame["path"]).read_bytes()) != frame["image_sha256"]
        ):
            raise Abstain("stale_rgb")

    def turn(
        self,
        text,
        request_id,
        *,
        estimate_missing=False,
        pending=False,
        continuation=False,
    ):
        if not request_id or not text.strip():
            raise ValueError("missing_input")
        out = {
            "schema_version": SCHEMA,
            "request_id": request_id,
            "runtime_mode": self.mode,
            "requires_control_review": True,
            "dispatchable": False,
            "executed": False,
            "task_description": text,
            "status": "fallback",
        }
        with (self.dir / "turn.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                frame = self.graph.snapshot().get("frame")
                if not frame:
                    raise Abstain("need_first_image")
                self._verify(frame, pending, continuation)
                obs = frame["observation_id"]
                folder = self.dir / "reviews" / digest(request_id)
                target = folder / "task.review.json"
                stamp = digest(
                    [
                        SCHEMA,
                        self.mode,
                        text,
                        self.arms,
                        obs,
                        frame["image_sha256"],
                        estimate_missing,
                    ]
                )
                if target.exists():
                    old = read(target)
                    if old["fingerprint"] != stamp:
                        raise ValueError("request_id_conflict")
                    return old
                self.engine.configure(True, frame)
                with ThreadPoolExecutor(1) as pool:
                    gate = pool.submit(self.heads.probe, text, True)
                    args = self.engine.fill(
                        None,
                        text,
                        frame["objects"],
                        self.arms,
                        on_parsed=lambda: gate.result()["single"]["authorized"],
                    )
                    decision = gate.result()["single"]
                task = decision["authorized"]
                trace = self.engine.trace
                trace["unboxed_terms"] = self._unboxed(frame)
                save(
                    folder / "analysis.json",
                    {"jev": decision, "parameters": args, "trace": trace},
                )
                if args.get("status") == "fallback" or task == "standard":
                    raise Abstain(args.get("reason", "full_planning_required"))
                image, sha = read_photo(frame["path"])
                if sha != frame["image_sha256"]:
                    raise Abstain("stale_rgb")
                entry, info = assemble(
                    task,
                    text,
                    args,
                    trace,
                    frame,
                    image,
                    self.point_call,
                    estimate_missing=estimate_missing,
                )
                save(folder / "points.json", info)
                self._verify(frame, pending, continuation)
                if trace.get("verify_access") and info.get("access_state") != "open":
                    raise Abstain(
                        "mechanism_prerequisite"
                        if info.get("access_state") == "closed"
                        else "mechanism_access_unconfirmed"
                    )
                for obj in frame["objects"]:
                    if (
                        obj["id"] in (args["s"], args.get("d"))
                        and self.graph.binding(obj["entity_id"], obs) != obj["id"]
                    ):
                        raise Abstain("stale_binding")
                meta = {
                    k: frame[k]
                    for k in (
                        "observation_id",
                        "camera_id",
                        "version",
                        "image_sha256",
                        "path",
                    )
                }
                meta["image_size"] = list(image.size)
                out.update(
                    status="review_required",
                    fingerprint=stamp,
                    observation=meta,
                    commands=[entry],
                )
                save(
                    folder / "objects.json",
                    {"observation": meta, "objects": frame["objects"]},
                )
                save(target, out)
                return out
            except (OSError, Abstain) as e:
                return dict(out, reason=str(e))
