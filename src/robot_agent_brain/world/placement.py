"""Use current-view evidence only. A placement suggestion is never a motion command."""

from collections import defaultdict

from jsonschema import ValidationError

from ..semantic_planning.points import GROUP, PROMPT, SINGLE
from ..v4.vision import ask, mark, px, write
from .perception import visible
from .policy import stable_placements
from .store import WorldError


def suggest(
    model, folder, image, snapshot, rid, instruction, members, stage="placement"
):
    robot = snapshot["robots"].get(rid, {})
    objects = visible(snapshot, rid)
    visible_ids = {o["id"] for o in objects}
    known = {o["entity_id"] for o in snapshot["entities"] if o["state"] == "confirmed"}
    ids = {m["item_id"] for m in members}
    if not ids or len(ids) != len(members) or not ids <= known:
        raise WorldError("invalid_members", 422)
    if (
        image is None
        or not robot.get("observation_id")
        or list(image.size) != robot["image_size"]
        or any(
            m["support_id"] not in visible_ids
            or m.get("reference_id", m["support_id"]) not in visible_ids
            for m in members
        )
    ):
        raise WorldError("current_view_required")
    if any(m["item_id"] == m["support_id"] for m in members):
        raise WorldError("same_object", 422)
    single = len(ids) == 1
    prompt = PROMPT + (
        "只给一个 point_xy，无法判断返回空数组。"
        if single
        else "一次为整组给出 placements，按搬运顺序排列，每个 item_id 恰好一次。"
    )
    # The moving member can be occluded in the gripper. Only the destination
    # and any spatial reference must appear in the current view.
    data = {"instruction": instruction, "objects": objects, "members": members}
    support = {m["item_id"]: m["support_id"] for m in members}
    for attempt in range(2):
        try:
            answer = ask(
                model,
                folder,
                stage,
                prompt,
                data,
                [image, mark(image, objects)],
                SINGLE if single else GROUP,
                attempt,
            )
            if single and not answer["point_xy"]:
                return []
            rows = (
                [dict(answer, item_id=members[0]["item_id"])]
                if single
                else answer["placements"]
            )
            if not rows:
                return []
            if len(rows) != len(ids) or {r["item_id"] for r in rows} != ids:
                raise ValueError("placement_members_mismatch")
            pixels = [tuple(px(r["point_xy"], image.size)) for r in rows]
            if len(set(pixels)) != len(rows):
                raise ValueError("duplicate_placement_pixel")
            return [
                {
                    "item_id": r["item_id"],
                    "support_id": support[r["item_id"]],
                    "point_xy": r["point_xy"],
                    "pixel_xy": list(pixel),
                    "coordinate_system": "image_normalized_1000",
                    "observation_id": robot["observation_id"],
                    "camera_id": robot["camera_id"],
                    "image_size": list(image.size),
                    "image_sha256": robot["image_ref"],
                }
                for r, pixel in zip(rows, pixels)
            ]
        except (ValidationError, ValueError) as exc:
            data["correction"] = str(exc)[:180]
    return []


def attach(
    model, folder, image, snapshot, rid, instruction, commands, *, graph_first=False
):
    groups = defaultdict(list)
    for command in stable_placements(commands) if graph_first else commands:
        p = command["parameters"]
        if command["skill_name"] == "PickAndPlace":
            source, goal = p["PickUp"], p["PlaceOn"]
        elif command["skill_name"] == "PlaceOn":
            source, goal = p["source"], p
        else:
            continue
        if goal.get("placement_mode") == "visual":
            groups[goal.get("group_id", command["command_id"])].append((source, goal))
    points = []
    for n, group in enumerate(groups.values()):
        members = [
            dict(
                item_id=source["entity_id"],
                support_id=dest["entity_id"],
                description=dest["description"],
                **(
                    {"reference_id": dest["reference_id"]}
                    if "reference_id" in dest
                    else {}
                ),
            )
            for source, dest in group
        ]
        if any(not m["item_id"] or not m["support_id"] for m in members):
            continue
        try:
            selected = suggest(
                model,
                folder,
                image,
                snapshot,
                rid,
                instruction,
                members,
                "placement-" + str(n + 1),
            )
        except WorldError:
            continue
        by_id = {s["entity_id"]: d for s, d in group}
        for point in selected:
            by_id[point["item_id"]].update(needs_placement=False, placement_2d=point)
        points.extend(selected)
    if points:
        write(folder / "placement_order.json", points)
        mark(image, visible(snapshot, rid), points).save(folder / "placements.png")


def current_layout(model, folder, frame, snapshot, rid, instruction, arms):
    """Use one member-and-point proposal on fresh, unambiguous inventory only."""
    from ..semantic_planning.points import PointPlanner
    from ..v4.layout import direct_layout

    robot = snapshot["robots"][rid]
    objects = visible(snapshot, rid)
    hands = robot["hands"]
    if not objects or robot.get("pending") or any(hands.values()):
        return None
    obs = dict(frame.meta, objects=objects)
    planner = PointPlanner(model, folder, frame, obs, mark(frame.image, objects))
    choice = direct_layout(planner, instruction, [], arms, hands)
    if not isinstance(choice, tuple):
        # Invisible supports and mixed tasks still have a semantic handoff path.
        return None
    proposal, points = choice
    for step in proposal["skills"]:
        for key in ("item", "target"):
            oid = step[key]
            step[key] = {
                "name": planner.table[oid]["label"],
                "selection": "specific",
                "entity_id": oid,
            }
    return proposal, points


def attach_layout(folder, frame, commands, points):
    """Join validated points to the compiled, ordered stable IDs."""
    if len(points) != len(commands):
        raise WorldError("layout_command_mismatch")
    numbered = []
    for command, point in zip(commands, points, strict=True):
        p = command["parameters"]
        if (
            command["skill_name"] != "PickAndPlace"
            or p["PickUp"]["entity_id"] != point["item_id"]
        ):
            raise WorldError("layout_command_mismatch")
        goal = p["PlaceOn"]
        evidence = dict(
            frame.meta,
            coordinate_system="image_normalized_1000",
            item_id=point["item_id"],
            support_id=goal["entity_id"],
            point_xy=point["point_xy"],
            pixel_xy=point["pixel_xy"],
        )
        goal.update(needs_placement=False, placement_2d=evidence)
        numbered.append(evidence)
    write(folder / "placement_order.json", numbered)
    mark(frame.image, [], numbered).save(folder / "placements.png")
