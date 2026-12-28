"""Targeted, frame-bound visual verification. No routing, relationship, task or action in the VLM payload."""

from __future__ import annotations

import base64
import fcntl
import json
import time
from pathlib import Path

import httpx
from graph_vlm import read_photo, rgb_bytes
from jsonschema import Draft202012Validator, ValidationError
from shared45 import digest, freeze, read, save
from stanza_slots import Abstain

from grounding.names import dictionary, name_key, normalized
from grounding.regions import MAX_CROPS, crops, panel
from grounding.workspace import ROOT
from robot_agent_brain.models.fusion_router import _unique_fields
from robot_agent_brain.v4.vision import array, obj

SYSTEM = """你在复核物品类别，输入是一种待查物名和若干相互独立的局部照片。各块上方白字是该块编号。按编号逐格查找。只核对每张中心的独立物品，局部遮挡但仍能确定身份的也算，不把边缘、背景或其他物品的一部分认作目标。物名不代表现场一定有该物。
依据外形、结构判断，列出所有符合的照片序号。实物、外形结构能这样称呼的物品、对应造型的玩具和简化模型都可以匹配。只按主体结构判别，不要求有真实纹理。仅颜色相似、只有用途相近、无法从包装看出内容物不能算。不能凭位置或排除法猜。若没找到则 matches 为空。另列出可能为该物却证据不足的序号 unsure。每个匹配给出形象的中文物名 label、英文主色 color。用紧凑单行 JSON。"""
FIELD = {"type": "string", "minLength": 1, "maxLength": 45}
NUMBER = {"type": "integer", "minimum": 1, "maximum": MAX_CROPS}
ROW = obj({"index": NUMBER, "label": FIELD, "color": FIELD}, "index", "label", "color")
SCHEMA = obj(
    {
        "matches": array(ROW, maxItems=MAX_CROPS),
        "unsure": array(NUMBER, maxItems=MAX_CROPS),
    },
    "matches",
    "unsure",
)
CHECK = Draft202012Validator(SCHEMA)
VERSION = digest(
    [
        SYSTEM,
        SCHEMA,
        digest(Path(__file__).with_name("regions.py").read_bytes()),
        digest(Path(__file__).with_name("terms.tsv").read_bytes()),
    ]
)


def validate_result(result, count):
    CHECK.validate(result)
    numbers = [x["index"] for x in result["matches"]] + result["unsure"]
    if any(type(x) is not int or not 1 <= x <= count for x in numbers) or len(
        set(numbers)
    ) != len(numbers):
        raise Abstain("invalid_crop_reference")
    if any(not v[k].strip() for v in result["matches"] for k in ["label", "color"]):
        raise Abstain("blank_local_class")


def request(image, regions, term):
    other = sorted(
        w for w in dictionary()[0].get(term, ()) if not w.isascii() and len(w) > 1
    )
    words = {"noun": term, "names": other, "count": len(regions)}
    content = [
        {"type": "text", "text": json.dumps(words, ensure_ascii=False)},
        {
            "type": "image_url",
            "image_url": {
                "url": "data:image/png;base64,"
                + base64.b64encode(rgb_bytes(panel(image, regions))).decode()
            },
        },
    ]
    return {
        "model": "v45-27b",
        "temperature": 0,
        "seed": 42,
        "max_tokens": 500,
        "stream": False,
        "chat_template_kwargs": {"enable_thinking": False},
        "messages": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": content},
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "roi", "schema": SCHEMA, "strict": True},
        },
    }


def digest_frame(frame):
    return digest(
        [
            VERSION,
            frame.get("source"),
            frame.get("camera_id"),
            frame["observation_id"],
            frame["image_sha256"],
            [[o["id"], o.get("entity_id"), o["bbox_2d"]] for o in frame["objects"]],
        ]
    )


