"""Post-experiment joins and checks. This module is not imported by either planning engine."""

from collections import Counter
import re
from xml.etree import ElementTree as ET

from locked_r2 import checked, ROOT, R2, P
from paths46 import read, save, lines, C
from attribution import eligible, OK
from judge46 import load, objmap
from prefix46 import content_key, archived
from review46 import memory, stats
from score_pairs import EDIT_GROUPS, METRIC, MOVES, APPROACHES, summarize
from trace_audit import evidence


def join(left, right):
    for a, b in zip(left, right, strict=True):
        assert a["text"] == b["text"] and a["id"] == b["id"]
        yield a, b


def read_pair(name):
    return join(*(read(R2 / t / (name + ".json")) for t in APPROACHES))


def history():
    index = {x["id"]: x for x in read(R2 / "factorial.json")["results"]}
    out = []
    for a, b in read_pair("history"):
        r = dict(
            id=a["id"],
            text=a["text"],
            group=a["reference"] or "other",
            case=a["case"],
            turn=a["turn"],
            status=a["status"],
            eligible=eligible(a),
            denied=a["policy_denial"],
            source=a["source"],
            cohort=index.get(a["id"], {}).get("cohort"),
        )
        for t, x in zip(APPROACHES, [a, b], strict=True):
            tr = load(ROOT / x["proof"])["route"]
            r[t] = dict(
                lane=x["lane"],
                fast=x["lane"] == "edit",
                hit=x["alignment"] in OK,
                why=x["reason"],
                alignment=x["alignment"],
                domain=x["domain"],
                margin=x["margin"],
                top=x["top"],
                ms=x["ms"],
                semantic_ms=tr.get("semantic_ms"),
                plan=x["plan"],
                binding=x["binding"],
                proof=x["proof"],
            )
            if x["lane"] == "edit":
                assert eligible(x)
        assert (a["lane"] == "robot") == (b["lane"] == "robot") and a["plan"] == b["plan"]
        out.append(r)
    assert len(out) == 354 and sum(r["eligible"] for r in out) == 95
    return out


def robot():
    out = []
    archived = {x["id"]: x for x in read(P / "audit/primary-robot.json")}
    for a, b in read_pair("robot"):
        item = dict(
            id=a["id"],
            text=a["text"],
            group=a["bucket"],
            label=a["label"],
            category=a["category"],
            eligible=a["policy"] == "robot_task",
            expected=a["expected"],
        )
        previews = {}
        frozen_scores = {}
        for tag, row in zip(APPROACHES, [a, b], strict=True):
            r = load(ROOT / row["proof"])
            tr = r["route"]
            # Old V4.5 shadow classifier and its second candidate are never charged
            # to the main path. Repeatability runs also measure actual single calls.
            pred = tr["v46"]
            previews[tag] = pred.get("robot_preview")
            frozen_scores[tag] = {k: pred["gate"].get(k) for k in ["domain_scores", "scores"]}
            if previews[tag] is not None:
                assert not previews[tag]["executed"] and not previews[tag]["dispatchable"]
            v = row["v46"]
            assert not r["model_calls"] and not r["commits"] and tr["gate"]["lane"] != "edit"
            item[tag] = dict(
                fast=v["taken"],
                hit=v["ok"],
                why=v["reason"],
                operation=v["task"],
                errors=v["errors"],
                skill=v["skill"],
                params=v["params"],
                domain=v["domain"],
                semantic_ms=round(tr["semantic_ms"] - tr["comparison_ms"] + pred["semantic_ms"], 3),
                ms=round(
                    tr["semantic_ms"]
                    - tr["comparison_ms"]
                    + pred["semantic_ms"]
                    + pred.get("compile_ms", 0),
                    3,
                ),
                proof=row["proof"],
            )
        item["changed"] = a["v46"] != b["v46"]
        archived_raw = load(P / archived[a["id"]]["proof"])["route"]["v46"].get("robot_preview")
        item["preview_equal"] = previews["new"] == previews["old"]
        item["compared_preview"] = previews["new"] is not None
        item["preview_archive"] = previews["new"] == archived_raw
        item["domain_and_task_scores_equal"] = frozen_scores["old"] == frozen_scores["new"]
        item["diff_original"] = archived[a["id"]]["v46"] != b["v46"]
        out.append(item)
    assert len(out) == 150
    return out


