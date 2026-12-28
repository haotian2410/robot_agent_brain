"""One task-scoped comparison outside SQLite. The graph rechecks every proposed ID."""

from __future__ import annotations

import re
from copy import deepcopy

from jsonschema import ValidationError
from PIL import Image, ImageDraw

from ..semantic_planning.parser import _norm
from ..semantic_planning.visual_names import object_words
from ..session.dialogue_state import DialogueState
from ..v4.vision import NUMBER, array, ask, obj, px, write
from .association import pose_conflict
from .perception import saved_image
from .store import _Graph
from .types import Observation

PROMPT = """核对物理实例。E 编号为历史物体，L 编号为本次观测，白框是待核对主体。
逐个 local_id 仅可在它的候选实体中选择同一物体。结合轮廓、纹理、结构、位置关系、已确认动作。
名称可能不一致，忽略光照和颜色变化。整体与局部不能互代，不能仅凭同类或相近位置作答。
不确定、证据缺失、同类不可区分时 decision=uncertain 且 entity_id=null。同一历史编号最多使用一次。"""
SCHEMA = obj(
    {
        "matches": array(
            obj(
                {
                    "local_id": NUMBER,
                    "entity_id": {"anyOf": [NUMBER, {"type": "null"}]},
                    "decision": {"enum": ["same", "uncertain"]},
                },
                "local_id",
                "entity_id",
                "decision",
            ),
            maxItems=12,
        )
    },
    "matches",
)


def _mentions(text, item):
    for name in object_words(item) | set(item.get("aliases", ())):
        name = _norm(name)
        if not name or (len(name) < 2 and name.isascii()):
            continue
        if name.isascii():
            if re.search(r"(?<![a-z0-9])" + re.escape(name) + r"(?![a-z0-9])", text):
                return True
        elif name in text:
            return True
    return False


def _tile(image, box, tag):
    a, b = px(box[:2], image.size)
    c, d = px(box[2:], image.size)
    if a >= c or b >= d:
        raise ValueError("empty_crop")
    pad = max(8, max(c - a, d - b) // 3)
    x, y = max(0, a - pad), max(0, b - pad)
    patch = image.crop((x, y, min(image.width, c + pad), min(image.height, d + pad)))
    ImageDraw.Draw(patch).rectangle((a - x, b - y, c - x, d - y), outline="white")
    factor = min(216 / patch.width, 196 / patch.height)
    tile = Image.new("RGB", (224, 224), "#181e28")
    tile.paste(
        patch.resize(
            (max(1, round(patch.width * factor)), max(1, round(patch.height * factor)))
        ),
        (4, 24),
    )
    ImageDraw.Draw(tile).text((5, 3), tag, fill="white", font_size=17)
    return tile


def compare(model, folder, image, root, snapshot, rid, changes, instruction, memory=()):
    robot = snapshot["robots"].get(rid, {})
    if not snapshot["entities"] or not instruction:
        return {}
    graph = _Graph(deepcopy(snapshot), rid, 1)
    raw = Observation.model_validate(changes).model_dump(exclude_none=True)
    if raw.get("region_id", robot.get("region_id")) != robot.get("region_id"):
        graph.move(raw["region_id"])
    pending = graph.associate(raw)
    if not pending:
        return {}
    used = set(graph.bindings.values())
    text = _norm(instruction)
    if memory and memory[-1].get("question"):
        text += " " + _norm(memory[-1].get("goal", ""))
    # Use the last structured source of a pronoun only for retrieval.
    # Anaphora never authorizes a binding, nor does it pull in unrelated history.
    focus = set()
    if memory and (
        DialogueState.PRONOUN_SINGULAR.search(text)
        or DialogueState.PRONOUN_PLURAL.search(text)
    ):
        for step in memory[-1].get("steps", ()):
            role = step.get("item") or step.get("target")
            if isinstance(role, dict) and role.get("entity_id"):
                focus.add(role["entity_id"])
        if len(focus) > 1 and not DialogueState.PRONOUN_PLURAL.search(text):
            focus.clear()
    panels = {}
    requests = []
    cache = {}
    for row in pending:
        current = row.get("detection")
        if not current or row.get("reviewed"):
            continue
        choices = [
            graph.entities[e]
            for e in row["candidates"]
            if e not in used
            and not pose_conflict(current, graph.entities[e])
            and graph.entities[e]["state"] != "removed"
            and graph.entities[e]["location"].get("relation") != "held_by"
        ]
        if not choices or not (
            any(e["entity_id"] in focus for e in choices)
            or any(_mentions(text, o) for o in [current, *choices])
        ):
            continue
        if (
            len(requests) >= 12
            or len({*panels, *(o["entity_id"] for o in choices)}) > 12
        ):
            continue  # never hide alternative candidates to fit the context
        targets = []
        tiles = {}
        for entity in choices:
            prev = entity["last_observation"]
            ref = prev.get("image_ref")
            if not ref or prev["robot_id"] != rid:
                break
            if ref not in cache:
                cache[ref] = saved_image(root, snapshot["world_id"], ref)
            prior = cache[ref]
            if prior is None:
                break
            eid = entity["entity_id"]
            if eid not in panels:
                tiles[eid] = _tile(prior, prev["bbox_2d"], f"E{eid}")
            targets.append(
                {
                    "entity_id": eid,
                    "kind": entity["kind"],
                    "label": entity["label"],
                    "location": entity["location"],
                    "source": entity.get("location_source", "unknown"),
                }
            )
        if len(targets) != len(choices):
            continue
        panels.update(tiles)
        requests.append(
            {
                "local_id": row["local_id"],
                "bbox_2d": current["bbox_2d"],
                "kind": current["kind"],
                "label": current["label"],
                "location": current.get("location"),
                "candidates": targets,
            }
        )
    if not panels:
        return {}
    # Show each candidate once. Pair-wise repetition would let the first
    # few detections exhaust the budget for a set of similar objects.
    tiles = list(panels.values()) + [
        _tile(image, row["bbox_2d"], f"L{row['local_id']}") for row in requests
    ]
    columns = min(4, len(tiles))
    grid = Image.new(
        "RGB", (224 * columns, 224 * ((len(tiles) + columns - 1) // columns))
    )
    for i, tile in enumerate(tiles):
        grid.paste(tile, ((i % columns) * 224, (i // columns) * 224))
    grid.save(folder / "identity_review.png")
    options = {
        r["local_id"]: {c["entity_id"] for c in r["candidates"]} for r in requests
    }
    write(folder / "identity_candidates.json", requests)
    uncertain = dict.fromkeys(options)
    try:
        result = ask(
            model,
            folder,
            "vision_identity",
            PROMPT,
            {"comparisons": requests},
            [grid],
            SCHEMA,
        )
        selected = {}
        for pair in result["matches"]:
            local, eid = pair["local_id"], pair["entity_id"]
            if (
                local in selected
                or local not in options
                or (
                    eid is not None
                    and (eid not in options[local] or eid in selected.values())
                )
                or (pair["decision"] == "same") != (eid is not None)
            ):
                raise ValueError("invalid_correspondence")
            selected[local] = eid
        return uncertain | selected
    except (ValueError, ValidationError, RuntimeError, OSError) as exc:
        write(folder / "identity_failure.json", {"reason": type(exc).__name__})
        return uncertain
