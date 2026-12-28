"""Pure Python physical footprint check for the isolated static MJCF fixtures.

This helper knows only geometry and instance IDs. A candidate center is evidence
for choosing a cardinal relation. It is not an execution pose or a 3-D plan.
Use only with the matched sim_truth snapshot. Missing evidence returns None.
"""

import json
import xml.etree.ElementTree as ET
from functools import lru_cache
from math import cos, hypot, isfinite, radians, sin
from pathlib import Path

_ASSETS = Path(__file__).resolve().parents[3].parent / "ObjectLibraryServer/data/models"
# The static snapshots use the same sim_truth world axes as scene_layout.py.
_AXES = (("left", 0, -1), ("right", 0, 1), ("front", 1, 1), ("behind", 1, -1))
_GAP = 0.05
_MIN_CLEARANCE = 0.01
_CONTACT_EPS = 0.001


def _vec(x, n=3):
    v = tuple(float(a) for a in x.split())
    if len(v) != n or not all(map(isfinite, v)):
        raise ValueError("unexpected geometry")
    return v


@lru_cache(maxsize=128)
def _rotated_mesh(path, stamp, scale, yaw):
    # The caller keys this cache with the actual model file stat.
    co, si = cos(yaw), sin(yaw)
    low, high = [float("inf")] * 3, [float("-inf")] * 3
    with path.open(encoding="utf-8") as f:
        for line in f:
            if not line.startswith("v "):
                continue
            x, y, z = _vec(line[2:])
            x, y, z = x * scale[0], y * scale[1], z * scale[2]
            for i, v in enumerate((x * co - y * si, x * si + y * co, z)):
                low[i] = min(low[i], v)
                high[i] = max(high[i], v)
    if any(b <= a for a, b in zip(low, high)):
        raise ValueError("empty mesh")
    return low, high


def _geom_box(node, assets):
    if set(node.attrib) - {"type", "pos", "euler", "size", "rgba", "mesh"}:
        raise ValueError("unsupported transform")
    position = _vec(node.attrib["pos"])
    roll, pitch, degrees = _vec(node.get("euler", "0 0 0"))
    if roll or pitch:
        raise ValueError("tilted fixture")
    kind = node.get("type")
    if kind == "mesh":
        mesh = assets[node.attrib["mesh"]]
        if set(mesh.attrib) - {"name", "file", "scale"}:
            raise ValueError("mesh origin not verified")
        path = Path(mesh.attrib["file"]).resolve(strict=True)
        if not path.is_relative_to(_ASSETS.resolve()) or path.suffix != ".obj":
            raise ValueError("not an OLS OBJ")
        stat = path.stat()
        low, high = _rotated_mesh(
            path,
            (stat.st_mtime_ns, stat.st_size),
            _vec(mesh.attrib["scale"]),
            radians(degrees),
        )
    elif kind == "box" and not degrees:
        high = _vec(node.attrib["size"])
        low = [-v for v in high]
    elif kind == "cylinder":
        radius, height = _vec(node.attrib["size"], 2)
        high = (radius, radius, height)
        low = (-radius, -radius, -height)
    else:
        raise ValueError("unsupported primitive")
    return tuple(tuple(a + b for a, b in zip(position, bound)) for bound in (low, high))


def _footprints(path):
    if path.name != "scene.json" or not (path.parent / "model.xml").is_file():
        return None
    scene = json.loads(path.read_text())
    if (
        scene.get("mjcf") != "model.xml"
        or scene.get("source") != "MuJoCo static tabletop fixture"
    ):
        return None
    model = ET.parse(path.parent / "model.xml").getroot()
    if (
        model.get("model") != path.parent.name
        or model.find("compiler").get("angle") != "degree"
    ):
        return None
    if any(x.tag not in ("asset", "compiler", "visual", "worldbody") for x in model):
        return None
    assets = {x.attrib["name"]: x for x in model.findall("asset/mesh")}
    world = model.find("worldbody")
    if any(node.tag not in ("body", "light", "camera") for node in world):
        return None
    bodies = world.findall("body")
    if len(bodies) != len(scene["objects"]):
        return None
    result = {}
    table = None
    first_id = 0
    for body_id, (obj, body) in enumerate(zip(scene["objects"], bodies), 1):
        ident = obj["object_id_in_scene"]
        # Reject mismatched instances or unaccounted geometry, e.g. moved bodies.
        if (
            ident in result
            or body.attrib != {"name": f"instance{ident}"}
            or obj["mujoco_body"] != body_id
            or not len(body)
            or any(g.tag != "geom" for g in body)
        ):
            return None
        if obj["geom_ids"] != list(range(first_id, first_id + len(body))):
            return None
        first_id += len(body)
        geoms = [_geom_box(g, assets) for g in body]
        centers = obj["world_positions_m"]
        if len(centers) != len(geoms):
            return None
        for (lo, hi), c in zip(geoms, centers):
            if len(c) != 3 or not all(a <= p <= b for a, p, b in zip(lo, c, hi)):
                return None
        result[ident] = tuple(
            tuple(fn(box[k][i] for box in geoms) for i in range(3))
            for k, fn in enumerate((min, max))
        )
        if obj["object_name_in_scene"] == "table":
            if table is not None or len(body) != 1 or body[0].get("type") != "box":
                return None
            table = ident
    if table is None:
        return None
    return table, result


