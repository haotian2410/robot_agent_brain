"""Audit the delivery protocol. Visual agreement with manual annotations is not scored."""

from collections import Counter
from pathlib import Path
from statistics import mean

from jsonschema import Draft202012Validator
from shared45 import quant, read, save

from grounding.results import cases, include
from grounding.review.bench import OUT, VERSION, params
from grounding.review.contract import SCHEMA_DOC, check_file
from grounding.workspace import ROOT

HOME = OUT.parent
GROUPS = {
    "old": "原普通抓放",
    "sim": "新仿真场景",
    "all_real": "新实拍",
    "special": "原特殊放置",
    "other": "抓起与开关",
    "absence": "缺物对照",
    "negative": "干扰对照",
}
KINDS = {
    "observed": "均有编号",
    "unresolved": "含纯语义",
    "estimated": "含估计点",
    "fallback": "退回完整规划",
}


def group(r):
    p = r["split"]
    if p == "eval":
        return next(
            k for k in ("old", "special", "other") if include(cases(p)[r["id"]], k)
        )
    if p in ("real", "blind", "external"):
        return "all_real"
    return p


def kind(r):
    if not r["delivered"]:
        return "fallback"
    return next(
        k
        for k in ("unresolved", "estimated", "observed")
        if k in r["bindings"].values()
    )


def groups(rows):
    for name in GROUPS:
        for mode in ("sim_vision", "real"):
            rs = [r for r in rows if group(r) == name and r["mode"] == mode]
            if rs:
                yield f"{name}/{mode}", rs


def stats(rs):
    delivered = [r for r in rs if r["delivered"]]
    k = Counter(kind(r) for r in rs)
    assert len(rs) == sum(k.values())
    return {
        "n": len(rs),
        "delivered": len(delivered),
        "rate": round(len(delivered) / len(rs), 6),
        "with_ids": k["observed"],
        "with_hint_no_unresolved": k["estimated"],
        "with_unresolved": k["unresolved"],
        "tip_requests": sum(bool(r["requests"]) for r in rs),
        "placement_asked": sum(r["placement"] is not None for r in rs),
        "placement_provided": sum(r["placement"] is True for r in rs),
        "role_counts": dict(Counter(b for r in rs for b in r["bindings"].values())),
        "fallback_reasons": dict(
            Counter(r["reason"] for r in rs if not r["delivered"])
        ),
        "time_ms": quant([r["ms"] for r in rs]),
        "no_vlm_ms": quant([r["ms"] for r in delivered if not r["requests"]]),
        "delivered_ms": quant([r["ms"] for r in delivered]),
    }


def source(r):
    return Path(r["proof"]) / "task.review.json"


def validate(r):
    p = source(r)
    assert p.is_file() == r["delivered"]
    assert not list(p.parent.glob("commands*.json"))
    if not r["delivered"]:
        return
    t = check_file(p)
    assert t["runtime_mode"] == r["mode"] and t["task_description"] == r["text"]
    assert t["observation"]["image_sha256"] == r["sha"]
    entry = t["commands"][0]
    assert entry["skill_name"] == r["skill"]
    assert {k: v["binding_status"] for k, v in params(entry).items()} == r["bindings"]


def files(folder):
    return {
        f.name: read(f)
        for f in sorted(folder.glob("*.json"))
        if not f.name.startswith("example-")
    }


def changes(before, after):
    assert before.keys() == after.keys()
    return {
        name: [
            k
            for k, r in after.items()
            if r["delivered"] == v and before[k]["delivered"] != v
        ]
        for name, v in (("recovered", True), ("lost", False))
    }


def pair_stats(pairs):
    base = [a["ms"] for a, _ in pairs]
    extra = [b["ms"] for _, b in pairs]
    return {
        "n": len(pairs),
        "extra_hint_tasks": sum(
            any(
                status == "estimated" and a["bindings"][role] == "unresolved"
                for role, status in b["bindings"].items()
            )
            for a, b in pairs
        ),
        "direct_ms": quant(base),
        "estimate_ms": quant(extra),
        "mean_delta_ms": round(mean(extra) - mean(base), 2),
        "estimated_no_id": sum("estimated" in r["bindings"].values() for _, r in pairs),
        "has_unresolved": sum("unresolved" in r["bindings"].values() for _, r in pairs),
    }


def export_example(r, name):
    f = source(r)
    for item in ("task.review.json", "objects.json"):
        save(HOME / "examples" / r["mode"] / name / item, read(f.parent / item))
    check_file(HOME / "examples" / r["mode"] / name / f.name)


