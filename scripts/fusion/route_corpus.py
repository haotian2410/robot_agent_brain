"""Materialize a bilingual, independently labelled route test set.

This module must stay independent of the classifier. Dates, labels, texts,
step counts and sampling seeds can all be verified before a run.
"""
from collections import Counter
from hashlib import sha256
import argparse
import json
from pathlib import Path
from random import Random
import re
import unicodedata


def phrases(path: Path):
    route = None
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if line.startswith("["):
            route = line.strip("[]")
            if route not in {"scene_query", "scene_layout", "scene_edit", "robot_task"}:
                raise ValueError(f"{path}:{n} unknown class {route!r}")
            continue
        if not line.strip():
            continue
        if route is None or line.count("|") != 1:
            raise ValueError(f"{path}:{n} missing class or translation")
        for lang, text in zip(("zh", "en"), line.split("|"), strict=True):
            if not text.strip():
                raise ValueError(f"{path}:{n} empty text")
            yield dict(expected=route, text=text.strip(), lang=lang, source_row=n)


def key(text):
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", text).casefold())


def build(path: Path, out: Path, seed: int, exclude=()):
    rows = list(phrases(path))
    counts = Counter((row["expected"], row["lang"]) for row in rows)
    if len(counts) != 8 or len(set(counts.values())) != 1:
        raise ValueError(f"Unbalanced groups: {counts}")
    seen = {key(x["text"]) for p in exclude for x in phrases(p)}
    dups = []
    for x in rows:
        sig = key(x["text"])
        if sig in seen:
            dups.append((x["source_row"], x["text"]))
        seen.add(sig)
    if dups:
        raise ValueError(f"{path} duplicates: {dups}")
    Random(seed).shuffle(rows)
    data = "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in rows).encode()
    if out.exists() and out.read_bytes() != data:
        raise FileExistsError(out)
    out.write_bytes(data)
    out.with_suffix(".sha256").write_text(f"{sha256(data).hexdigest()}  {out.name}\n")
    print(f"{len(rows)} clauses ({len(rows)//4} per class), SHA-256 {sha256(data).hexdigest()}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--seed", type=int, default=20261220)
    parser.add_argument("--exclude", type=Path, nargs="*", default=[])
    options = parser.parse_args()
    build(options.source, options.output, options.seed, options.exclude)
