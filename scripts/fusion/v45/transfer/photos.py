"""Second round inventory. One task-agnostic RGB call per distinct frame, no task or label inputs."""

from __future__ import annotations

import base64
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from uuid import uuid4

import httpx
from graph_vlm import ROW, read_photo, rgb_bytes
from jsonschema import Draft202012Validator, ValidationError
from shared45 import digest, freeze, read, rows, save

from robot_agent_brain.models.fusion_router import _unique_fields
from robot_agent_brain.v4.vision import TEXT, array, mark, obj
from transfer.paths import OUT

ROOT = OUT / "round2/frames"
PROMPT = """给机器人做一次全局实物盘点，返回紧凑单行 JSON，不做任务规划。
直接从图中找可搬动用品、可操作机构、容器与可用工作面。扫过全图，逐件列一次，同类物体分别列，图中没有更多可见物品就立即收尾。跳过机械臂及工具末端、背景、阴影、反射、纹理和零件特写。
物名只写常用名词，不能加颜色、方位、数字。label 为通用中文名，kind 为对应的英文单数。aliases 为常见简称、同义称呼或简短物名，不超过三项，不确定就填空数组。含义不能跨类别。颜色单独写在 color，用英文或 unknown。按用品本身或仿真玩具造型识别。框 bbox_2d 是可见物体紧框，左上角原点，x 向右 y 向下，四数 [左,上,右,下] 归一化到 0..1000。
记得标出物体所在的可见工作台面。仅承载面填 support=surface，多个支撑层用 multiple_surfaces，分格用 compartments，其它普通物品省略 support。能操作开关的机构应报告 open_state=open/closed/unknown，只标主体，清晰独立的层或门可以分开，敞口容器省略状态。
严格单行，小心检查遮挡、重复和边界。不要列出环境及光影。"""
props = deepcopy(ROW["properties"])
NEW = obj(
    {k: props[k] for k in ("label", "kind", "color", "bbox_2d")}
    | {"aliases": array(TEXT, maxItems=3)}
    | {k: props[k] for k in ("open_state", "support", "surfaces")},
    "label",
    "kind",
    "color",
    "bbox_2d",
    "aliases",
)
SCHEMA = obj({"objects": array(NEW, maxItems=38)}, "objects")


def observe(path, folder, local=False, with_meta=False):
    image, sha = read_photo(path)
    folder = Path(folder)
    payload = {
        "model": "v45-27b",
        "temperature": 0,
        "seed": 42,
        "stream": False,
        "max_tokens": 3072,
        "chat_template_kwargs": {"enable_thinking": False},
        "messages": [
            {
                "role": "system",
                "content": PROMPT + ("当前为局部裁剪，只列完整物品。" if local else ""),
            },
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": '只列实体和工作面，勿重复。以单行 {"objects":[{ 开头。',
                    }
                ],
            },
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "inventory", "schema": SCHEMA, "strict": True},
        },
    }
    signature = digest([payload, sha, local])
    p = folder / "observation.json"
    if p.exists():
        obs = read(p)
        if obs["signature"] != signature:
            raise ValueError("observation_signature_mismatch")
        return obs if with_meta else obs["objects"]
    freeze(
        folder / "request.json",
        {
            "signature": signature,
            "image_sha256": sha,
            "path": str(path),
            "body": payload,
        },
    )
    body = deepcopy(payload)
    body["messages"][-1]["content"].append(
        {
            "type": "image_url",
            "image_url": {
                "url": "data:image/png;base64,"
                + base64.b64encode(rgb_bytes(image)).decode()
            },
        }
    )
    start = time.perf_counter()
    for num in range(2):
        rp = folder / f"call-{num}.json"
        try:
            if rp.exists():
                data = read(rp)
            else:
                a = time.perf_counter()
                with httpx.Client(trust_env=False, timeout=220) as client:
                    answer = (
                        client.post(
                            "http://127.0.0.1:8157/v1/chat/completions", json=body
                        )
                        .raise_for_status()
                        .json()
                    )
                data = {"ms": (time.perf_counter() - a) * 1000, "response": answer}
                save(rp, data)
            reply = data["response"]
            if reply["model"] != "v45-27b":
                raise ValueError("invalid_model")
            ch = reply["choices"][0]
            if ch["finish_reason"] != "stop":
                raise ValueError("incomplete_output")
            val = json.loads(ch["message"]["content"], object_pairs_hook=_unique_fields)
            Draft202012Validator(SCHEMA).validate(val)
            items = []
            for i, o in enumerate(val["objects"], 1):
                for b in [o] + o.get("surfaces", []):
                    x, y, u, v = b["bbox_2d"]
                    if x >= u or y >= v:
                        raise ValueError("invalid_box")
                items.append(
                    o
                    | {
                        "kind": o["kind"].strip().lower(),
                        "color": o["color"].strip().lower(),
                        "id": i,
                    }
                )
            record = {
                "version": "rgb-nouns-v2",
                "signature": signature,
                "image_sha256": sha,
                "image_size": list(image.size),
                "local": local,
                "observation_id": uuid4().hex,
                "camera_id": "replay-rgb",
                "objects": items,
                "attempts": num + 1,
                "usage": reply.get("usage"),
                "latency_ms": (time.perf_counter() - start) * 1000,
            }
            mark(image, items).save(folder / "numbered.png")
            save(p, record)
            return record if with_meta else items
        except (ValueError, KeyError, IndexError, ValidationError) as e:
            save(folder / f"failure-{num}.json", {"reason": str(e)[:360]})
            if num:
                raise
            body["messages"][1]["content"][0]["text"] = (
                "上次结构错误。仅列可见、互不重复的实例，确保框合法，单行输出。"
            )
            save(folder / "retry.json", body["messages"][1]["content"][0])
    raise RuntimeError("no_valid_frame")


def select_frames(split):
    return {
        digest(Path(ev["image"]).read_bytes()): ev["image"]
        for c in rows(split)
        for m, ev in c["modes"].items()
        if m in ("sim_vision", "real") and ev.get("image")
    }


def batch(which):
    test = select_frames("eval") | select_frames("negative")
    frames = (
        {k: v for k, v in select_frames("dev").items() if k not in test}
        if which == "dev"
        else test
    )
    freeze(ROOT.parent / (which + "-frames.json"), frames)

    def capture(pair):
        sha, path = pair
        try:
            record = observe(path, ROOT / sha, with_meta=True)
            print(
                sha[:10],
                len(record["objects"]),
                round(record["latency_ms"]),
                record["attempts"],
                flush=True,
            )
            return True
        except (
            ValueError,
            ValidationError,
            KeyError,
            IndexError,
            httpx.HTTPError,
        ) as exc:
            print("blocked", sha, repr(exc)[:160], flush=True)
            return False

    with ThreadPoolExecutor(2) as pool:
        counts = list(pool.map(capture, frames.items()))
    if not all(counts):
        raise RuntimeError("inventory failures recorded")


if __name__ == "__main__":
    batch(sys.argv[1])