def summarize():
    Draft202012Validator.check_schema(SCHEMA_DOC)
    assert read(OUT / "version.json")["build"] == VERSION
    direct = files(OUT / "direct")
    early = files(HOME / "direct")
    enhanced = files(OUT / "estimate")
    assert len(direct) == 588 and enhanced.keys() <= direct.keys()
    expected = set()
    for k, r in direct.items():
        validate(r)
        if "unresolved" in r["bindings"].values() and r["split"] != "negative":
            terms = params(read(source(r))["commands"][0])
            if any(
                term["reason"] in {"not_observed", "missing_instance"}
                for term in terms.values()
            ):
                expected.add(k)
    assert expected == enhanced.keys()
    pairs = []
    for k, b in enhanced.items():
        validate(b)
        a = direct[k]
        assert a["text"] == b["text"] and a["sha"] == b["sha"]
        first, next_ = (read(source(r))["commands"][0] for r in (a, b))
        assert (
            first["arm"] == next_["arm"] and first["skill_name"] == next_["skill_name"]
        )
        for role, old in params(first).items():
            new = params(next_)[role]
            assert all(
                old.get(k) == new.get(k)
                for k in (
                    "target_semantics",
                    "target",
                    "entity_id",
                    "needs_localization",
                    "relation",
                    "placement_mode",
                )
            )
        pairs.append((a, b))
    assert all(not r["delivered"] for r in direct.values() if r["split"] == "negative")
    examples = []
    for mode in ("sim_vision", "real"):
        for i, name in enumerate(
            (
                "missing_source",
                "missing_destination",
                "missing_both",
                "modifiers",
                "english",
            ),
            1,
        ):
            r = read(OUT / "direct" / f"example-{mode}-sample{i}.json")
            validate(r)
            examples.append(r)
            export_example(r, name)
    hints = next(
        r
        for r in direct.values()
        if "estimated" in r["bindings"].values() and r["mode"] == "real"
    )
    export_example(hints, "point_hint")
    spots = next(
        r
        for r in direct.values()
        if r["placement"] and r["mode"] == "real" and group(r) == "special"
    )
    export_example(spots, "placement")
    save(HOME / "task.review.schema.json", SCHEMA_DOC)
    live = {}
    for mode in ("real", "sim_vision"):
        f = read(OUT / "live" / (mode + ".json"))
        for turn in f["tasks"]:
            checked = check_file(Path(turn["file"]))
            assert (
                checked["observation"]["observation_id"] == f["frame"]["observation_id"]
            )
        live[mode] = {"global_ms": f["global_ms"], "tasks": f["tasks"]}
    summary = {
        "version": VERSION,
        "scope": "audit_only_no_box_or_point_rating",
        "executed": False,
        "first_pass": {k: stats(rs) for k, rs in groups(early.values())},
        "direct": {k: stats(rs) for k, rs in groups(direct.values())},
        "changes": changes(early, direct),
        "estimation": pair_stats(pairs),
        "estimation_by_set": {
            k: pair_stats([(a, b) for a, b in pairs if a in rs])
            for k, rs in groups([a for a, _ in pairs])
        },
        "checked": {
            "primary": len(direct),
            "optional": len(enhanced),
            "examples": len(examples),
            "live": sum(len(z["tasks"]) for z in live.values()),
            "review_files": sum(r["delivered"] for r in direct.values())
            + len(estimated_tasks(enhanced))
            + len(examples)
            + sum(len(z["tasks"]) for z in live.values()),
            "point_service_errors": sum(
                bool(r["point_error"]) for r in [*direct.values(), *enhanced.values()]
            ),
        },
        "fresh_photos": live,
    }
    save(HOME / "summary.json", summary)
    report = read(ROOT / "report.json")
    report["point_review"] = summary
    qa = ROOT / "regression/pytest-including-review.log"
    if qa.is_file():
        report["tests_with_review"] = qa.read_text().strip().splitlines()[-1]
    save(ROOT / "report.json", report)
    for k, s in summary["direct"].items():
        print(
            k,
            s["delivered"],
            s["n"],
            s["time_ms"]["mean"],
            s["with_ids"],
            s["with_hint_no_unresolved"],
            s["with_unresolved"],
        )
    print("verified", summary["checked"])
    print("paired", summary["estimation"])
    return summary


def estimated_tasks(rows):
    return [r for r in rows.values() if r["delivered"]]


if __name__ == "__main__":
    summarize()
