"""Offline glossary candidates using only nouns from the prior training corpus."""

import json
from concurrent.futures import ThreadPoolExecutor

import httpx
from jsonschema import validate
from shared45 import digest, freeze, read
from transfer.terms import LEX

from grounding.workspace import ROOT

STORE = ROOT / "audit" / "lexicon"
PROMPT = """为双语物品词表收集口语、书面语、合成名词和量词后的短称。输入是训练语料中的英文名词。每项给 2 到 6 个意思吻合的中文名称，可以给单字称呼和日常简写。不要针对任何任务，不能包含描述性属性、方位、颜色、型号、品牌，不要加宽泛的上位类。只为可见的物品、器具、家具及收纳物命名。其他词填空数组。结果仅供人工初审。"""


def generate(keys):
    schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            k: {"type": "array", "maxItems": 6, "items": {"type": "string"}}
            for k in keys
        },
        "required": keys,
    }
    payload = {
        "model": "v45-27b",
        "temperature": 0,
        "seed": 42,
        "max_tokens": 1024,
        "chat_template_kwargs": {"enable_thinking": False},
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "terms", "schema": schema, "strict": True},
        },
        "messages": [
            {"role": "system", "content": PROMPT},
            {"role": "user", "content": json.dumps(keys)},
        ],
    }
    folder = STORE / digest(payload)
    freeze(folder / "body.json", payload)
    if not (folder / "reply.json").exists():
        with httpx.Client(timeout=125, trust_env=False) as c:
            reply = (
                c.post("http://127.0.0.1:8157/v1/chat/completions", json=payload)
                .raise_for_status()
                .json()
            )
        freeze(folder / "reply.json", reply)
    result = json.loads(read(folder / "reply.json")["choices"][0]["message"]["content"])
    validate(result, schema)
    return result


def prepare():
    src = read(LEX / "nouns.json")
    keys = [k for k, n in src.items() if n >= 3]
    with ThreadPoolExecutor(2) as pool:
        merged = {
            k: v
            for data in pool.map(
                generate, [keys[j : j + 10] for j in range(0, len(keys), 10)]
            )
            for k, v in data.items()
        }
    freeze(STORE / "candidates.json", merged)
    print(len(merged), "entries")


if __name__ == "__main__":
    prepare()
