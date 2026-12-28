"""Isolated text fillers. No evaluation labels or frame ground truth enter the prompt."""

import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
from compact45 import canonical, compact
from jsonschema import Draft202012Validator, ValidationError
from shared45 import R, digest, read, rows, save

from robot_agent_brain.models.fusion_router import _unique_fields
from robot_agent_brain.v4.catalog import TaskSkillCatalog
from robot_agent_brain.v4.vision import NUMBER, TEXT, obj

FIELDS = {
    "s": "source_id",
    "d": "destination_id",
    "r": "relation",
    "m": "placement_mode",
    "desc": "placement_description",
}
REL = ["inside", "on", "left", "right", "front", "behind", "near"]
P_VERSIONS = ["P1", "P2", "P3", "P4"]
FALLBACK = obj({"status": {"const": "fallback"}}, "status")


def schema(name, arms, version):
    arm = {"enum": ["arm1", "arm2"][:arms]}
    options = []
    for mode in ["relation", "visual"] if name == "PickAndPlace" else [None]:
        f = {"s": NUMBER}
        if mode:
            f.update(d=NUMBER, m={"const": mode}, r={"enum": REL})
            if mode == "visual":
                f.update(desc=TEXT)
        if arms == 2:
            f.update(arm=arm)
        required = list(f)
        if mode == "visual" or name in ("Open", "Close"):
            f["layer"] = NUMBER
        if version != "P1":
            names = {
                **FIELDS,
                "s": "target_id" if name in ("Open", "Close") else "source_id",
            }
            f = {names.get(k, k): v for k, v in f.items()}
            required = [names.get(k, k) for k in required]
        if version == "P4" and mode:
            fields = ("placement_mode", "relation", "placement_description", "layer")
            nested = {k: f.pop(k) for k in fields if k in f}
            f["placement"] = obj(nested, *[k for k in nested if k in required])
            required = [k for k in required if k not in nested] + ["placement"]
        options.append(obj(f, *required))
    return {"anyOf": [FALLBACK, *options]}


def unpack(raw):
    if raw.get("status") == "fallback":
        return raw
    v = dict(raw)
    v.update(v.pop("placement", {}))
    m = {n: k for k, n in FIELDS.items()}
    m["target_id"] = "s"
    return {m.get(k, k): val for k, val in v.items()}


def prompt(task, text, objects, arms, model, version):
    instructions = [
        "只输出一次指定任务的 JSON，编号取自本轮对象表。无唯一匹配、否定、指代缺失、多个目标或需要额外动作才返回 fallback。",
        task + " " + TaskSkillCatalog.by_name[task].rule,
    ]
    if arms == 2:
        instructions += ["用户说左手用 arm1，右手用 arm2，没有指定手可选任一空手。"]
    if version == "P1":
        instructions += ["s=拿起的物品或开合机构。"]
        if task == "PickAndPlace":
            instructions += [
                "d=静止目标，r=源放下后相对目标的关系，旁边为near。m=relation 表示普通关系，层板、分格、角落、指定区域用 visual 和 desc 描述。"
            ]
    elif task in ("Open", "Close"):
        instructions += [
            "target_id=整台机构的编号。只有用户明确指定层时填layer，从上到下按1起算，不是物体编号。"
        ]
    else:
        instructions += [
            "source_id 是要抓起的物品。按物品属性与画面中的位置区分同类物体。"
        ]
        if task == "PickAndPlace":
            instructions += [
                "destination_id 是静止参照物。relation 表示放下后源相对于参照物的位置，里 inside，表面 on，左 left，右 right，前 front，后 behind，未指定哪边的旁边 near。普通关系 placement_mode=relation；多层支撑面、分格、边角或特定区域用 visual，placement_description 保留放置约束。明确指定层才填 layer。"
            ]
    if version in ("P3", "P4"):
        instructions += [
            "先找受动作影响的对象，再找保持静止的地点。形容词、颜色和方位修饰哪个名词就筛选哪个对象。图像坐标向右、向下增大。不要用物体的方位代替手臂。"
        ]
        if task == "PickAndPlace":
            instructions += [
                "选物方位与最终摆放方向分别判断。参照物的颜色和位置不能当成源属性。普通关系不填描述。"
            ]
    if version == "P4":
        instructions += [
            "先确认对象角色，再填写其它槽位。只选一个能完整满足要求的答案，不增加原句没有的约束。"
        ]
        if task == "PickAndPlace":
            instructions += [
                "先确定 placement 需要的模式。粗粒度关系足够就用 relation，需要局部位置则用 visual，保留区域限制和相对参照。"
            ]
    allowed = (
        "id",
        "kind",
        "label",
        "color",
        "bbox_2d",
        "aliases",
        "support",
        "open",
        "open_state",
        "surfaces",
        "layer",
    )
    safe = [
        {k: o[k] for k in allowed if k in o and o[k] not in ([], None)} for o in objects
    ]
    prompt_data = {"task": task, "instruction": text, "arms": arms, "objects": safe}
    return {
        "model": "v45-" + model,
        "temperature": 0,
        "seed": 42,
        "max_tokens": 156,
        "stream": False,
        "chat_template_kwargs": {"enable_thinking": False},
        "messages": [
            {"role": "system", "content": "\n".join(instructions)},
            {
                "role": "user",
                "content": json.dumps(
                    prompt_data, ensure_ascii=False, separators=(",", ":")
                ),
            },
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "one_task",
                "strict": True,
                "schema": schema(task, arms, version),
            },
        },
    }


