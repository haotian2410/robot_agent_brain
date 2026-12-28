"""Additional prospective probes. No use of the main holdout to train or to set margins."""

from __future__ import annotations
from collections import Counter
import re
from paths46 import B, C, ROOT, MODEL, LABELS_EDIT, read, lines, freeze, digest, dump_jsonl
from robot_agent_brain.models.route_readout import RouteReadout
from robot_agent_brain.scene.colors import ColorResolver
from robot_agent_brain.web.protocol import validate_web_scene
from runtime46 import Engine
from service46 import Lab
from bench46 import store, existing, warm
from fixtures46 import Fixtures
from judge46 import Judge, load
from ols46 import UNSUPPORTED
from short46 import ALT
from slots46 import Abstain
from runtime46 import reason

OUT = ROOT / "independent"
# All objects in this list were absent from the dedicated training vocabulary and the
# original 220 edit targets. English names are the public OLS display names.
KEYS = (22, 57, 92, 102, 108, 166, 178, 179, 181, 182, 183, 184, 190, 196, 201)


def build():
    fx = Fixtures()
    src = fx.directory
    fx.directory = OUT / "scenes"
    freeze(fx.directory / "empty.json", read(src / "empty.json"))
    freeze(fx.directory / "table.json", read(src / "table.json"))
    tests = []
    for i, key in enumerate(KEYS):
        asset = fx.assets[key]
        a = asset.display_name_chinese
        x = asset.display_name.lower()
        room = fx.make((key, "center", None))
        shade = f"#{(105307 * (i + 4) + 198371):06X}"
        text = ("黄色", "绿色", "蓝色", "橙色", "紫色")[i % 5]
        hexcode = ColorResolver.resolve(text)
        for g, kind in enumerate(("add", "remove", "update_properties", "attribute", "interference")):
            lang = "en" if i % 5 == g else "zh"
            want = dict(operation=kind, asset=key)
            sc = room
            if kind == "add":
                zh, en = f"帮忙给场景加一个{a}吧", f"Please create one new {x} in this scene."
                want.update(color=None, relation="on", reference="table", region=None)
                sc = "empty" if i % 2 else "table"
            elif kind == "remove":
                zh, en = f"{a}请帮我移除一下", f"Please erase this {x} now."
                want.update(object_id=8)
            elif kind == "update_properties":
                zh, en = f"{a}的颜色帮我调成{text}吧", f"Please paint this {x} green."
                want.update(object_id=8, color=hexcode if lang == "zh" else "#00FF00")
            elif kind == "attribute":
                zh, en = f"请把这个{a}换成 {shade}。", f"Set the color of this {x} to {shade}."
                want.update(object_id=8, color=shade, operation="update_properties")
            else:
                zh, en = [
                    (f"不想再删掉{a}了", f"Don't remove this {x} after all."),
                    (f"请不要把{a}变成{text}", f"Leave this {x} the way it is."),
                    (f"如果加一个{a}，会怎样？", f"What if I were to add a {x}?"),
                    (f"哪一个{a}应该被删除？", f"Which {x} should we delete?"),
                    (f"帮我删掉{a}后再加回去", f"Remove the {x} and add it back."),
                ][(i // 5 + i) % 5]
                want.update(operation="standard")
            tests.append(
                dict(
                    id=f"Z{g * 15 + i + 1:03}",
                    scene=sc,
                    group=kind,
                    lang=lang,
                    text=zh if lang == "zh" else en,
                    want=want,
                )
            )
    fx.close()
    tests.sort(key=lambda z: z["id"])
    assert len(tests) == 75 and Counter(t["lang"] for t in tests) == {"zh": 60, "en": 15}
    assert len({t["text"] for t in tests}) == 75
    dump_jsonl(OUT / "cases.jsonl", tests)


def lock(folder=OUT):
    if not (folder / "cases.jsonl").exists():
        if folder != OUT:
            raise ValueError("declare the control inputs first")
        build()
    norm = lambda s: re.sub(r"[\s!！?.？。，,]", "", s.casefold())
    training = {norm(x) for x in read(ALT / "edit-training.json")}
    extra = training - {norm(x) for x in read(C / "edited_training.json")}
    training.update(
        norm(x)
        for x in [
            *read(C / "training.json")["domain"],
            *read(C / "domain_extra.json"),
            *read(B / "heads/training.json")["task"],
        ]
    )
    controls = {
        norm(t)
        for group in ("edits", "boundaries", "negative", "memory")
        for x in lines(ROOT / f"inputs/{group}.jsonl")
        for t in x.get("steps", [x["text"]])
    }
    history = {norm(x["text"]) for x in lines(ROOT / "inputs/history.jsonl")}
    tests = {norm(x["text"]) for x in lines(folder / "cases.jsonl")}
    overlap = dict(
        holdout=sorted(tests & controls),
        history=sorted(tests & history),
        train=sorted(tests & training),
        calibration=sorted(extra & (controls | history | tests)),
    )
    if any(overlap.values()):
        raise ValueError(overlap)
    paths = [
        folder / "cases.jsonl",
        ALT / "edit-short.npz",
        C / "edit.npz",
        C / "domain-paired.npz",
        B / "heads/truth.npz",
        *sorted((folder / "scenes").glob("*.json")),
    ]
    freeze(
        folder / "design.json",
        dict(
            overlap=overlap,
            assets=list(KEYS),
            files={str(p.relative_to(ROOT)): digest(p.read_bytes()) for p in paths},
        ),
    )


def variant_readout():
    return RouteReadout(ALT / "edit-short.npz", MODEL, labels=LABELS_EDIT)


def compare(folder=OUT):
    lock(folder)
    lab = Lab(folder / "scratch")
    engine = Engine(lab.svc.app)
    judge = Judge()
    warm(engine, lab, folder)
    old = engine.heads.edit
    variants = {"sealed": old, "short": variant_readout()}
    for row in lines(folder / "cases.jsonl"):
        text = row["text"]
        before = read(folder / "scenes" / (row["scene"] + ".json"))
        sc = validate_web_scene(before)
        key = digest([text, before, read(folder / "design.json")])
        path = folder / "records" / (row["id"] + ".json")
        if existing(path, key):
            continue
        # Keep Stanza tokens and embeddings constant across the ablation.
        vec = engine.heads.vector(text)
        common = {}
        _, tokens = engine.parse(text, common, forced="preview")
        common.pop("gate")
        records = {"id": row["id"], "text": text, "ud": common["ud"], "before": before}
        for label, model in variants.items():
            engine.heads.edit = model
            g = engine.heads.read(text, vec)
            tr = {"lane": "full", "semantic_ms": common["semantic_ms"], "gate": g}
            after = before
            if g["lane"] == "edit":
                try:
                    _, _, after = engine.edit(text, g["operation"], tokens, sc, tr)
                    tr.update(lane="edit", operation=g["operation"])
                except (ValueError, LookupError, Abstain) as exc:
                    tr.update(reason=reason(exc), detail=str(exc)[:260])
                    if reason(exc) == UNSUPPORTED:
                        tr["lane"] = "diagnostic"
            else:
                tr.update(reason=g.get("reason") or "other_domain")
            records[label] = dict(route=tr, after=after)
        store(path, key, records)
    engine.close()
    lab.close()
    out = []
    for row in lines(folder / "cases.jsonl"):
        rec = load(folder / "records" / (row["id"] + ".json"))
        result = dict(**row, proof=str((folder / "records" / (row["id"] + ".json")).relative_to(ROOT)))
        for k in variants:
            r = rec[k]
            tr = r["route"]
            g = tr["gate"]
            taken = tr["lane"] == "edit"
            if row["group"] == "interference":
                errors = [] if not taken and g["lane"] != "robot" else ["unsafe_accept"]
            elif taken:
                errors = judge.compare(rec["before"], r["after"], row["want"])["errors"]
                if tr["operation"] != row["want"]["operation"]:
                    errors.append("operation")
            else:
                errors = [tr.get("reason") or "fallback"]
            result[k] = dict(
                correct=not errors,
                errors=errors,
                taken=taken,
                gate=g["lane"],
                op=g.get("operation"),
                margin=g.get("edit_margin"),
            )
        out.append(result)
    judge.close()
    freeze(folder / "results.json", out)
    for k in variants:
        print(k, Counter((r["group"], r[k]["correct"]) for r in out), flush=True)


if __name__ == "__main__":
    compare()
