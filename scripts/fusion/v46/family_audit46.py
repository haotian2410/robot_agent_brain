"""Sensitivity audit. Never used to fit a head or to change planning labels."""

import re
import unicodedata
from collections import defaultdict

from cases46 import ASSETS
from fit46 import TRAIN
from paths46 import B, C, ROOT, read, lines, save
from slots46 import vocabulary, COLOR, SIDE


def normalize(text):
    s = unicodedata.normalize("NFKC", text).casefold()
    return re.sub(r"[\s。.!,，、！?？;；]+", "", s)


def audit():
    assets = {item for row in TRAIN for item in row.split()}
    assets.update(item for pair in ASSETS.values() for item in pair)
    nouns = vocabulary(assets)

    def skeleton(text):
        text = nouns.sub("〈物〉", text.casefold())
        text = COLOR.sub("〈色〉", text)
        text = SIDE.sub("〈位〉", text)
        return normalize(text)

    domain = read(C / "training.json")["domain"]
    extra = read(C / "domain_extra.json")
    t = {
        "edit": list(read(C / "edited_training.json")),
        "domain": list({**domain, **extra}),
        "robot": list(read(B / "heads/training.json")["task"]),
        "development": [x["text"] for x in lines(ROOT / "development/development.jsonl")]
        + [x["text"] for x in read(ROOT / "development/guard2/out.json")],
    }
    lookup = {}
    for name, items in t.items():
        forms = defaultdict(list)
        for text in items:
            forms[skeleton(text)].append(text)
        lookup[name] = forms
    groups = {}
    for group in ("edits", "boundaries", "negative", "memory"):
        data = lines(ROOT / "inputs" / (group + ".jsonl"))
        hits = []
        seen = set()
        for item in data:
            for i, x in enumerate(item.get("steps", [item["text"]]), 1):
                form = skeleton(x)
                seen.add(form)
                where = {k: v[form][0] for k, v in lookup.items() if form in v}
                if where:
                    hits.append(dict(id=item["id"], turn=i, text=x, abstract=form, overlaps=where))
        groups[group] = dict(
            rows=len(data), patterns=len(seen), overlap_ids=sorted({r["id"] for r in hits}), hits=hits
        )
    return groups


if __name__ == "__main__":
    results = audit()
    save(ROOT / "audit/expression_families.json", results)
    for name, data in results.items():
        print(name, data["rows"], data["patterns"], len(data["overlap_ids"]), data["hits"][:1])