class Generator:
    def __init__(self, model, version):
        self.model = model
        self.version = version
        self.client = httpx.Client(timeout=90, trust_env=False)
        self.url = (
            "http://127.0.0.1:"
            + {"06": "8156", "4b": "8154"}[model]
            + "/v1/chat/completions"
        )

    def request(self, task, text, obs, arms):
        body = prompt(task, text, obs, arms, self.model, self.version)
        body = compact(body, task, text, obs, arms, self.version)
        if self.model == "4b":
            from typed45 import typed

            body = typed(body, task, text, arms, self.version)
        return body

    def run(self, task, text, obs, arms, folder, *, fresh=False):
        body = self.request(task, text, obs, arms)
        sig = digest(body)
        p = folder / (sig + ".json")
        if not fresh and p.exists():
            data = read(p)
            if data["request"] != body:
                raise ValueError("prompt_changed")
            return data
        data = {"request": body, "key": sig}
        t = time.perf_counter()
        try:
            r = self.client.post(self.url, json=body)
            data["ms"] = (time.perf_counter() - t) * 1000
            data["response"] = j = r.json()
            r.raise_for_status()
            if j["model"] != body["model"]:
                raise ValueError("model_mismatch")
            reply = j["choices"][0]
            if reply["finish_reason"] != "stop" or j.get("truncated"):
                raise ValueError("incomplete_output")
            answer = json.loads(
                reply["message"]["content"], object_pairs_hook=_unique_fields
            )
            Draft202012Validator(
                body["response_format"]["json_schema"]["schema"]
            ).validate(answer)
            data["params"] = canonical(unpack(answer), obs)
            if self.model == "4b" and data["params"].get("layer") is None:
                data["params"].pop("layer", None)
        except (
            httpx.HTTPError,
            ValueError,
            ValidationError,
            OSError,
            IndexError,
            KeyError,
            TypeError,
        ) as e:
            data.update(error=repr(e)[:400], ms=(time.perf_counter() - t) * 1000)
        save(p, data)
        return data


def diffs(pred, expected):
    if pred is None:
        return ["error"]
    if pred.get("status") == "fallback":
        return ["fallback"]
    wrong = [
        k
        for k, v in expected.items()
        if pred.get(k, "arm1" if k == "arm" else None) != v
    ]
    if "layer" in pred and "layer" not in expected:
        wrong.append("extra_layer")
    return wrong


def trial(model, n, label):
    dev = rows("dev")[:n]
    out = R / "prompt_comparison" / model / label

    def call(pair):
        c, v = pair
        sc = c["modes"]["sim_truth"]
        a = gens[v].run(c["task"], c["text"], sc["objects"], sc["arms"], out / "raw")
        return {
            "id": c["id"],
            "prompt": v,
            "expected": sc["expected"],
            "actual": a.get("params"),
            "diff": diffs(a.get("params"), sc["expected"]),
            "error": a.get("error"),
            "ms": a["ms"],
            "key": a["key"],
        }

    gens = {v: Generator(model, v) for v in P_VERSIONS}
    with ThreadPoolExecutor(5) as pool:
        results = list(pool.map(call, [(c, v) for v in P_VERSIONS for c in dev]))
    save(out / f"trial{n}.json", results)
    for v in P_VERSIONS:
        d = [
            (a["id"], a["diff"], a["actual"] or a.get("error"))
            for a in results
            if a["prompt"] == v and a["diff"]
        ]
        print(v, n - len(d), "/", n, d, flush=True)


if __name__ == "__main__":
    trial(sys.argv[1], int(sys.argv[2]), sys.argv[3])
