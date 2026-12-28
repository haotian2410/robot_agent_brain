"""Local audit viewer. Original frames and SVG box overlays stay separate."""

import base64
import json
from functools import cache
from pathlib import Path

from shared45 import digest, read

from grounding.details import (
    bind_status,
    candidate,
    context_for,
    explain,
    info,
    point_for,
    quick,
    roi_detail,
    rows_for_display,
    sample_name,
    source_name,
    verdict,
    view_for,
)
from grounding.results import NAMES, ROOT, correct, latency, trigger


@cache
def regions():
    path = ROOT / "audit/scope/independent.json"
    if not path.is_file():
        return {}
    return {(f["stage"], f["mode"], f["id"]): f for f in read(path)}


def stage(r):
    f, t, _ = latency(r)
    control = (
        regions().get((r["stage"], r["mode"], r["id"]))
        if r["split"] == "eval"
        else None
    )
    if control:
        assert not f
        f = control
    roi = trigger(r)
    point = point_for(f)
    raw = {
        "gate": candidate(r),
        "args": r.get("args"),
        "expected": r["expected"],
        "decoded": r.get("decoded"),
        "error": r.get("error"),
        "diff": r.get("diff"),
        "trace": {
            k: v for k, v in r.get("trace", {}).items() if k not in ("tokens", "local")
        },
        "local": roi_detail(r),
        "registered": r.get("adjusted_boxes", {}),
        "observation_id": r.get("obs_id"),
        "image_sha256": r.get("sha"),
        "entry": {
            k: f[k]
            for k in (
                "args",
                "decoded",
                "ms",
                "reason",
                "diff",
                "proof",
                "point_ms",
                "local",
            )
            if k in f
        },
    }
    if f.get("local", {}) and "inference_ms" in f["local"]:
        p = Path(f["proof"]).parents[1] / "roi" / f["local"]["key"]
        raw["entry"]["roi_result"] = read(p / "verified.json")["result"]
    return {
        "score": quick(r),
        "preview": verdict(f) if control else bind_status(r),
        "hit": f.get("region_hit"),
        "bad_preview": bool(f and f.get("accepted") and not f.get("correct")),
        "reviewed": bool((f.get("local") or {}).get("called")),
        "args": r.get("args"),
        "entry_args": f.get("args"),
        "model": info(r.get("args")),
        "entry": info(f.get("args")),
        "detail": explain(f.get("reason", "")),
        "point": point,
        "objects": view_for(r),
        "ms": round(f["ms"], 1) if f.get("ms") else None,
        "direct": round(t[0]["wall_ms"], 1) if t else None,
        "roi": roi.get("term"),
        "error": r["accepted"] and not r["correct"],
        "good": correct(r),
        "decision": correct(f) if f else None,
        "raw": raw,
    }


def export():
    imgs, items = {}, []
    for sp, m, run in rows_for_display():
        first, last = run[0], run[-1]
        c, ev, path = context_for(last)
        image = path.read_bytes()
        sha = digest(image)
        if sha not in imgs:
            mime = "png" if image.startswith(b"\x89PNG") else "jpeg"
            imgs[sha] = f"data:image/{mime};base64," + base64.b64encode(image).decode(
                "ascii"
            )
        if last.get("sha"):
            assert sha == last["sha"]
        expected = ev["expected"]
        targets = [
            {"id": r["id"], "label": r["label"], "bbox_2d": r["bbox_2d"]}
            for r in ev["objects"]
            if expected and r["id"] in (expected.get("s"), expected.get("d"))
        ]
        a, b = stage(first), stage(last)
        flags = []
        if b["bad_preview"]:
            flags.append("入口误收")
        if b["reviewed"]:
            flags.append("入口复核")
        if b["hit"]:
            flags.append("区域命中")
        if b["error"]:
            flags.append("误收")
        if sp != "absence":
            if b["good"] and not a["good"]:
                flags.append("新增正确")
            if a["good"] and not b["good"]:
                flags.append("由对转错")
            if not b["good"] and not b["error"]:
                flags.append("退回")
            if a["decision"] != b["decision"]:
                flags.append("预览变化")
        if b["roi"]:
            flags.append("局部复核")
        if first.get("preview", {}).get("requires_point") or last.get(
            "preview", {}
        ).get("requires_point"):
            flags.append("需要选点")
        items.append(
            {
                "id": c["id"],
                "group": sp,
                "set": sample_name(sp),
                "source": source_name(sp, m, ev),
                "mode": NAMES[m],
                "photo": path.name,
                "image": sha,
                "text": c["text"],
                "expected": expected,
                "goal": info(expected),
                "targets": targets,
                "region": ev.get("region") if sp == "special" else None,
                "old": a,
                "new": b,
                "flags": flags,
                "absent": c.get("absent"),
            }
        )
    data = json.dumps(
        {"cases": items, "images": imgs},
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )
    temp = Path(__file__).with_name("gallery.html").read_text()
    target = ROOT / "case_review.html"
    target.write_text(temp.replace("__DATA__", data.replace("<", r"\u003c")))
    print(len(imgs), len(items), target.stat().st_size)


if __name__ == "__main__":
    export()
