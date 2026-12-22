"""Convert an explicit relative landing using the Scene that authorized planning."""
from math import dist, hypot

from .component_access import SceneIndex
from .geometry import world_corners
from .scene_graph import WorldTransform, world_transform

TABLE = {"left": (-1, 0, 0), "right": (1, 0, 0), "front": (0, 1, 0),
         "behind": (0, -1, 0), "above": (0, 0, 1), "below": (0, 0, -1)}
BASE = {**TABLE, "front": (1, 0, 0), "behind": (-1, 0, 0),
        "left": (0, 1, 0), "right": (0, -1, 0)}
SIDES = {"left_of": "left", "right_of": "right", "front_of": "front",
         "back": "behind", "up": "above", "down": "below"}


def axis(side, frame, reference, base):
    side = SIDES.get(side, side)
    if side not in TABLE:
        raise ValueError("placement_offset_direction_unsupported")
    if side in {"above", "below"} or frame == "table":
        return TABLE[side]
    pose, vector = (base, BASE[side]) if frame == "robot_base" else (reference, TABLE[side])
    if pose is None:
        raise ValueError("placement_offset_frame_missing")
    x, y, z = [sum(a*b for a, b in zip(row, vector)) for row in pose.linear]
    norm = hypot(x, y)
    if norm < 1e-6 or frame == "reference_local" and abs(z) > 1e-6:
        raise ValueError("placement_offset_axis_unexpressible")
    return (x/norm, y/norm, 0.)


def projected(model, pose, direction):
    points = world_corners(model, pose)
    center = tuple(sum(p[i] for p in points)/len(points) for i in range(3))
    radius = max(sum((p[i]-center[i])*direction[i] for i in range(3)) for p in points)
    return center, radius


def base_pose(scene, arm_id=None):
    if arm_id is None:
        ids = SceneIndex(scene).arm_root_ids() if scene is not None else []
        if len(ids) != 1:
            raise ValueError("placement_offset_base_unresolved")
        arm_id = next(iter(ids))
    base = world_transform(scene, arm_id)
    local = SceneIndex(scene).transform(arm_id)
    if local.parent is not None:
        raw = WorldTransform.from_local(local)
        for side in ("left", "front"):
            if dist(axis(side, "robot_base", None, raw), axis(side, "robot_base", None, base)) > 1e-6:
                raise ValueError("placement_offset_base_frame_mismatch")
    return base


def edit_landing(relation, offset, ref_model, ref_pose, model, pose, base=None):
    direction = axis(relation, offset.frame, ref_pose, base)
    center, radius = projected(ref_model, ref_pose, direction)
    anchor, item_radius = projected(model, pose, direction)
    length = offset.measurement.metres
    if offset.basis != "center_to_center":
        length += radius
    if offset.basis == "edge_to_edge":
        length += item_radius
    xyz = [center[i]+direction[i]*length + pose.position[i]-anchor[i] for i in range(3)]
    if not direction[2]:
        xyz[2] = pose.position[2]
    return WorldTransform(tuple(xyz), pose.linear)


def require_native_landing_basis(placement):
    """PUT chooses a release orientation, so only the target point can be fixed."""
    if placement and placement.offset and placement.offset.basis == "edge_to_edge":
        from ..errors import BrainError
        raise BrainError(
            "placement_offset_final_object_anchor_unsupported", "planning",
            "控制端在放置时决定物体朝向，不能保证放下后两个物体边缘之间的精确净距。"
            "可以指定物体中心间距，或指定落点距参照物边缘的距离。",
            category="capability", path="placement_target.offset.basis", value=placement.offset.basis,
        )


def control_landing(placement, scene, assets, source_id, reference_id, arm_id=None):
    from .spatial_facts import SpatialFactResolver
    require_native_landing_basis(placement)
    offset = placement.offset
    ref_pose = world_transform(scene, reference_id)
    vertical = placement.relation in {"above", "below", "up", "down"}
    base = None if vertical else base_pose(scene, arm_id)
    vector = axis(placement.relation, offset.frame, ref_pose, base)
    sides = [side for side in BASE if (side in {"above", "below"}) == vertical
             and dist(axis(side, "robot_base", ref_pose, base), vector) < 1e-6]
    if len(sides) != 1:
        raise ValueError("placement_offset_axis_unexpressible")
    distance = offset.measurement.metres
    if offset.basis != "reference_boundary":
        if assets is None:
            raise ValueError("placement_offset_geometry_missing")
        index, facts = SceneIndex(scene), SpatialFactResolver(assets)
        _, radius = projected(facts.asset(index.object(reference_id), scene), ref_pose, vector)
        distance -= radius
    if distance < 0:
        raise ValueError("placement_offset_inside_reference")
    return sides[0], distance
