"""Choose an unoccupied adjacent side when a visible support can be established."""

import math


def contains(box, xy):
    return box[0] <= xy[0] <= box[2] and box[1] <= xy[1] <= box[3]


def area(box):
    return max(0, box[2] - box[0]) * max(0, box[3] - box[1])


def overlap(a, b):
    return area([max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])])


def center(a):
    return [(a[0] + a[2]) / 2, (a[1] + a[3]) / 2]


def near(table, item, ref, geometry):
    """Do not treat an opaque object or vessel as the supporting plane."""
    src = table[item]["bbox_2d"]
    goal = table[ref]["bbox_2d"]
    surfaces = [
        o
        for i, o in table.items()
        if i not in (ref, item)
        and o.get("support") == "surface"
        and contains(o["bbox_2d"], center(goal))
        and area(o["bbox_2d"]) > area(goal) * 2
    ]
    if len(surfaces) != 1:
        raise ValueError("near_support_unconfirmed")
    surface = surfaces[0]
    # Only the overhead geometry branch may infer a free side without another view.
    # A normal visual bbox by itself is never proof of a usable surface.
    if geometry:
        x, y = center(goal)
        w, h = (src[2] - src[0]) / 2, (src[3] - src[1]) / 2
        options = []
        for k, (cx, cy) in [
            ("left", (goal[0] - w - 12, y)),
            ("right", (goal[2] + w + 12, y)),
            ("front", (x, goal[3] + h + 12)),
            ("behind", (x, goal[1] - h - 12)),
        ]:
            b = [cx - w, cy - h, cx + w, cy + h]
            if area(b) <= 0 or overlap(surface["bbox_2d"], b) != area(b):
                continue
            others = [
                o["bbox_2d"]
                for i, o in table.items()
                if i not in (item, surface["id"], ref)
            ]
            if any(overlap(t, b) > 0 for t in others):
                continue
            pad = min(
                b[0] - surface["bbox_2d"][0],
                b[1] - surface["bbox_2d"][1],
                surface["bbox_2d"][2] - b[2],
                surface["bbox_2d"][3] - b[3],
            )
            sep = min([math.dist(center(t), (cx, cy)) for t in others] + [pad])
            if sep > 5:
                options.append((sep, k))
        if options:
            return max(options)[1], surface["id"]
    return None, surface["id"]


def resolve(values, objects, text, *, truth=False):
    if values.get("r") != "near":
        return values
    if values.get("m") != "relation" or {"desc", "layer", "distance_m"} & values.keys():
        raise ValueError("ambiguous_near")
    table = {o["id"]: o for o in objects}
    src, ref = values["s"], values["d"]
    if src == ref or src not in table or ref not in table:
        raise ValueError("invalid_reference")
    direction, support = near(table, src, ref, truth)
    if direction:
        return {**values, "r": direction}
    return {
        k: v
        for k, v in dict(values, d=support, m="visual", desc=text).items()
        if k != "r"
    }