def drift_evidence(raw, event, tag):
    """Check only actual additions on different initial states, never amend the session score."""

    def changes(before, after):
        old, new = objmap(before), objmap(after)
        added = sorted(new.keys() - old.keys())
        untouched = all(n in new and content_key(o) == content_key(new[n]) for n, o in old.items())
        return added, untouched, [dict(new[n], object_id_in_scene=None) for n in added]

    before = archived(raw, "before_scene.json")
    after = archived(raw, "scene.json")
    actual, archived_before = objmap(event["before"]), objmap(before)
    diff = sorted(
        i
        for i in set(actual) | set(archived_before)
        if content_key(actual.get(i)) != content_key(archived_before.get(i))
    )
    local = changes(event["before"], event["after"])
    history = changes(before, after)
    calls = []
    for step in evidence(tag, event):
        if step["stage"] != "task_understanding" or not step.get("evidence"):
            continue
        edit = (read(ROOT / step["evidence"]).get("expanded") or {}).get("scene_edit") or {}
        calls.append(dict(path=step["evidence"], edit=edit))
    removed = sorted(set(actual) - set(objmap(event["after"])))
    return dict(
        preexisting_diffs=diff,
        actual_additions=local[0],
        archived_additions=history[0],
        actual_removals=removed,
        calls=calls,
        slots=event["route"].get("slots"),
        unconfirmed_color_removal=bool(
            removed and event["route"].get("reason") == "unknown_color_evidence"
        ),
        same_addition_only=bool(
            local[0] and local[1] and history[1] and content_key(local[2]) == content_key(history[2])
        ),
    )


def continued():
    out = []
    archive = {row["id"]: row for row in lines(ROOT / "inputs/history.jsonl")}
    for a, b in read_pair("continuation"):
        assert a["criterion"] == b["criterion"]
        r = dict(
            id=b["id"],
            text=b["text"],
            group=b["reference"] or "prior",
            turn=b["turn"],
            eligible=b["criterion"] == "edit",
            batch=b["batch"],
            criterion=b["criterion"],
        )
        for tag, x in zip(APPROACHES, [a, b], strict=True):
            if x["failed_change"] or x["forbidden_change"]:
                raise AssertionError((tag, x["id"]))
            e = load(ROOT / x["proof"])["turns"][x["turn"] - 1]
            assert e["id"] == x["id"] and e["dup_ok"]
            direct = x["lane"] == "edit"
            r[tag] = dict(
                fast=direct,
                hit=bool(direct and x["correct"]),
                prestate_diff=drift_evidence(archive[x["id"]], e, tag)
                if x["prestate"] == "different" and r["eligible"]
                else None,
                why=x["reason"],
                semantic_ms=e["route"].get("semantic_ms"),
                receipt_ms=e["receipt_ms"],
                **{
                    k: x[k]
                    for k in [
                        "correct",
                        "status",
                        "lane",
                        "routes",
                        "prestate",
                        "agreement",
                        "context",
                        "changes",
                        "archived_changes",
                        "preview",
                        "commits",
                        "reply",
                        "gen",
                        "ms",
                        "proof",
                        "bound_color_agrees",
                    ]
                },
            )
        out.append(r)
    assert len(out) == 136 and sum(x["eligible"] for x in out) == 95
    return out


def dialogue():
    out = []
    for a, b in join(*(memory("round2/" + t + "/memory") for t in APPROACHES)):
        r = dict(
            id=a["id"], group=a["group"], steps=a["steps"], restart=a["restart"], new_task=a["new_task"]
        )
        for tag, item in zip(APPROACHES, [a, b], strict=True):
            data = load(ROOT / item["proof"])
            assert data["turns"][-1]["after"] == read(ROOT / data["public"])["scene"]
            assert all(x["dup_ok"] and not x["result"].get("executed") for x in data["turns"])
            r[tag] = {
                k: item[k]
                for k in [
                    "correct",
                    "errors",
                    "proof",
                    "observed",
                    "statuses",
                    "lanes",
                    "why",
                    "commits",
                    "times",
                    "intent",
                ]
            }
        out.append(r)
    assert len(out) == 40
    return out


def fast_stats(rows, tag):
    xs = [r[tag] for r in rows if r.get("eligible", True)]
    n = len(xs)
    kept = [x for x in xs if x["fast"]]
    a = len(kept)
    hits = sum(r["hit"] for r in xs)
    return dict(
        n=n,
        accept=a,
        hit=hits,
        coverage=hits / n,
        precision=hits / a if a else None,
        all=stats(x["ms"] for x in xs),
        fast_total=stats(x["ms"] for x in kept),
        fast_semantic=stats(x.get("semantic_ms") for x in kept),
        misses=Counter(str(x.get("why") or "unknown") for x in xs if not x["fast"]),
    )


def tests(name):
    p = ROOT / "regression" / name
    record = next(ET.parse(p).iter("testsuite")).attrib
    return {k: int(record[k]) for k in ("tests", "errors", "failures", "skipped")}