def _gap(a, b):
    return hypot(*(max(0, a[0][i] - b[1][i], b[0][i] - a[1][i]) for i in range(2)))


def choose_near(scene_path, item_id, reference_id):
    """Find the most open side at a 5 cm edge gap on a common horizontal table.

    The conservative swept footprint is the fixed-yaw, world-axis bounding
    rectangle at the *destination*. This does not validate the robot trajectory.
    """
    if (
        type(item_id) is not int
        or type(reference_id) is not int
        or item_id == reference_id
    ):
        return None
    try:
        geometry = _footprints(Path(scene_path))
    except (
        TypeError,
        ValueError,
        OSError,
        AttributeError,
        KeyError,
        IndexError,
        ET.ParseError,
        OverflowError,
    ):
        return None
    if not geometry:
        return None
    table, boxes = geometry
    if table in (item_id, reference_id) or not {item_id, reference_id} <= boxes.keys():
        return None
    base = boxes[table]
    item, ref = boxes[item_id], boxes[reference_id]
    height = base[1][2]
    if any(abs(b[0][2] - height) > _CONTACT_EPS for b in (item, ref)):
        return None
    others = {k: b for k, b in boxes.items() if k not in (item_id, table)}
    if any(
        _gap(item, b) == 0 and b[1][2] > item[1][2] + _CONTACT_EPS
        for b in others.values()
    ):
        return None
    sides = []
    half = [(item[1][i] - item[0][i]) / 2 for i in range(2)]
    for label, axis, sign in _AXES:
        center = [(ref[0][i] + ref[1][i]) / 2 for i in range(2)]
        center[axis] = ref[int(sign > 0)][axis] + sign * (_GAP + half[axis])
        rect = tuple(tuple(center[i] + s * half[i] for i in range(2)) for s in (-1, 1))
        wall = min(
            min(rect[0][i] - base[0][i], base[1][i] - rect[1][i]) for i in range(2)
        )
        clearance = min(
            [wall] + [_gap(rect, b) for k, b in others.items() if k != reference_id]
        )
        if clearance >= _MIN_CLEARANCE:
            sides.append(
                {
                    "relation": label,
                    "support_id": table,
                    "center_xy_m": center,
                    "world_bounds_xy_m": rect,
                    "support_height_m": height,
                    "reference_gap_m": _gap(rect, ref),
                    "other_clearance_m": clearance,
                    "boundary_clearance_m": wall,
                    "frame": "world_x_right_y_front",
                    "fixed_yaw": True,
                }
            )
    if not sides:
        return None
    best = max(sides, key=lambda candidate: candidate["other_clearance_m"])
    return {**best, "feasible_sides": [s["relation"] for s in sides]}


if __name__ == "__main__":
    import sys
    from math import isclose

    rows = [json.loads(s) for s in Path(sys.argv[1]).read_text().splitlines()]
    count = 0
    for r in rows:
        if r["category"] != "near":
            continue
        ev = r["modes"]["sim_truth"]
        source, target = ev["expected"]["s"], ev["expected"]["d"]
        path = ev["scene_path"]
        assert choose_near(path, source, source) is None
        assert choose_near(path, source, 1) is None
        assert choose_near(path, source, 999) is None
        result = choose_near(path, source, target)
        if result:
            count += 1
            assert isclose(result["reference_gap_m"], _GAP, abs_tol=1e-10)
            assert result["other_clearance_m"] >= _MIN_CLEARANCE
            assert result["boundary_clearance_m"] >= _MIN_CLEARANCE
        print(r["id"], result)
    print(count, "resolved")
