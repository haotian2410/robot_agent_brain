"""Replay independent development data, prepare a label-free cache of CPU analyses."""

import sys

from shared45 import digest, read, rows, save
from stanza_slots import Abstain, Token, _norm
from stanza_tests import CASES, TABLE, place, sample

from transfer.paths import OUT
from transfer.roles import RoleSlots

EXTRA = [
    ("把蓝色线轴摆在另一只线轴后面", place(24, 36, "behind")),
    ("Put the green spool to the right of the other one", place(36, 24, "right")),
    ("place the blue spool in front of the green one", place(24, 36, "front")),
    ("布袋左边放上蓝色圆片", place(9, 8, "left")),
    ("用右手把绿色线轴放到布袋左手边", place(36, 8, "left", "arm2")),
    ("把蓝色圆片摆在另一块圆片后面", None),
    ("Put the red puck to the right of the other one", None),
    ("place the blue puck in front of the red one", None),
    ("把右手边的线轴放到布袋上", place(36, 8, "on")),
    ("把左边的线轴放到另一只旁边", place(24, 36, "near")),
    ("右手把蓝色圆片放到右手边的线轴上", place(9, 36, "on", "arm2")),
    ("请把那瓶颜料放进布袋里", place(82, 8, "inside")),
    ("把蓝色圆片都放到右边的线轴上", None),
    ("把蓝色圆片放回刚才的位置", None),
    ("把布袋放到另一只旁边", None),
    ("把布袋放到青色工具箱左边", None),
    ("Put the blue puck in the closed pouch", None),
    ("把布袋放在蓝色圆片后面再抓绿色线轴", None),
    ("把绿色线轴放到布袋的左边三厘米", None),
]


def collect():
    return [
        dict(
            x,
            label={"red": "红色", "blue": "蓝色", "green": "绿色"}.get(x["color"], "")
            + x["label"],
        )
        for x in TABLE
    ] + [
        sample(
            82,
            "pigment bottle",
            "紫色颜料瓶",
            "purple",
            245,
            140,
            aliases=["瓶", "瓶子"],
        )
    ]


def trial(engine):
    output = []
    for t, text, want, objects in [(*c, TABLE) for c in CASES] + [
        ("PickAndPlace", text, e, collect()) for text, e in EXTRA
    ]:
        got = engine.fill(t, text, objects, 2)
        if want and want.get("m") == "visual":
            want = dict(want, desc=text)
        ok = got == want if want else got.get("status") == "fallback"
        output.append(
            {
                "text": text,
                "expected": want,
                "result": got,
                "ok": ok,
                "trace": engine.trace,
            }
        )
        if not ok:
            print(text, want, got, engine.trace.get("mentions"), flush=True)
    print(sum(x["ok"] for x in output), "/", len(output), flush=True)
    return output


def cache(engine):
    texts = [c["text"] for split in ("dev", "eval", "negative") for c in rows(split)]
    texts += [c["text"] for c in read(OUT / "audit/holdout.json")]
    for s in dict.fromkeys(texts):
        f = OUT / "cpu/parses" / (digest(s) + ".json")
        if f.exists():
            continue
        engine.trace = {}
        try:
            engine.parse(_norm(s.strip()))
        except Abstain as e:
            engine.trace["error"] = str(e)
        save(f, dict(text=s, **engine.trace))


def get_tokens(text):
    d = read(OUT / "cpu/parses" / (digest(text) + ".json"))
    if d["text"] != text:
        raise ValueError("stale_parse")
    if "error" in d:
        raise Abstain(d["error"])
    return [Token(**i) for i in d["tokens"]]


if __name__ == "__main__":
    e = RoleSlots()
    save(OUT / "round1" / ("dev-" + sys.argv[1] + ".json"), trial(e))
    if "cache" in sys.argv:
        cache(e)
