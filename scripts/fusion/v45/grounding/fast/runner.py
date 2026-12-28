"""R4 opt-in planners. Simulated feedback only. No execution paths."""

from pathlib import Path

from graph_vlm import read_photo
from shared45 import digest, save

from grounding.fast.policy import SingleBranch
from grounding.fast.slots import CameraSlots, TruthSlots
from grounding.local import LocalVerifier
from grounding.review.points import center_point, estimate
from grounding.review.runner import PointReview
from grounding.runner import GroundedPreview
from grounding.workspace import ROOT


class CameraReview(PointReview):
    """A review file may contain partial bindings and a distinct peer constraint."""

    experiment = "grounding-r4-review"
    branch = SingleBranch

    def _load_slots(self):
        return CameraSlots()


class TruthPreview(GroundedPreview):
    """Instance binding is strict. VLM locations are optional advice only."""

    experiment = "grounding-r4-truth"
    branch = SingleBranch

    def __init__(
        self, session, mode="sim_truth", arms=1, *, root=None, point_call=None
    ):
        if mode != "sim_truth":
            raise ValueError("truth_mode_only")
        super().__init__(session, mode, arms, root=root or ROOT / "runtime/fast-truth")
        self.point_call = point_call or LocalVerifier.http

    def _load_slots(self):
        return TruthSlots()

    def _placement(self, text, obs, compiled, folder):
        return recommend(text, obs, compiled, folder, self.point_call)


def recommend(text, obs, compiled, folder, call):
    """One image, one request. An unavailable point never fabricates a location.

    The caller has already checked hand state and compiled the requested roles.
    Preserve the reference object separately from the actual support. Enforce
    provenance and types only, never point quality or proximity to any boxes.
    """
    if compiled["observation_id"] != obs["observation_id"]:
        raise ValueError("preview_frame_mismatch")
    p = compiled["parameters"]
    source, support, ref = p["s"], p["d"], compiled["reference_id"]
    table = {o["id"]: o for o in obs["objects"]}
    ids = {
        "source": source,
        "support": support,
        "reference": ref if ref is not None else support,
    }
    if (
        len(table) != len(obs["objects"])
        or any(k not in table for k in ids.values())
        or source in {ref, support}
    ):
        raise ValueError("invalid_placement_binding")
    info = {"requested": [], "ms": 0}
    hint = None
    if obs.get("path"):
        image, sha = read_photo(obs["path"])
        if sha != obs["image_sha256"]:
            raise ValueError("stale_image")
        roles = {}
        for role, k in ids.items():
            obj = table[k]
            xy = center_point(obj, image.size)
            roles[role] = {
                **{f: obj[f] for f in ("id", "kind", "label", "color") if f in obj},
                "center": xy["point_xy"] if xy else None,
            }
        roles["constraint"] = {
            "relation": "near" if ref is not None else p["r"],
            "layer": p.get("layer"),
        }
        tips, info = estimate(call, image, text, roles, ["placement_xy"])
        if digest(Path(obs["path"]).read_bytes()) != sha:
            raise ValueError("stale_image")
        if "placement_xy" in tips:
            hint = dict(
                tips["placement_xy"],
                observation_id=obs["observation_id"],
                camera_id=obs.get("camera_id") or "fixture-rgb",
                image_size=list(image.size),
                image_sha256=sha,
            )
    else:
        info["error"] = "image_unavailable"
    advice = {
        "target": support,
        "placement_2d": hint,
        "point_advisory": True,
        "requires_control_review": True,
        "needs_placement": not bool(hint),
        "placement_description": text,
    }
    if ref is not None:
        advice.update(reference_id=ref, reference_relation="near")
    if p.get("layer") is not None:
        advice["layer"] = p["layer"]
    save(
        folder / "manifest.json",
        dict(
            observation_id=obs["observation_id"],
            image_sha256=obs.get("image_sha256"),
            roles=ids,
            place=advice,
            vlm=info,
            dispatchable=False,
            executed=False,
        ),
    )
    return advice
