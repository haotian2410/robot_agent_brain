"""V4.5, text- and simulator-blind inventory of one RGB image.

No task string, scene objects, projection boxes, stable IDs or previous observations
are inputs.  A directory is one experiment artifact, not a live world-state cache.
"""

from __future__ import annotations

import base64
import fcntl
import hashlib
import json
import os
import time
from io import BytesIO
from pathlib import Path
from uuid import uuid4

import httpx
from jsonschema import Draft202012Validator
from PIL import Image, ImageOps

from robot_agent_brain.v4.vision import BOX, NUMBER, TEXT, array, mark, obj

PROMPT = """你在盘点机器人工作区域。只检查这张 RGB 照片，按物体实例输出 JSON。先看完整工作面，再从左到右检查容易遗漏的角落、同类物体、开口和遮挡。不要规划操作。
记录可见的每个可操作物品、静止参照物、收纳目标和可见桌面等承载面，每个实例只列一次。跳过机械臂、夹爪、远处背景杂物和看不到的内容。label 写中文常用名，kind 写英文小写单数名称，复合词用下划线。color 写英文主色名或 unknown。分开编号同类实例，位置差别可体现在 label 里。
bbox_2d 为紧贴可见物体的 [xmin,ymin,xmax,ymax]，以整张输入图像左上角为原点，向右、向下分别归一化到 0..1000，不能用原图像素。坐标要覆盖可见主体。
能开合的机构才给出 open_state，开口可用为 open，已关为 closed，不确定为 unknown；可区分的各层抽屉单独记录，柜子与门合并，不单独记录把手等零件。普通敞口容器不填开合。
可用承载面给 support=surface，多层结构给 multiple_surfaces，多个独立格位给 compartments。能看清局部承载范围时可列 surfaces，各区域框不能用整个外框代替。只返回照片可证实的信息，无法识别时返回空数组。"""
ROW = obj(
    {
        "label": TEXT,
        "kind": TEXT,
        "color": TEXT,
        "bbox_2d": BOX,
        "open_state": {"enum": ["open", "closed", "unknown"]},
        "support": {
            "enum": ["surface", "multiple_surfaces", "compartments", "unknown"]
        },
        "surfaces": array(obj({"layer": NUMBER, "bbox_2d": BOX}, "bbox_2d")),
    },
    "label",
    "kind",
    "color",
    "bbox_2d",
)
SCHEMA = obj({"objects": array(ROW)}, "objects")
VERSION = "rgb-inventory-1"


def write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix("." + uuid4().hex + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2))
    tmp.replace(path)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def read_photo(path):
    raw = Path(path).read_bytes()
    with Image.open(BytesIO(raw)) as image:
        image = ImageOps.exif_transpose(image).convert("RGB")
        image.info.clear()
    return image, sha(raw)


def rgb_bytes(image):
    f = BytesIO()
    image.save(f, "PNG")
    return f.getvalue()


def observe(
    path,
    folder,
    *,
    url=None,
    model=None,
    timeout=240,
    camera_id=None,
    local=False,
    with_meta=False,
):
    """Return frame-local objects. with_meta=True includes original measured latency.
    Reuse only if the caller explicitly uses the same evidence directory and fingerprint.
    """
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / ".lock").open("a") as guard:
        fcntl.flock(guard, fcntl.LOCK_EX)
        return _observe(path, folder, url, model, timeout, camera_id, local, with_meta)


def _observe(path, folder, url, model, timeout, camera_id, local, with_meta):
    url = url or os.getenv("V45_VLM_URL", "http://127.0.0.1:8157/v1/chat/completions")
    model = model or os.getenv("V45_VLM_MODEL", "v45-27b")
    image, digest = read_photo(path)
    prompt = PROMPT + (
        "\n输入为局部裁剪，坐标相对于裁剪图。只列出主体完整可见的实例。"
        if local
        else ""
    )
    payload = {
        "model": model,
        "temperature": 0,
        "seed": 42,
        "stream": False,
        "max_tokens": 3072,
        "chat_template_kwargs": {"enable_thinking": False},
        "messages": [
            {"role": "system", "content": prompt},
            {"role": "user", "content": [{"type": "text", "text": "盘点图中实例。"}]},
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "inventory", "schema": SCHEMA, "strict": True},
        },
    }
    signature = sha(
        json.dumps([VERSION, camera_id, digest, payload], sort_keys=True).encode()
    )
    out = folder / "observation.json"
    if out.exists():
        obs = json.loads(out.read_text())
        if obs["signature"] != signature:
            raise ValueError("inventory_evidence_mismatch")
        if not (folder / "numbered.png").exists():
            mark(image, obs["objects"]).save(folder / "numbered.png")
        return dict(obs, replay=True) if with_meta else obs["objects"]
    existing = folder / "request.json"
    if existing.exists() and json.loads(existing.read_text())["signature"] != signature:
        raise ValueError("inventory_request_mismatch")
    meta = {
        "version": VERSION,
        "signature": signature,
        "camera_id": camera_id,
        "image_sha256": digest,
        "image_size": list(image.size),
        "local": local,
        "model": model,
    }
    write(existing, dict(meta, path=str(Path(path).resolve()), payload=payload))
    image_url = "data:image/png;base64," + base64.b64encode(rgb_bytes(image)).decode()
    payload["messages"][-1]["content"].append(
        {"type": "image_url", "image_url": {"url": image_url}}
    )
    previous = len(list(folder.glob("failure-*.json")))
    start = time.perf_counter()
    response = None
    try:
        with httpx.Client(timeout=timeout, trust_env=False) as client:
            response = client.post(url, json=payload)
        latency = (time.perf_counter() - start) * 1000
        raw = response.raise_for_status().json()
        write(folder / "response.json", raw)
        result = raw["choices"][0]
        if result.get("finish_reason") == "length":
            raise ValueError("inventory_truncated")
        parsed = json.loads(result["message"]["content"])
        Draft202012Validator(SCHEMA).validate(parsed)
        rows = []
        for i, item in enumerate(parsed["objects"], 1):
            for box in [item] + item.get("surfaces", []):
                x, y, r, b = box["bbox_2d"]
                if x >= r or y >= b:
                    raise ValueError("inventory_box_invalid")
            rows.append(
                dict(
                    item,
                    id=i,
                    kind=item["kind"].strip().casefold(),
                    color=item["color"].strip().casefold(),
                )
            )
        obs = dict(
            meta,
            observation_id=uuid4().hex,
            latency_ms=latency,
            usage=raw.get("usage"),
            attempts=previous + 1,
            objects=rows,
        )
        mark(image, rows).save(folder / "numbered.png")
        write(out, obs)
        return dict(obs, replay=False) if with_meta else rows
    except Exception as exc:
        write(
            folder / f"failure-{previous}.json",
            {
                "error": repr(exc),
                "response": None if response is None else response.text,
                "elapsed_ms": (time.perf_counter() - start) * 1000,
            },
        )
        raise
