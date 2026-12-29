"""Inventory and conservative incremental refresh, independent of the instruction.

Only a fresh RGB frame may renew pixel evidence. No access to a Scene or OLS.
"""

from __future__ import annotations

import hashlib
from uuid import uuid4

from PIL import Image, ImageChops, ImageStat

from ..semantic_context import VISUAL
from ..v4.vision import BOX, NUMBER, TEXT, _observation_view, array, ask, obj, px, write

PROMPT = """盘点当前相机工作区域，只依据照片。逐一记录可见的操作物、参照物、容器、独立机构、桌面和其他可用承载面。
不同实例分开，ref 用正整数编号，label 为中文常用名，kind 为英文单数小写名，color 为英文主色或 unknown。
kind 写主体的稳定基础类名，不附加颜色、材质、玩具属性、开合或其他暂时状态。颜色单列，其他清晰属性可放入 attributes。
开合前后保持同一主体粒度，保留整体框，不将局部面板、门或内部物品代替整体。具体类别看不清时用可确认的上位类，不猜细类。
排除机器人自身、背景杂物、看不到或不能确认的物体。不要把墙面、背景纹理当作收纳物。机构不单独列出把手。
bbox_2d 为 [xmin,ymin,xmax,ymax]，左上原点，向右向下归一化到 0..1000。只在能判断时为可开合机构提供 open_state。
承载物可标 support，多个固定承载面用 multiple_surfaces，多个固定格用 compartments，普通表面用 surface。
若某物明显在另一可见对象上或内部，给出 location.relation 及承载物的 target_local_id（对应另一行 ref）。不确定时省略。"""
ROW = obj(
    {
        "ref": NUMBER,
        "label": TEXT,
        "kind": TEXT,
        "color": TEXT,
        "bbox_2d": BOX,
        "attributes": obj({"material": TEXT, "is_toy": {"type": "boolean"}}),
        "open_state": {"enum": ["open", "closed", "unknown"]},
        "support": {
            "enum": ["surface", "multiple_surfaces", "compartments", "unknown"]
        },
        "location": obj(
            {"relation": {"enum": ["on", "inside"]}, "target_local_id": NUMBER},
            "relation",
            "target_local_id",
        ),
    },
    "ref",
    "kind",
    "label",
    "bbox_2d",
)
SCHEMA = obj({"objects": array(ROW, maxItems=128)}, "objects")


def detect(model, folder, image, local=False):
    prompt = PROMPT
    if local:
        prompt += "\n这是局部裁剪。坐标相对于本裁剪，只记录主体完整可见的实例。"
    raw = ask(
        model,
        folder,
        "inventory_local" if local else "inventory",
        prompt,
        {},
        [_observation_view(image) if VISUAL.get() is not None else image],
        SCHEMA,
    )
    rows = raw["objects"]
    ids = {r["ref"] for r in rows}
    if len(ids) != len(rows):
        raise ValueError("duplicate_detection")
    for r in rows:
        x, y, u, v = r["bbox_2d"]
        if x >= u or y >= v:
            raise ValueError("invalid_detection")
        link = r.get("location", {}).get("target_local_id")
        if link == r["ref"] or link not in ids:
            r.pop("location", None)
    return rows


def visible(snapshot, robot_id, *, for_hand_binding=False):
    robot = snapshot["robots"].get(robot_id, {})
    current = robot.get("observation_id")
    rows = []
    for e in snapshot["entities"]:
        obs = e.get("last_observation") or {}
        if (
            current
            and e["entity_id"] in robot.get("visible_ids", [])
            and obs.get("observation_id") == current
            and obs.get("robot_id") == robot_id
            and (
                e["state"] == "confirmed"
                or (for_hand_binding and e["state"] == "unverified")
            )
            and obs.get("bbox_2d")
        ):
            rows.append(
                dict(
                    id=e["entity_id"],
                    local_id=obs["local_id"],
                    kind=e["kind"],
                    label=e["label"],
                    bbox_2d=obs["bbox_2d"],
                    **{
                        k: v
                        for k, v in {
                            "color": None
                            if e.get("color_conflict")
                            else e.get("color") or e.get("attributes", {}).get("color"),
                            "open_state": e.get("open_state"),
                            "support": e.get("support")
                            or e.get("attributes", {}).get("support"),
                        }.items()
                        if v
                    },
                )
            )
    return rows


