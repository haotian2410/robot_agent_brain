"""Optional hints for a human/controller review. Never turn a point into an ID."""

import base64
import json
import math
from time import perf_counter

import httpx
from graph_vlm import rgb_bytes

from robot_agent_brain.models.fusion_router import _unique_fields
from robot_agent_brain.v4.vision import obj

SYSTEM = """你在给控制端提供候选二维点，不负责执行。输入是一张当前照片和一条任务。只回答 requested 列出的字段。
source_xy 是抓取物或操作物本身的可见中心，reference_xy 是接收或参照物本身的可见中心，placement_xy 是符合指令的预计最终放置点。三个位置严格分开。
遵守原句的颜色、方位、层次和空间关系。若是相邻放置，在参照物旁的支撑面找空位。能看见但难以框准时可直接估计一个点。物体可能根本没出现在图中，看不到、多个候选无法区分或无法定位时该字段填 null，不要因为句中提到了就猜一个点。
位置写为 [x,y]，原图左上为 [0,0]，右下为 [1000,1000]，整数。仅返回 JSON。"""
XY = {
    "anyOf": [
        {
            "type": "array",
            "minItems": 2,
            "maxItems": 2,
            "items": {"type": "integer", "minimum": 0, "maximum": 1000},
        },
        {"type": "null"},
    ]
}


def point(xy, size, source):
    if (
        not isinstance(xy, (tuple, list))
        or len(xy) != 2
        or not all(
            type(x) in (int, float) and 0 <= x <= 1000 and math.isfinite(x) for x in xy
        )
    ):
        return None
    return {
        "point_xy": list(xy),
        "pixel_xy": [round(x * (n - 1) / 1000) for x, n in zip(xy, size, strict=True)],
        "coordinate_system": "image_normalized_1000",
        "source": source,
    }


def center_point(row, size):
    b = row.get("bbox_2d")
    if (
        not isinstance(b, list)
        or len(b) != 4
        or not all(type(x) in (int, float) and 0 <= x <= 1000 for x in b)
    ):
        return None
    if b[0] >= b[2] or b[1] >= b[3]:
        return None
    return point(
        [round((b[i] + b[i + 2]) / 2) for i in range(2)], size, "detected_center"
    )


ACCESS_CHECK = """
如果 requested 包含 access_state，另判断接收目标 d 的当前开口状态。仅按照片中的可见开口和内腔判断，严格遵守指定位置、层级等限制。
open 表示符合要求的目标可见、已经打开，可以直接放入。closed 表示遮挡内部的门或面板已关闭，需要先打开。无法看清、找不到对应目标或无法确认状态时用 unknown。
用户期待它打开、识别出了目标、或能给出建议点，都不构成开口证据。不能用桌上其他物体代替接收目标。"""


def estimate(call, image, description, roles, requested, *, verify_access=False):
    """A single call covers all missing roles plus an optional release point."""
    if not requested and not verify_access:
        return {}, {"requested": [], "ms": 0}
    started = perf_counter()
    fields = {key: XY for key in requested}
    if verify_access:
        fields["access_state"] = {
            "type": "string",
            "enum": ["open", "closed", "unknown"],
        }
    info = {"requested": list(fields)}
    hints = {}
    spec = obj(fields, *fields)
    context = {"instruction": description, "roles": roles, "requested": list(fields)}
    content = [
        {"type": "text", "text": json.dumps(context, ensure_ascii=False)},
        {
            "type": "image_url",
            "image_url": {
                "url": "data:image/png;base64,"
                + base64.b64encode(rgb_bytes(image)).decode()
            },
        },
    ]
    payload = {
        "model": "v45-27b",
        "temperature": 0,
        "seed": 42,
        "max_tokens": 135,
        "stream": False,
        "chat_template_kwargs": {"enable_thinking": False},
        "messages": [
            {
                "role": "system",
                "content": SYSTEM + (ACCESS_CHECK if verify_access else ""),
            },
            {"role": "user", "content": content},
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "review_points", "schema": spec, "strict": True},
        },
    }
    try:
        reply = call(payload)
        info["usage"] = reply.get("usage")
        info["raw"] = reply["choices"][0]["message"]["content"]
        response = json.loads(info["raw"], object_pairs_hook=_unique_fields)
        if not isinstance(response, dict) or set(response) != set(fields):
            raise ValueError("point_response_fields")
        if verify_access:
            state = response["access_state"]
            if state not in ("open", "closed", "unknown"):
                raise ValueError("invalid_access_state")
            info["access_state"] = state
        for key in requested:
            if response[key] is None:
                continue
            p = point(response[key], image.size, "vlm_estimate")
            if p is not None:
                hints[key] = p
            else:
                info.setdefault("invalid_fields", []).append(key)
    except (
        ValueError,
        TypeError,
        AttributeError,
        KeyError,
        IndexError,
        OverflowError,
        OSError,
        httpx.HTTPError,
    ) as e:
        # Do not discard a valid task or a sibling's ID when the point service fails.
        info["error"] = type(e).__name__
    info["ms"] = round((perf_counter() - started) * 1000, 2)
    return hints, info