def compare_corpus(data):
    """Fold punctuation/case for the leakage check only, never for runtime parsing."""

    def equivalent(s):
        return re.sub(r"[\W_]+", "", s.casefold())

    training = {
        name: {equivalent(q) for q in read(path)}
        for name, path in {"old": C / "edited_training.json", "new": R2 / "training/labels.json"}.items()
    }
    result = {}
    for group in ("history", "edits", "fresh", "supplement"):
        rows = [x for x in data[group] if x.get("eligible", True)]
        unique = {r["text"] for r in rows}
        normalized = {equivalent(q) for q in unique}
        result[group] = dict(
            total=len(rows),
            verbatim=len(unique),
            normalized=len(normalized),
            old_train=len(normalized & training["old"]),
            new_train=len(normalized & training["new"]),
        )
    return result


def paired_timing(rows):
    strata = {}
    for label, subset in [
        ("both_fast", [r for r in rows if r["old"]["fast"] and r["new"]["fast"]]),
        ("newly_fast", [r for r in rows if not r["old"]["fast"] and r["new"]["fast"]]),
        ("lost_fast", [r for r in rows if r["old"]["fast"] and not r["new"]["fast"]]),
        ("both_slow", [r for r in rows if not r["old"]["fast"] and not r["new"]["fast"]]),
    ]:
        if not subset:
            continue
        rec = {
            "n": len(subset),
            "saved_ms": round(sum(r["old"]["ms"] - r["new"]["ms"] for r in subset), 3),
        }
        for t in APPROACHES:
            rec[t] = {
                metric: stats(r[t].get(metric) for r in subset)
                for metric in ["ms", "semantic_ms", "jev_ms", "editor_ms", "commit_ms", "receipt_ms"]
            }
        strata[label] = rec
    assert sum(x["n"] for x in strata.values()) == len(rows)
    return strata


