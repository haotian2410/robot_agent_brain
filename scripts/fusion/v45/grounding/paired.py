"""Paired timing and ROI yield from independent first requests, without VLM replays."""

from shared45 import quant, read, save

from grounding.results import (
    BRANCHES,
    ROOT,
    SHORT,
    correct,
    latency,
    subset,
    valid_keys,
)


def compare(k, m):
    lines = [[latency(r)[0] for r in subset(st, k, m)] for st in BRANCHES]
    pairs = list(zip(*lines, strict=True))
    matched = [z for z in pairs if all(correct(r) for r in z)]
    base = [
        z
        for z in matched
        if all(not r["point_ms"] and not (r["local"] or {}).get("called") for r in z)
    ]
    roi = [(a, b) for a, b in pairs if (b["local"] or {}).get("called")]

    def times(items):
        return {
            st: quant([row[j]["ms"] for row in items]) for j, st in enumerate(BRANCHES)
        }

    def number(test):
        return [b["id"] for a, b in roi if test(a, b)]

    return {
        "same_correct": times(matched),
        "same_correct_no_extra": times(base),
        "roi_count": len(roi),
        "roi_time": quant([b["local"]["inference_ms"] for _, b in roi]),
        "roi_gained": number(lambda a, b: not correct(a) and correct(b)),
        "roi_retained": number(lambda a, b: correct(a) and correct(b)),
        "roi_wrong": number(lambda a, b: b["accepted"] and not correct(b)),
        "roi_withheld": number(lambda a, b: not b["accepted"]),
        "points": [
            {
                k: r.get(k)
                for k in (
                    "stage",
                    "id",
                    "ms",
                    "point_ms",
                    "accepted",
                    "correct",
                    "reason",
                )
            }
            for rs in lines
            for r in rs
            if r["point_ms"]
        ],
    }


def summarize():
    stats = {f"{k}/{m}": compare(k, m) for k, m in valid_keys(SHORT)}
    report = read(ROOT / "report.json")
    report["paired_performance"] = stats
    report["repro"] = read(ROOT / "audit/repro/index.json")
    for name, p in (
        ("orthogonal_axes", "audit/regions/summary.json"),
        ("regional_regression", "audit/scope/summary.json"),
        ("evidence_checks", "regression/verified.json"),
    ):
        if (ROOT / p).exists():
            report[name] = read(ROOT / p)
    if (ROOT / "audit/coverage.json").is_file():
        report["box_coverage"] = read(ROOT / "audit/coverage.json")["summary"]
    if (ROOT / "regression/confirmation.json").is_file():
        report["replay_confirmation"] = read(ROOT / "regression/confirmation.json")
    if (ROOT / "regression/pytest-scoped.log").is_file():
        report["tests"] = (
            (ROOT / "regression/pytest-scoped.log").read_text().strip().splitlines()[-1]
        )
    report["scope_probes"] = {}
    for file in ("modifier-probes", "modifier-confirmation"):
        if (ROOT / "audit" / (file + ".json")).is_file():
            attempts = read(ROOT / "audit" / (file + ".json"))
            report["scope_probes"][file] = {
                kind: {
                    "tested": sum(row["scope"] == kind for row in attempts),
                    "correct": sum(
                        row["scope"] == kind and row["correct"] for row in attempts
                    ),
                }
                for kind in ("visual", "selector", "ambiguous")
            }
    if "regional_regression" in report:
        report["updated_parameter_totals"] = {}
        for m, v in report["regional_regression"]["by_mode"].items():
            before = report["comparisons"]["all_old/" + m]["round2"]
            initial = report["comparisons"]["all_old/" + m]["final"]
            result = {
                k: initial[k] - v["old_r3"][k] + v["updated"][k]
                for k in ("n", "accepted", "errors", "correct")
            }
            assert result["accepted"] == result["errors"] + result["correct"]
            report["updated_parameter_totals"][m] = {
                "round2": before,
                "first": initial,
                "postcheck": result,
            }
    save(ROOT / "report.json", report)
    save(ROOT / "performance/paired.json", stats)


if __name__ == "__main__":
    summarize()
