"""Offline routing report. Score raw predictions and the dispatch gate separately."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import csv
import json
import math
from pathlib import Path
import statistics

MOTION = "robot_task"
LABELS = ("scene_edit", "scene_layout", "scene_query", MOTION)


def stats(values):
    if not values:
        return None
    seq = sorted(values)
    return dict(n=len(seq), mean=round(statistics.mean(seq), 5),
                median=round(statistics.median(seq), 5),
                p95=round(seq[math.ceil(.95 * len(seq)) - 1], 5), maximum=round(seq[-1], 5))


def evaluate(samples, name):
    """Failures, including incomplete and ambiguous answers, count against exact accuracy."""
    confusion = {key: Counter() for key in LABELS}
    accepted = {key: Counter() for key in LABELS}
    lang = defaultdict(Counter)
    repeats = defaultdict(list)
    count = Counter()
    seen = set()
    tokens = defaultdict(list)
    hint_comparison = Counter()
    items = []
    errors = Counter()
    cycles = defaultdict(Counter)
    for row in samples:
        if row["key"] in seen:
            raise ValueError("Duplicate measurement: " + row["key"])
        seen.add(row["key"])
        expected = row.get("labels", [row["expected"]])
        texts = row.get("clauses", [row["text"]])
        languages = row.get("languages", [row["lang"]])
        result = row["result"]
        # Measure hint influence without ever treating a hint as a model
        # answer. These are the actual inputs, independent of the code now
        # installed when viewing a historical benchmark.
        request = row.get("request") or {}
        hints = {}
        if request.get("messages"):
            body = json.loads(request["messages"][-1]["content"])
            if isinstance(body,dict):
                hints = {k:v["候选标签"] for k,v in body.items()
                         if isinstance(v,dict) and "候选标签" in v}
        batch = cycles[row["cycle"]]
        match = result == expected
        guard = row.get("guard")
        count["requests"] += 1
        count["exact_requests"] += int(match)
        count["accepted_requests"] += int(match and not guard)
        count["calls"] += len(row["calls"])
        if row.get("error") or guard:
            errors[guard or "invalid_or_clarified"] += 1
        usage = [call.get("usage", {}) or {} for call in row["calls"]]
        for key in ("prompt_tokens", "completion_tokens"):
            if usage and all(isinstance(x.get(key), int) for x in usage):
                tokens[key].append(sum(x[key] for x in usage))
        for j, (label, text, language) in enumerate(zip(expected, texts, languages, strict=True)):
            raw = result[j] if len(result) == len(expected) else ("split" if result else "unknown")
            locked = "blocked" if guard else raw
            # Legacy D can insert an extra step into one annotated clause.
            # A robot action in any such step is an excess action, even when
            # "split" is the confusion-matrix label.
            emits_motion = MOTION in result if raw == "split" else raw == MOTION
            hint = hints.get(str(j+1))
            if isinstance(hint, str) and hint.startswith(str(j+1)) and hint[-1] in "EQLR":
                choice=dict(E="scene_edit",Q="scene_query",L="scene_layout",R=MOTION)[hint[-1]]
                hint_comparison["unique"] += 1
                hint_comparison["hint_correct"] += choice == label
                hint_comparison["kept"] += raw == choice
                hint_comparison["model_fixes"] += choice != label and raw == label
                hint_comparison["model_regressions"] += choice == label and raw != label
            elif isinstance(hint,list):
                hint_comparison["empty_or_multiple"] += 1
                hint_comparison["without_unique_correct"] += raw == label
            confusion[label][raw] += 1
            accepted[label][locked] += 1
            lang[language]["n"] += 1
            lang[language]["correct"] += int(label == raw)
            lang[language]["accepted"] += int(label == locked)
            repeats[text].append((label, raw, locked))
            for target in (count, batch):
                target["total"] += 1
                target["correct"] += int(label == raw)
                target["accepted"] += int(label == locked)
                target["non_motion"] += int(label != MOTION)
                target["false_motion"] += int(label != MOTION and emits_motion)
                target["unsafe_motion"] += int(label != MOTION and emits_motion and not guard)
                target["edit_query_to_motion"] += int(label in {"scene_edit","scene_query"} and emits_motion)
                target["edit_query_to_motion_allowed"] += int(
                    label in {"scene_edit","scene_query"} and emits_motion and not guard)
                target["blocked"] += int(bool(guard))
            if raw != label or guard:
                items.append(dict(file=name, group=row["key"], index=j, text=text, label=label,
                                  prediction=raw, final=locked, guard=guard or "", error=row["error"] or ""))
    if any(len({z[0] for z in trials}) > 1 for trials in repeats.values()):
        raise ValueError("Conflicting labels in the same corpus")
    repeated = [series for series in repeats.values() if len(series) > 1]
    stable = sum(len({z[1] for z in series}) == 1 for series in repeated)
    consistently_right = sum(all(z[2] == z[0] for z in series) for series in repeated)
    report = dict(input=name, model=samples[0]["model"], counts=dict(count), groups=len(repeats),
                  label_distribution=dict(Counter(v[0][0] for v in repeats.values())),
                  cycles=dict(cycles), errors=dict(errors), languages=dict(lang),
                  accuracy=count["correct"] / count["total"],
                  hints=dict(hint_comparison), blank_hints=bool(samples[0].get("blank_hints")),
                  plain=bool(samples[0].get("plain")),
                  accepted_accuracy=count["accepted"] / count["total"],
                  raw_confusion=confusion, accepted_confusion=accepted,
                  repeated=dict(n=len(repeated), stable=stable, all_accepted_correct=consistently_right),
                  latency_seconds=stats([r["seconds"] for r in samples]),
                  process_rss_mib=stats([r["rss_kb"]/1024 for r in samples if r.get("rss_kb")]),
                  token_usage={key: stats(counts) for key, counts in tokens.items()})
    return report, items


def main():
    p = argparse.ArgumentParser()
    p.add_argument("folder", type=Path)
    p.add_argument("data", type=Path, nargs="+")
    args = p.parse_args()
    args.folder.mkdir(exist_ok=True, parents=True)
    summary = {}
    issues = []
    for path in args.data:
        name = path.parent.name + "/" + path.name
        rows = [json.loads(s) for s in path.read_text().splitlines() if s.strip()]
        result, failed = evaluate(rows, name)
        summary[name] = result
        issues.extend(failed)
        c = result["counts"]
        print(name, "labels", c["total"], "raw", c["correct"], "accepted", c["accepted"],
              "false motion", c["false_motion"], "unguarded", c["unsafe_motion"],
              "median", result["latency_seconds"]["median"])
    (args.folder / "routing.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2))
    with (args.folder / "routing_issues.csv").open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=["file", "group", "index", "text", "label",
                                             "prediction", "final", "guard", "error"])
        writer.writeheader()
        writer.writerows(issues)


if __name__ == "__main__":
    main()