def main():
    lock = checked()
    aud = R2 / "audit"
    data = dict(
        history=history(),
        robot=robot(),
        factorial=read(R2 / "factorial.json"),
        gates=read(aud / "boundary_probes.json"),
        continued=continued(),
        memory=dialogue(),
        fresh=read(aud / "fresh.json"),
        edits=read(aud / "edits.json"),
        ols=read(aud / "ols.json"),
    )
    data["supplement"] = read(aud / "supplement.json")
    assert len(data["supplement"]) == 40
    assert [len(data[k]) for k in ["fresh", "edits", "gates", "ols"]] == [260, 220, 200, 14]
    simple = [x for x in data["fresh"] if x["group"] in EDIT_GROUPS]
    assert len(simple) == 160
    scopes = dict(
        history=data["history"],
        continued=data["continued"],
        fresh=simple,
        edits=data["edits"],
        robot=data["robot"],
    )
    for group in [*EDIT_GROUPS, *MOVES, "move_robot", *METRIC, "guards"]:
        scopes[group] = [v for v in data["fresh"] if v["group"] == group]
    for group in ["add", "update_properties", "remove"]:
        scopes["history_" + group] = [x for x in data["history"] if x["group"] == group]
    for group in ["ordinary", "other", "visual"]:
        scopes["robot_" + group] = [x for x in data["robot"] if x["group"] == group]
    scopes["placement"] = scopes["absolute"] + scopes["relative"]
    scopes["move"] = scopes["move_absolute"] + scopes["move_relative"]
    scopes["supplement"] = data["supplement"]
    planned_adds = [x for x in data["edits"] if x["want"]["operation"] == "add"]
    scopes["prior_default"] = [
        x for x in planned_adds if x["want"]["reference"] == "table" and not x["want"].get("region")
    ]
    scopes["prior_region"] = [
        x for x in planned_adds if x["want"]["reference"] == "table" and x["want"].get("region")
    ]
    scopes["prior_relative"] = [x for x in planned_adds if x["want"]["reference"] != "table"]
    for group in EDIT_GROUPS:
        scopes["supplement_" + group] = [v for v in data["supplement"] if v["group"] == group]
    for name in ("edits", "fresh", "supplement"):
        for lang in ("zh", "en"):
            scopes[name + "_" + lang] = [x for x in scopes[name] if x["lang"] == lang]
    for op in ("add", "remove", "update_properties"):
        scopes["edits_" + op] = [x for x in data["edits"] if x["want"]["operation"] == op]
    dedup = {}
    for x in data["history"]:
        if x["eligible"]:
            dedup.setdefault(x["text"], []).append(x)
    by = {}
    for name, rows in scopes.items():
        v = [r for r in rows if r.get("eligible", True)]
        out = {}
        for tag in APPROACHES:
            out[tag] = fast_stats(v, tag)
            if "gen" in v[0][tag]:
                out[tag].update(summarize(v, tag))
        out["gained"] = [i["id"] for i in v if i["new"]["hit"] and not i["old"]["hit"]]
        out["lost"] = [i["id"] for i in v if not i["new"]["hit"] and i["old"]["hit"]]
        out["errors"] = {t: [i["id"] for i in v if i[t].get("correct") is False] for t in APPROACHES}
        out["duration_ratio"] = out["new"]["all"]["mean"] / out["old"]["all"]["mean"]
        out["paired"] = paired_timing(v)
        by[name] = out
    extras = dict(
        history_unique=dict(
            n=len(dedup),
            **{
                t: dict(
                    any_hit=sum(any(x[t]["hit"] for x in v) for v in dedup.values()),
                    all_hit=sum(all(x[t]["hit"] for x in v) for v in dedup.values()),
                )
                for t in APPROACHES
            },
        ),
        history_alignment={
            t: Counter(x[t]["alignment"] for x in data["history"] if x["eligible"]) for t in APPROACHES
        },
        robot_changed=[x["id"] for x in data["robot"] if x["changed"]],
        robot_different_archive=[x["id"] for x in data["robot"] if x["diff_original"]],
        probe_misroutes={t: [x["id"] for x in data["gates"] if x[t]["errors"]] for t in APPROACHES},
        probe_changed=[x["id"] for x in data["gates"] if x["old"]["lane"] != x["new"]["lane"]],
        continued_context={
            t: Counter(x["criterion"] for x in data["continued"] if x[t]["correct"]) for t in APPROACHES
        },
        ols_ok={t: sum(x[t]["correct"] for x in data["ols"]) for t in APPROACHES},
        memory_ok={t: sum(x[t]["correct"] for x in data["memory"]) for t in APPROACHES},
        memory_diffs={t: [x["id"] for x in data["memory"] if not x[t]["correct"]] for t in APPROACHES},
        sem_repeats=read(aud / "repeats.json") if (aud / "repeats.json").exists() else None,
        tests={
            n: tests(n + ".xml")
            for n in ["related", "revision", "isolated"]
            if (ROOT / "regression" / (n + ".xml")).is_file()
        },
    )
    data.update(summary=by, other=extras, freeze=lock, batch=ROOT.name)
    extras["corpus_overlap"] = compare_corpus(data)
    extras["trace"] = read(aud / "trace.json")["breakdown"]
    extras["robot_preview_counts"] = {
        k: sum(x[k] for x in data["robot"])
        for k in ("compared_preview", "preview_equal", "preview_archive", "domain_and_task_scores_equal")
    }
    extras["receipts"] = read(aud / "receipts.json")
    extras["memory_by_group"] = {
        group: {
            t: dict(
                n=len(rows),
                correct=sum(row[t]["correct"] for row in rows),
                failures=[row["id"] for row in rows if not row[t]["correct"]],
                elapsed=stats(sum(row[t]["times"]) for row in rows),
                first=stats(row[t]["times"][0] for row in rows),
                second=stats(row[t]["times"][1] for row in rows),
            )
            for t in APPROACHES
        }
        for group in [*dict.fromkeys(row["group"] for row in data["memory"]), "all"]
        for rows in [[row for row in data["memory"] if group == "all" or row["group"] == group]]
    }
    extras["surface_check"] = read(aud / "support.json")["summary"]
    extras["renumber"] = {k: v for k, v in read(aud / "renumber.json").items() if k != "rows"}
    extras["given_operation"] = {
        g: [
            {k: v.get(k) for k in ("id", "first", "gate", "reason", "matched")}
            for v in read(aud / ("oracle-" + g + ".json"))
        ]
        for g in ("edits", "fresh", "supplement")
    }
    extras["supplement_lock"] = read(R2 / "supplement.json")
    extras["holdout"] = read(R2 / "holdout.json")
    extras["initialization_fix"] = read(R2 / "initialization_fix.json")
    extra_cases = read(R2 / "dev/current.json")
    extras["development"] = {
        "total": len(extra_cases),
        "met": sum(x["passed"] for x in extra_cases),
        "missed": [x["text"] for x in extra_cases if not x["passed"]],
    }
    extras["training"] = read(R2 / "training/edit.json")
    extras["changes"] = data["factorial"]["changes"]
    extras["factorial_preflight"] = {
        g: read(aud / ("factorial-" + g + ".json"))["summary"] for g in ("edits", "fresh", "supplement")
    }
    save(aud / "all.json", data)
    save(
        ROOT / "report.json",
        dict(
            batch=ROOT.name,
            lock=lock,
            measurements=by,
            additional=extras,
            factorial=data["factorial"]["counts"],
            records="round2/audit/all.json",
        ),
    )
    for name, item in by.items():
        print(
            name,
            *[
                f"{t}: {item[t]['hit']}/{item[t]['accept']}/{item[t]['n']} ({item[t].get('final', '-')})"
                for t in APPROACHES
            ],
            item["lost"],
        )
    return data


if __name__ == "__main__":
    main()