class LocalVerifier:
    def __init__(self, directory, *, call=None):
        self.directory = Path(directory).resolve()
        if not self.directory.is_relative_to(ROOT):
            raise ValueError("outside_isolated_run")
        self.call = call or self.http

    @staticmethod
    def http(payload):
        with httpx.Client(timeout=90, trust_env=False) as client:
            return (
                client.post("http://127.0.0.1:8157/v1/chat/completions", json=payload)
                .raise_for_status()
                .json()
            )

    def verify(self, frame, term, trace):
        if (
            not frame
            or not frame.get("path")
            or not frame.get("observation_id")
            or not frame.get("image_sha256")
        ):
            raise Abstain("local_rgb_unavailable")
        source = frame.get("source")
        if source not in ("sim_vision", "real"):
            raise Abstain("visual_scope_required")
        start = time.perf_counter()
        stamp = digest_frame(frame)
        key = digest([stamp, term])
        folder = self.directory / key
        folder.mkdir(parents=True, exist_ok=True)
        meta = trace["local"] = {
            "key": key,
            "term": term,
            "cache": False,
            "called": False,
        }
        try:
            with (folder / "lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                if digest(Path(frame["path"]).read_bytes()) != frame["image_sha256"]:
                    raise Abstain("stale_rgb")
                output = folder / "verified.json"
                if output.exists():
                    row = read(output)
                    meta["cache"] = True
                else:
                    image, sha = read_photo(frame["path"])
                    if sha != frame["image_sha256"]:
                        raise Abstain("stale_rgb")
                    regions = crops(image, frame["objects"])
                    payload = request(image, regions, term)
                    freeze(
                        folder / "query.json",
                        {
                            "version": VERSION,
                            "frame": stamp,
                            "sha": sha,
                            "term": term,
                            "source": source,
                            "observation_id": frame["observation_id"],
                            "regions": regions,
                            "request_sha": digest(payload),
                        },
                    )
                    send = time.perf_counter()
                    meta["called"] = True
                    raw = self.call(payload)
                    ms = (time.perf_counter() - send) * 1000
                    save(folder / "response.json", {"model_ms": ms, "raw": raw})
                    message = raw["choices"][0]
                    if message.get("finish_reason") != "stop":
                        raise Abstain("local_incomplete")
                    result = json.loads(
                        message["message"]["content"], object_pairs_hook=_unique_fields
                    )
                    validate_result(result, len(regions))
                    if (
                        digest(Path(frame["path"]).read_bytes()) != sha
                        or digest_frame(frame) != stamp
                    ):
                        raise Abstain("image_changed_while_verifying")
                    row = {
                        "key": key,
                        "term": term,
                        "stamp": stamp,
                        "regions": regions,
                        "result": result,
                        "model_ms": ms,
                        "usage": raw.get("usage", {}),
                        "wall_ms": (time.perf_counter() - start) * 1000,
                    }
                    freeze(output, row)
                if (
                    row["stamp"] != stamp
                    or row["key"] != key
                    or row["term"] != term
                    or digest_frame(frame) != stamp
                ):
                    raise Abstain("stale_local_evidence")
                validate_result(row["result"], len(row["regions"]))
                meta.update(
                    inference_ms=row["model_ms"],
                    cold_ms=row["wall_ms"],
                    count=len(row["regions"]),
                    matches=[a["index"] for a in row["result"]["matches"]],
                    unsure=row["result"]["unsure"],
                )
                return row
        except Abstain:
            raise
        except (
            IndexError,
            TypeError,
            OSError,
            ValueError,
            KeyError,
            ValidationError,
            httpx.HTTPError,
        ) as err:
            meta["error"] = type(err).__name__
            save(
                folder / "error.json",
                {"reason": str(err)[:240], "kind": type(err).__name__},
            )
            raise Abstain("local_check_failed") from err
        finally:
            meta["elapsed_ms"] = (time.perf_counter() - start) * 1000


def reconcile(row, objects, words):
    """Preserve all ids. New instances need fresh, nonoverlapping evidence, never recycled ids."""
    result = row["result"]
    if result["unsure"]:
        raise Abstain("uncertain_local_competitor")
    if not result["matches"]:
        raise Abstain("no_local_match")
    additions = []
    confirmed = {}
    current = {x["id"]: x for x in objects}
    start = max(current, default=0) + 1
    for hit in result["matches"]:
        if (
            name_key(hit["label"]) in dictionary()[0]
            and row["term"] in dictionary()[0]
            and name_key(hit["label"]) != row["term"]
        ):
            raise Abstain("conflicting_local_label")
        if not normalized(hit["label"]):
            raise Abstain("absent_local_class")
        region = row["regions"][hit["index"] - 1]
        oid = region["id"]
        if oid is None:
            oid = start + len(additions)
            additions.append(
                {
                    "id": oid,
                    "label": hit["label"],
                    "kind": row["term"],
                    "color": hit["color"].casefold(),
                    "aliases": [],
                    "bbox_2d": region["box"],
                }
            )
        elif oid not in current or current[oid]["bbox_2d"] != region["box"]:
            raise Abstain("candidate_moved")
        confirmed[oid] = tuple(words)
    return confirmed, additions
