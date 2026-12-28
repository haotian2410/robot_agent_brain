"""Build a reusable lexicon offline from training-only English nouns.

No camera data, annotations or evaluation instructions are used here.
A generated word can never introduce a new object. Runtime loads a JSON file once.
"""

import json
import re
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import httpx
from fit_router import corpus
from shared45 import digest, freeze, read, save
from stanza_slots import StanzaSlots

from transfer.paths import OUT

LEX = OUT / "round2/lexicon"


def nouns():
    s = StanzaSlots()
    count = Counter()
    for t in corpus():
        if not re.search("[a-z]", t) or re.search("[一-鿿]", t):
            continue
        sent = s.parsers["en"](t.lower()).sentences[0]
        count.update(
            {
                w.lemma
                for w in sent.words
                if w.upos == "NOUN" and w.lemma and re.fullmatch("[a-z]{3,}", w.lemma)
            }
        )
    freeze(LEX / "nouns.json", dict(sorted(count.items())))
    print([(w, n) for w, n in count.most_common(120) if n >= 3], flush=True)


def translate(batch):
    folder = LEX / "raw" / digest(batch)
    schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            k: {"type": "array", "items": {"type": "string"}, "maxItems": 4}
            for k in batch
        },
        "required": batch,
    }
    body = {
        "model": "v45-27b",
        "temperature": 0,
        "seed": 42,
        "chat_template_kwargs": {"enable_thinking": False},
        "max_tokens": 800,
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "synonyms", "schema": schema, "strict": True},
        },
        "messages": [
            {
                "role": "system",
                "content": "为通用物体词典编制英文名词到中文的短同义名。只保留具体可操作物、日用品、收纳物和家具，其他词输出空列表。每个名词列出一至四个中文通用词或日常别称，意思必须接近，可以列口语词和正式词。不要列颜色、材质、形状、部件、近邻品类、上位概念和特定型号。无把握就少列，禁止解释。",
            },
            {"role": "user", "content": json.dumps(batch)},
        ],
    }
    freeze(folder / "request.json", body)
    path = folder / "output.json"
    if not path.exists():
        with httpx.Client(timeout=100, trust_env=False) as h:
            result = (
                h.post("http://127.0.0.1:8157/v1/chat/completions", json=body)
                .raise_for_status()
                .json()
            )
        save(path, result)
    result = read(path)
    obj = json.loads(result["choices"][0]["message"]["content"])
    if set(obj) != set(batch):
        raise ValueError("stale glossary")
    return obj


def generate():
    names = [a for a, b in read(LEX / "nouns.json").items() if b >= 3]
    d = {}
    with ThreadPoolExecutor(2) as pool:
        for batch in pool.map(
            translate, [names[i : i + 10] for i in range(0, len(names), 10)]
        ):
            d.update(
                {
                    k: sorted({t for t in v if re.fullmatch("[一-鿿]{2,5}", t)})
                    for k, v in batch.items()
                    if v
                }
            )
    freeze(LEX / "translations.json", {k: v for k, v in d.items() if v})
    print(d)


if __name__ == "__main__":
    {"nouns": nouns, "generate": generate}[sys.argv[1]]()
