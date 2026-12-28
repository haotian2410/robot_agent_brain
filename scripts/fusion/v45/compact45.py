"""One reversible symbol per observed object, never a preferred ID or asset-specific rule."""

import json

from robot_agent_brain.v4.light import FALLBACK
from robot_agent_brain.v4.vision import NUMBER, TEXT, obj

DIRECTIONS = {
    "里面": "inside",
    "上面": "on",
    "左边": "left",
    "右边": "right",
    "前面": "front",
    "后面": "behind",
    "旁边": "near",
}


def labels(objects):
    return {
        str(o["label"])
        + (
            "#" + str(o["id"])
            if sum(r["label"] == o["label"] for r in objects) > 1
            else ""
        ): o["id"]
        for o in objects
    }


def compact(body, task, text, objects, arms, v):
    # Open and close cannot target a table. Narrow the choices using device facts alone.
    candidates = [
        o
        for o in objects
        if task not in ("Open", "Close") or o.get("open_state") or "open" in o
    ]
    if not candidates:
        candidates = objects
    symbolic = v in ("P3", "P4")
    opts = (
        [
            token
            for token, ident in labels(objects).items()
            if any(ident == c["id"] for c in candidates)
        ]
        if symbolic
        else [o["id"] for o in candidates]
    )
    objref = {"enum": opts}
    en = not any("\u4e00" <= c <= "\u9fff" for c in text)
    table = []
    for o, tok in zip(candidates, opts):
        a, b, c, d = o.get("bbox_2d", [0, 0, 0, 0])
        facts = " ".join(
            str(o[k])
            for k in ["color", "support", "open_state", "open", "layer"]
            if k in o
        )
        table.append(
            f"{tok} {o['kind']} {o['label']} {facts} ({(a + c) // 2},{(b + d) // 2})"
        )
    key = (
        "s" if v == "P1" else "target_id" if task in ["Open", "Close"] else "source_id"
    )
    forms = []
    for mode in ["relation", "visual"] if task == "PickAndPlace" else [None]:
        f = {key: objref}
        if mode:
            f["d" if v == "P1" else "destination_id"] = objref
            fields = {
                "r" if v == "P1" else "relation": {
                    "enum": list(DIRECTIONS)
                    if symbolic and not en
                    else list(DIRECTIONS.values())
                },
                "m" if v == "P1" else "placement_mode": {"const": mode},
            }
            if v in ("P2", "P3", "P4"):
                direction = fields["relation"]["enum"]
                fields = {
                    "relation": {
                        "enum": direction
                        if mode == "relation"
                        else ["visual_on", "visual_inside"]
                    }
                }
            if mode == "visual":
                fields["desc" if v == "P1" else "placement_description"] = TEXT
            if v == "P4":
                inner = obj(fields, *fields)
                if mode == "visual":
                    inner["properties"]["layer"] = NUMBER
                f["placement"] = inner
            else:
                f.update(fields)
        if arms == 2:
            f["arm"] = {"enum": ["arm1", "arm2"]}
        spec = obj(f, *f)
        if (mode == "visual" and v != "P4") or task in ["Open", "Close"]:
            spec["properties"]["layer"] = NUMBER
        forms.append(spec)
    body["response_format"]["json_schema"]["schema"] = {"anyOf": [*forms, FALLBACK]}
    cue = "为独立单步动作选择参数。用对象表填写 JSON。不要改变动作。无法匹配才输出 fallback。"
    if task == "PickAndPlace":
        if v == "P1":
            cue += " s=源物品ID，d=目的地ID，r是放下后的方向，m默认relation。只有需要局部选点时用visual。"
        else:
            cue += " source_id是被抓取的东西，destination_id是保持静止的目的地。relation只表示最终的放置关系。"
        cue += " 进/里=in=inside，表面=上=on，左边=left，右边=right，前面=front，后面=behind，旁边=near。"
        if symbolic and not en:
            cue += " 关系用中文。"
        if v != "P1":
            cue += " 只有多层、分格、指定区域、角落等特殊位置用visual_on或visual_inside，并保留详细描述。普通方向不加visual前缀。"
        if v in ("P3", "P4"):
            cue += " 物体由描述和位置选定。手臂不改变物体的最终方向。"
        if v == "P4":
            cue += " 若把X放在Y左侧，source为X，destination为Y，位置是左边。若把Y放入X中，source为Y，destination为X，位置是里面。"
    elif task != "PickUp":
        cue += " 按照名称选择要操作的机构。未明确层号时忽略layer。明确指定层号才填layer，最上层取1。"
    else:
        cue += " 按名称和修饰语选择要拿起的物品。"
    if arms == 2:
        cue += " arm1=左手，arm2=右手。"
    body["messages"] = [
        {"role": "system", "content": cue},
        {"role": "user", "content": task + "\n" + "\n".join(table) + "\n" + text},
    ]
    if v in ("P3", "P4"):
        # Single-shot demonstration of a complete, symmetric transfer. Not part of the dataset.
        examples = []
        if task == "PickAndPlace":
            for source, ref, link, relation in [
                ("书签", "纸袋", "里", "里面"),
                ("纸袋", "书签", "后面", "后面"),
            ]:
                left = {"source_id": source, "destination_id": ref}
                if arms == 2:
                    left["arm"] = "arm1" if relation == "里面" else "arm2"
                loc = {"relation": DIRECTIONS[relation] if en else relation}
                if v == "P4":
                    left["placement"] = loc
                else:
                    left.update(loc)
                req = (
                    ("用左手" if relation == "里面" else "用右手") if arms == 2 else ""
                )
                examples.extend(
                    [
                        {
                            "role": "user",
                            "content": task
                            + "\n书签 bookmark\n纸袋 pouch\n"
                            + req
                            + "把"
                            + source
                            + "放在"
                            + ref
                            + link,
                        },
                        {
                            "role": "assistant",
                            "content": json.dumps(left, ensure_ascii=False),
                        },
                    ]
                )
            ex = {"source_id": "纸袋", "destination_id": "书桌"}
            if arms == 2:
                ex["arm"] = "arm1"
            reg = {"relation": "visual_on", "placement_description": "桌面边沿"}
            if v == "P4":
                ex["placement"] = reg
            else:
                ex.update(reg)
            examples.extend(
                [
                    {
                        "role": "user",
                        "content": task + "\n书桌 desk\n纸袋 pouch\n把纸袋搁在书桌边沿",
                    },
                    {
                        "role": "assistant",
                        "content": json.dumps(ex, ensure_ascii=False),
                    },
                ]
            )
        elif task == "PickUp":
            ex = {"source_id": "书签"}
            if arms == 2:
                ex["arm"] = "arm1"
            examples = [
                {
                    "role": "user",
                    "content": task + "\n桌子 table\n书签 bookmark\n书签拿起来",
                },
                {"role": "assistant", "content": json.dumps(ex, ensure_ascii=False)},
            ]
        elif task in ("Open", "Close"):
            token = "书柜"
            a = {"target_id": token}
            if arms == 2:
                a["arm"] = "arm1"
            examples = [
                {
                    "role": "user",
                    "content": task
                    + "\n书柜 bookcase\n"
                    + ("打开" if task == "Open" else "关上")
                    + "书柜",
                },
                {"role": "assistant", "content": json.dumps(a, ensure_ascii=False)},
            ]
        body["messages"][1:1] = examples
    return body


def canonical(p, objects):
    refs = labels(objects)
    for k in ("s", "d"):
        if isinstance(p.get(k), str):
            p[k] = refs[p[k]]
    if "r" in p:
        if "m" not in p:
            p["m"] = "visual" if p["r"].startswith("visual_") else "relation"
        p["r"] = DIRECTIONS.get(p["r"], p["r"]).removeprefix("visual_")
    return p