def saved_image(root, world_id, ref):
    # External references are opaque, never resolve caller supplied paths.
    if (
        not isinstance(ref, str)
        or len(ref) != 64
        or not all(c in "0123456789abcdef" for c in ref)
    ):
        return None
    path = root / hashlib.sha256(world_id.encode()).hexdigest() / ref
    if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == ref:
        with Image.open(path) as image:
            return image.convert("RGB")


def keep_rgb(root, world_id, rgb):
    digest = hashlib.sha256(rgb).hexdigest()
    folder = root / hashlib.sha256(world_id.encode()).hexdigest()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / digest
    if not path.exists():
        tmp = folder / uuid4().hex
        tmp.write_bytes(rgb)
        tmp.replace(path)
    return digest


def _intersects(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _region(before, image, objects):
    if before is None or before.size != image.size:
        return "global", None
    delta = ImageChops.difference(before, image)
    if (
        all(hi <= 8 for _, hi in delta.getextrema())
        and max(ImageStat.Stat(delta).mean) <= 1
    ):
        return "reuse", None
    bands = delta.split()
    mask = ImageChops.lighter(bands[0], ImageChops.lighter(*bands[1:]))
    bounds = mask.point(lambda val: 255 if val > 24 else 0).getbbox()
    if not bounds:
        return "global", None
    w, h = image.size
    rect = [
        max(0, int(bounds[i] * 1000 / (w, h)[i % 2]) - 45)
        if i < 2
        else min(1000, int(bounds[i] * 1000 / (w, h)[i % 2]) + 46)
        for i in range(4)
    ]
    # Grow to include every touched object. A large stationary supporting plane
    # enclosing the entire change may be retained, never used to identify a mover.
    dirty = set()
    while True:
        n = len(dirty)
        for row in objects:
            box = row["bbox_2d"]
            if row["id"] in dirty or not _intersects(rect, box):
                continue
            if row.get("support") == "surface" and all(
                box[i] <= rect[i] and box[i + 2] >= rect[i + 2] for i in (0, 1)
            ):
                continue
            dirty.add(row["id"])
            rect = [
                max(0, min(rect[i], box[i] - 10))
                if i < 2
                else min(1000, max(rect[i], box[i] + 10))
                for i in range(4)
            ]
        if n == len(dirty):
            break
    if (rect[2] - rect[0]) * (rect[3] - rect[1]) > 380000 or min(w, h) < 40:
        return "global", None
    return "local", (rect, dirty)


def inventory(model, folder, frame, snapshot, robot_id, root):
    robot = snapshot["robots"].get(robot_id, {})
    rows = visible(snapshot, robot_id)
    prior = None
    if (
        robot.get("camera_id") == frame.meta["camera_id"]
        and robot.get("observation_id")
        and (
            not robot.get("pending")
            or robot.get("image_ref") == frame.meta["image_sha256"]
        )
        and len(rows) == len(robot.get("visible_ids", []))
    ):
        prior = saved_image(root, snapshot["world_id"], robot.get("image_ref"))
    image = frame.image
    route, detail = _region(prior, image, rows)
    out = []
    if route == "global":
        found = detect(model, folder, image)
    else:
        found = []
        dirty = set()
        if route == "local":
            rect, dirty = detail
            crop = px(rect[:2], image.size) + px(rect[2:], image.size)
            found = detect(model, folder, image.crop(crop), True)
            for row in found:
                row["bbox_2d"] = [
                    round(
                        (crop[i % 2] + v * (crop[i % 2 + 2] - crop[i % 2]) / 1000)
                        * 1000
                        / image.size[i % 2]
                    )
                    for i, v in enumerate(row["bbox_2d"])
                ]
        for r in rows:
            if r["id"] not in dirty:
                copied = {k: v for k, v in r.items() if k not in ("id", "local_id")}
                out.append(
                    dict(
                        copied,
                        entity_id=r["id"],
                        local_id=r["local_id"] if route == "reuse" else len(out) + 1,
                    )
                )
    mapping = {r["ref"]: i for i, r in enumerate(found, len(out) + 1)}
    for row in found:
        local = mapping[row.pop("ref")]
        if "location" in row:
            row["location"]["target_local_id"] = mapping[
                row["location"]["target_local_id"]
            ]
        out.append(dict(row, local_id=local))
    body = {
        "observation_id": frame.meta["observation_id"],
        "camera_id": frame.meta["camera_id"],
        "image_ref": keep_rgb(root, snapshot["world_id"], frame.rgb),
        "image_size": list(image.size),
        "objects": out,
        "reuse": route == "reuse",
    }
    write(folder / "inventory.json", {"route": route, "changes": body})
    return route, body
