"""Prepare filtered, paired rows from the audit. No inference or model feedback."""

from statistics import mean

from shared45 import read, save

from grounding.fast.report import (
    DETAIL,
    GROUPS,
    KINDS,
    LABEL,
    MODE_LABEL,
    MODELS,
    POSITIVES,
    REL,
    ROOT,
)
from grounding.fast.tables import load


def label(target):
    if target["gate"]["authorized"] != "standard":
        return target["gate"]["authorized"]
    return "完整流程"


def verdict(row):
    return (
        "通过"
        if row["pass_check"]
        else ("参数错误" if row["delivered"] else "转完整流程")
    )


def placement(row):
    if row["point_error"]:
        return "异常，仅语义"
    if row["access_state"]:
        return "核对开口"
    if row["point_present"]:
        return "放置点建议"
    if row["point_calls"]:
        return "补充视觉提示"
    return "无"


def command_fields(row):
    if not row["delivered"]:
        return ["—"] * 4
    place = row["cmd"]["parameters"]["PlaceOn"]
    point = (place.get("placement_2d") or {}).get("point_xy")
    spot = "、".join(str(n) for n in point) if point else "—"
    ref = place.get("reference_relation")
    relation = REL.get(place["relation"], place["relation"])
    if ref:
        relation += "，参照关系为" + REL.get(ref, ref)
    return [
        relation,
        row["cmd"]["arm"],
        spot,
        "待补点" if place.get("needs_placement") else "—",
    ]


def dataset(details):
    tasks, tests = [], []
    for group, entries in details.items():
        index = {c["id"]: c for c in load(group)}
        for record in entries:
            r3, r4 = record["r3"], record["r4"]
            mode = record["mode"]
            spec = index[record["id"]]["modes"][mode]
            base = [record["id"], MODE_LABEL[mode], record["instruction"]]
            assert all("" != x for x in base)
            if group in POSITIVES:
                old, new = [
                    record["repeat"][v]["ms"] if record["repeat"] else None
                    for v in MODELS
                ]
                want = r4["expected"]
                target = {o["id"]: o["label"] for o in spec["objects"]}
                tasks.append(
                    base
                    + [
                        "原题" if group == "original" else "新题",
                        verdict(r3),
                        verdict(r4),
                        mean([r3["ms"], old]) if old is not None else r3["ms"],
                        mean([r4["ms"], new]) if new is not None else r4["ms"],
                        r4["binding"],
                        r4["detail"],
                        r4["source"] or "—",
                        r4["destination"] or "—",
                        REL[want["r"]],
                        want.get("arm", "arm1"),
                        label(r4),
                        placement(r4),
                        r3["detail"],
                        r3["ms"],
                        r4["ms"],
                        old,
                        new,
                        target[want["s"]],
                        target[want["d"]],
                        LABEL[group],
                        spec["image"],
                        r4["record"],
                        r3["record"],
                        r4["raw"],
                        "通过"
                        if r4["binding"] in ("双 ID 对应", "语义补位")
                        and verdict(r4) == "通过"
                        else "未计入",
                        *command_fields(r4),
                        r4["gate"]["raw_task"],
                        round(r4["gate"]["margin"], 4),
                        r4["gate"].get("domain", "—"),
                        round(r4["gate"]["domain_margin"], 4)
                        if "domain_margin" in r4["gate"]
                        else None,
                    ]
                )
            else:
                tests.append(
                    base
                    + [
                        KINDS.get(record["category"], record["category"]),
                        "误放行" if r3["delivered"] else "拦截",
                        "误放行" if r4["delivered"] else "拦截",
                        "进入填参"
                        if r4["gate"]["authorized"] != "standard"
                        else "转完整流程",
                        r4["detail"],
                        label(r4),
                        r3["detail"],
                        LABEL[group],
                        r4["record"],
                        r3["record"],
                        r3["cmd"]["skill_name"] if r3["delivered"] else "—",
                        r4["cmd"]["skill_name"] if r4["delivered"] else "—",
                    ]
                )
    return {"tasks": tasks, "tests": tests}


if __name__ == "__main__":
    save(
        ROOT / "analysis/tables.json",
        dataset({g: read(DETAIL / (g + ".json")) for g in GROUPS}),
    )
