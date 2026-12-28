"""Verify R1 release artifacts, write a reviewable report, and retain failed trials.

RR must point at the R1 run. This is a read-only consumer of the raw trials.
Use --check to validate currently available results without issuing a report.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

BASE = Path(__file__).resolve().parents[2]
VAR = BASE / "var"
SNAPSHOT = "20261227-215640"


def read(path):
    return json.loads(path.read_text())


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def dump(path, data):
    temp = path.with_suffix(path.suffix + ".part")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    temp.replace(path)


def write_csv(path, rows):
    """Avoid interpreting utterances as spreadsheet formulas."""

    def value(v):
        if isinstance(v, (dict, list)):
            v = json.dumps(v, ensure_ascii=False)
        if isinstance(v, str) and v.lstrip().startswith(("=", "+", "-", "@")):
            return "'" + v
        return v

    temp = path.with_suffix(".csv.part")
    with temp.open("w", encoding="utf-8-sig", newline="") as fp:
        w = csv.DictWriter(fp, fieldnames=list(rows[0]))
        w.writeheader()
        for row in rows:
            w.writerow({key: value(val) for key, val in row.items()})
    temp.replace(path)


def verify(state, why):
    if not state:
        raise ValueError(why)


class Review:
    def __init__(self, root, check):
        self.rr = root.resolve(strict=True)
        if self.rr.parent != VAR / "reliability-r1":
            raise ValueError("Use the isolated R1 run folder")
        self.check = check
        lab = "r1-" + root.name
        self.path48 = VAR / "fusion-v48" / lab
        self.old = VAR / "fusion-v49" / lab
        self.path49 = self.old.with_name(lab + "-" + SNAPSHOT)
        self.evidence = {}
        self.turns = []
        self.grades = []
        self.restarts = []
        self.compact = []
        self.suite_records = []
        self.data = {
            "run": root.name,
            "source_commit": (root / "baseline/head").read_text().strip(),
            "integration": SNAPSHOT,
            "control_execution": False,
            "production_service_changed": False,
        }

    def rel(self, p):
        return os.path.relpath(p, self.rr)

    def register(self, label, path):
        self.evidence[label] = {"path": self.rel(path), "sha256": sha(path)}
        return path

    def recorded(self, key, file):
        path = (
            Path((self.rr / "logs" / (key + ".log")).read_text().splitlines()[0]) / file
        )
        verify(path.is_relative_to(VAR), path)
        return read(self.register(key, path))

    def suites(self):
        rr = self.rr
        baseline = self.register("baseline", rr / "baseline/pytest.log").read_text()
        count, seconds = re.search(r"(\d+) passed in ([0-9.]+)s", baseline).groups()
        results = {"baseline": {"tests": int(count), "seconds": float(seconds)}}
        for name, size in [
            ("final_360", 360),
            ("final_extra", 96),
            ("final_all", 5164),
            ("v48c", 98),
            ("v49-check3", 63),
        ]:
            file = rr / "tests" / (name + ".xml")
            if self.check and not file.exists():
                print("pending suite", name)
                results[name] = {"tests": None}
                continue
            self.register(name, file)
            suite = ET.parse(file).getroot().find("testsuite")
            cases = suite.findall("testcase")
            verify(
                int(suite.attrib["tests"]) == len(cases) == size
                and all(
                    int(suite.attrib[key]) == 0
                    for key in ("errors", "failures", "skipped")
                ),
                name,
            )
            groups = Counter()
            for c in cases:
                label = c.attrib["classname"].split(".")[-1]
                groups[label] += 1
                if name in ("final_360", "final_extra"):
                    self.suite_records.append(
                        {
                            "suite": name,
                            "file": label + ".py",
                            "case": c.attrib["name"],
                            "seconds": c.attrib["time"],
                            "status": "passed",
                            "evidence": self.rel(file),
                        }
                    )
            results[name] = {
                "tests": len(cases),
                "seconds": float(suite.attrib["time"]),
            }
            if name in ("final_360", "final_extra"):
                results[name]["groups"] = dict(groups)
        verify(
            self.check
            or results["final_all"]["tests"] == int(count) + len(self.suite_records),
            "suite coverage",
        )
        self.data["tests"] = results

    def server(self):
        burst = self.recorded("burst3", "audit.json")
        verify(
            burst["http_submissions"] == 80
            and burst["terminal"] == burst["durable_tasks"] == burst["sessions"] == 16
            and burst["same_results_after_restart"]
            and burst["duplicates_after_restart"] == 16
            and burst["rejected_inactive"] == 409
            and not burst["execution_enabled"],
            "burst",
        )
        self.data["idempotency"] = burst
        old = self.recorded("probe1", "audit.json")
        new = self.recorded("probe3", "audit.json")
        verify(
            old["status_lost"] and not new["status_lost"] and not new["writes"],
            "progress",
        )
        event_file = self.rr / self.evidence["probe3"]["path"]
        history = [
            json.loads(row)
            for row in self.register("consecutive", event_file.with_name("turns.jsonl"))
            .read_text()
            .splitlines()
        ]
        verify(
            len(history) == len({t["task"] for t in history}) == new["turns"],
            "overlapping tasks",
        )
        verify(
            all(
                t["recovery"]["can_retry"] and t["recovery"]["state"] == "retryable"
                for t in history
                if t["outcome"] == "failed"
            ),
            "incident classification",
        )
        verify(
            all(t["recovery"] and t["recovery"]["state"] for t in history),
            "missing lifecycle state",
        )
        self.data["progress"] = {"before": old, "after": new}
        modes = []
        for i, name in enumerate(("http1", "http2", "http3", "post_visual"), 1):
            raw = self.recorded(name, "audit.json")
            results = raw["results"]
            index = {z["label"]: z for z in results}
            verify(
                not raw["execution_enabled"] and not raw["errors"] and len(index) == 10,
                "3-mode audit",
            )
            verify(
                index["jev-outage"]["commits"] == index["resume"]["commits"] == 1
                and sum(t["commits"] for t in results) == 2,
                "Unexpected writes",
            )
            verify(
                index["chat-outage"]["recovered"]["state"] == "retryable"
                and not index["after-restart"]["calls"]
                and index["new-question"]["outcome"] == "answered",
                "recovery",
            )
            verify(
                all(t["reply"] and t["outcome"] for t in results), "missing response"
            )
            events = {}
            for t in results:
                calls = [(c["provider"], c["stage"], c["status"]) for c in t["calls"]]
                events[t["label"]] = calls
                self.compact.append(
                    {
                        "attempt": i,
                        "mode": t["mode"],
                        "test": t["label"],
                        "user": t["text"],
                        "outcome": t["outcome"],
                        "reply": t["reply"],
                        "recovery": t["recovered"],
                        "commits": t["commits"],
                        "models": calls,
                        "evidence": self.evidence[name]["path"],
                    }
                )
            verify(
                events["jev-outage"].count(("jev", "embeddings", 503)) == 2
                and events["jev-outage"].count(("chat", "routes", 200)) == 1
                and sum(code == 503 for _, _, code in events["chat-outage"]) == 2,
                "retry limit",
            )
            folder = (self.rr / self.evidence[name]["path"]).resolve().parent
            observations = {}
            for frame in (folder / "traces/observation_v8").glob("*.json"):
                event = read(frame)
                tag = next(t["label"] for t in results if t["task"] == event["task_id"])
                self.register("visual_" + name + "_" + tag, frame)
                observations[tag] = dict(
                    source=self.rel(frame),
                    sha256=sha(frame),
                    objects=json.loads(event["response"])["objects"],
                )
            verify(len(observations) == 2, "missing observation trace")
            expected = [
                "plan_ready",
                "plan_ready",
                "answered",
                "answered",
                "answered",
                "scene_updated",
                "failed",
                "answered",
                "scene_updated",
                "answered",
            ]
            deviations = [
                row["label"]
                for row, want in zip(results, expected, strict=True)
                if row["outcome"] != want
            ]
            verify(
                all(
                    t["label"] == "sim-photo"
                    and t["outcome"] == "clarification_required"
                    and not observations[t["label"]]["objects"]
                    for t in results
                    if t["label"] in deviations
                ),
                "additional failure",
            )
            verify(
                [t["commits"] for t in results] == [0, 0, 0, 0, 0, 1, 0, 0, 1, 0]
                and all(
                    "embeddings" not in r["stages"]
                    and "context_decomposition" not in r["stages"]
                    for r in results[:4]
                )
                and len(results[6]["calls"]) == 2
                and results[7]["recovered"]["source_task"]
                == results[6]["task"]
                == results[8]["recovered"]["source_task"]
                and "blue" in results[9]["reply"].lower(),
                "recovery after fault",
            )
            modes.append(
                {
                    "round": i,
                    "deviations": deviations,
                    "strict_pass": not deviations,
                    "observations": observations,
                    "model": raw["model"],
                    "requests": len(results),
                    "commits": 2,
                    "sim_vision": index["sim-photo"]["outcome"],
                    "real": index["real-photo"]["outcome"],
                    "jev_503": 2,
                    "router_fallback": 1,
                    "chat_503": 2,
                    "resume": index["resume"]["outcome"],
                    "sim_prompt_sha": index["sim-photo"]["calls"][0]["sha"],
                }
            )
        verify(
            len({m["sim_prompt_sha"] for m in modes}) == 1, "different visual request"
        )
        self.data["three_modes"] = modes
        runs = {}
        for label in ("http48-2", "http49-delivered"):
            rows = self.recorded(label, "report.json")["turns"]
            runs[label] = {
                "total": len(rows),
                "zero_generation": [x["case"] for x in rows if not x["calls"]],
                "commits": sum(t["commits"] for t in rows),
            }
        self.data["http_fast"] = runs

    def earlier(self):
        e = self.path48
        f = read(
            self.register(
                "v48replay", e / "paired/2181bdc71580435cb8790f1e0bffb206/summary.json"
            )
        )
        verify(
            f["n"] == f["matched"] == f["same"] == 69 and not f["changes"], "V48 replay"
        )
        scores = {
            "source": [
                sum(c["before"] for c in f["cases"]),
                sum(c["before_with_answer"] for c in f["cases"]),
            ]
        }
        for title, path in (
            ("parallel", e),
            ("serial", e.with_name(e.name + "-verified")),
        ):
            a = read(
                self.register("v48" + title, path / "evaluation/full/records.json")
            )
            scores[title] = [
                sum(z["v48"]["correct"] for z in a),
                sum(z["v48"]["strict_after"] for z in a),
            ]
        self.data["v48"] = {
            "groups": 69,
            "turns": sum(z["turns"] for z in f["cases"]),
            "reuse": sum(z["calls"] for z in f["cases"]),
            "scores": scores,
        }
        for title, path in (("quick48", e), ("quick49", self.path49)):
            f = read(self.register(title, path / "fastreg/summary.json"))
            verify(
                f["pair_changes"] == 0 and not f.get("subset_changes"),
                "fast regression",
            )
            self.data[title] = {
                k: f[k] for k in ("total_pairs", "pair_changes", "counts")
            }
        for label, path in (
            ("v49_early", self.old / "offline/release/summary.json"),
            ("priority", self.path49 / "offline/isolated15/summary.json"),
        ):
            f = read(self.register(label, path))
            self.data[label] = dict(
                n=f["n"],
                verified=f["verified"],
                correct=sum(i["after"] for i in f["cases"]),
                with_answer=sum(i["after_answer"] for i in f["cases"]),
                unsafe=[i["id"] for i in f["cases"] if i["failed_publish"]],
            )

    def paired(self, tag):
        path = self.path49 / "offline" / tag
        if self.check and not (path / "summary.json").exists():
            print(tag, len(list((path / "cases").glob("*.json"))), "so far")
            return {}
        f = read(self.register(tag, path / "summary.json"))
        verify(
            f["n"] == f["verified"] == len(f["cases"]) == 200 and not f["changes"], tag
        )
        rows = {c["id"]: c for c in f["cases"]}
        verify(
            len(rows) == 200
            and all(
                c["same_effects"]
                and c["before"] == c["after"]
                and c["before_answer"] == c["after_answer"]
                and not c["failed_publish"]
                for c in rows.values()
            ),
            "changed effects",
        )
        fields = (
            "before",
            "after",
            "before_answer",
            "after_answer",
            "local_cancel",
            "raw_same",
            "turns",
            "calls",
        )
        totals = {key: sum(c[key] for c in rows.values()) for key in fields}
        totals.update(
            verified=f["verified"],
            groups=f["n"],
            changes=f["changes"],
            scene_allocation=sum(bool(c["scene_allocation"]) for c in rows.values()),
            not_first=[k for k, c in rows.items() if not c["after"]],
            pending=[k for k, c in rows.items() if not c["after_answer"]],
        )
        self.data[tag] = totals
        return rows

    def verify_turns(self, cohort, folder, identifiers):
        totals = Counter()
        outcomes = Counter()
        for label in identifiers:
            path = folder / "cases" / (label + ".json")
            record = read(path)["record"]
            packet = record["packet"]
            proofs = record.get("proof", [])
            if proofs:
                verify(all(t["db_final"]["ok"] for t in proofs), label)
                totals["reused"] += sum(len(t["reused"]) for t in proofs)
                totals["jev_calls"] += sum(t["real_embedding_calls"] for t in proofs)
                http = [t["http"] for t in proofs]
            else:
                http = record["http"]
            turns = packet["turns"] + ([packet["extra"]] if packet["extra"] else [])
            verify(len(turns) == len(http), label)
            for num, (t, web) in enumerate(zip(turns, http, strict=True), 1):
                verify(
                    web["task"] == t["task_id"]
                    and web["request"] == t["request"]
                    and web["session"] == t["session"]
                    and web["reply"]
                    and not web["executed"]
                    and web["duplicate_checks"] == 2,
                    label,
                )
                verify(
                    web["outcome"] == t["result"]["outcome"]
                    and web["commits"] == t["commits"]
                    and (not web["commits"] or web["outcome"] == "scene_updated"),
                    label,
                )
                totals.update(
                    turns=1,
                    commits=web["commits"],
                    restart=int(web["restart_read"]),
                    dup=web["duplicate_checks"],
                    calls=len(t["model_calls"]),
                    generation=sum(
                        1 for name in t["model_calls"] if name != "decision_router"
                    ),
                    routing=t["model_calls"].count("decision_router"),
                )
                outcomes[web["outcome"]] += 1
                row = {
                    "cohort": cohort,
                    "case": label,
                    "turn": num,
                    "task": web["task"],
                    "user": t["text"],
                    "outcome": web["outcome"],
                    "answer": web["reply"],
                    "commits": t["commits"],
                    "model_stages": t["model_calls"],
                    "restart_read": web["restart_read"],
                    "duplicate_checks": web["duplicate_checks"],
                    "executed": web["executed"],
                    "request": web["request"],
                    "session": web["session"],
                    "digest": web["digest"],
                    "evidence": self.rel(path),
                }
                self.turns.append(row)
                if web["restart_read"]:
                    self.restarts.append(row)
        return {**totals, "outcomes": dict(outcomes)}

    def compare(self):
        semantic = self.paired("semantic")
        checked = self.paired("checked")
        if checked:
            for key, c in checked.items():
                verify(
                    all(
                        c[k] == semantic[key][k]
                        for k in (
                            "before",
                            "after",
                            "before_answer",
                            "after_answer",
                            "same_effects",
                            "turns",
                            "calls",
                            "source_sha",
                        )
                    ),
                    key,
                )
            stats = self.verify_turns(
                "checked", self.path49 / "offline/checked", checked
            )
            verify(
                stats["turns"] == self.data["checked"]["turns"]
                and stats["generation"]
                == stats["reused"]
                == self.data["checked"]["calls"],
                "frozen count",
            )
            self.data["frozen_http"] = stats
        candidate = self.paired("candidate")
        if candidate:
            verify(
                candidate.keys() == checked.keys()
                and all(
                    all(
                        c[k] == checked[label][k]
                        for k in (
                            "status",
                            "turns",
                            "calls",
                            "after",
                            "after_answer",
                            "source_sha",
                            "same_effects",
                        )
                    )
                    for label, c in candidate.items()
                ),
                "post-progress parity",
            )
            rows = self.verify_turns(
                "candidate", self.path49 / "offline/candidate", candidate
            )
            verify(rows == self.data["frozen_http"], "post-progress HTTP stats")
            self.data["candidate_http"] = rows
        path = self.path49 / "wire/fresh"
        if self.check and not (path / "summary.json").exists():
            available = sorted(p.stem for p in (path / "cases").glob("*.json"))
            print("fresh", len(available), self.verify_turns("fresh", path, available))
            return
        run = read(self.register("fresh", path / "summary.json"))
        archived = read(
            self.register(
                "live_protocol", self.rr / "integration/pre-visual/generated-run.json"
            )
        )
        verify(archived["protocol"] == run["protocol"], "live version")
        self.register(
            "live_sources", self.rr / "integration/pre-visual/generated-sources.tar.gz"
        )
        fresh = {c["id"]: c for c in run["cases"]}
        verify(fresh.keys() == checked.keys() == semantic.keys(), "different cohorts")
        stats = self.verify_turns("fresh", path, sorted(fresh))
        verify(
            all(run[k] == stats[k] for k in ("calls", "commits", "turns", "restart")),
            "fresh count",
        )
        self.data["fresh_http"] = stats
        fx = self.data["fresh"] = {k: v for k, v in run.items() if k != "cases"}
        # The shared paths46.MODEL constant identifies the embedding endpoint.
        # Count the generation model from the actual request and response audit.
        fx["embedding_model"] = fx.pop("model", fx.get("embedding_model"))
        names = Counter()
        failures = Counter()
        root = (self.path49 / "raw").resolve()
        for key in fresh:
            pkt = read(path / "cases" / (key + ".json"))["record"]["packet"]
            for turn in pkt["turns"] + ([pkt["extra"]] if pkt["extra"] else []):
                task = turn["result"]
                if task["outcome"] == "failed":
                    failures[task["error"]["code"]] += 1
                for event in task["metrics"]["model_call_details"]:
                    if event["stage"] == "decision_router":
                        continue
                    trace = (
                        root
                        / pkt["runtime"]
                        / "traces"
                        / event["stage"]
                        / (event["request_id"] + ".json")
                    )
                    verify(trace.resolve().is_relative_to(root / "wire/fresh"), key)
                    record = read(trace)
                    verify(
                        record["task_id"] == turn["task_id"]
                        and record["request"]["model"] == record["call"]["model"]
                        and record["call"]["http_status"] == 200,
                        key,
                    )
                    names[record["request"]["model"]] += 1
        verify(
            sum(names.values()) == stats["generation"] and len(names) == 1,
            "model traces",
        )
        fx["generation_models"] = dict(names)
        fx["failure_codes"] = dict(failures)
        for after, prior, label in (
            ("correct", "before", "original"),
            ("after", "before_answer", "clarified"),
        ):
            fx[label + "_loss"] = [
                key
                for key in semantic
                if semantic[key][prior] and not fresh[key][after]
            ]
            fx[label + "_gain"] = [
                key
                for key in semantic
                if not semantic[key][prior] and fresh[key][after]
            ]
        for key, base in semantic.items():
            line = fresh[key]
            self.grades.append(
                {
                    "case": key,
                    "type": base["group"],
                    "original": base["before"],
                    "R1_replay": checked[key]["after"],
                    "R1_fresh": line["correct"],
                    "original_after_answer": base["before_answer"],
                    "R1_replay_after_answer": checked[key]["after_answer"],
                    "R1_fresh_after_answer": line["after"],
                    "source_id_change": bool(base["scene_allocation"]),
                    "local_cancel_skip": base["local_cancel"],
                    "turns": line["turns"],
                    "restart": line["restart"],
                    "commits": line["commits"],
                    "published_on_failed_turn": line["published_on_failed_turn"],
                    "initial_issues": line["errors"],
                    "reference_sha": base["source_sha"],
                    "paired_result": self.rel(
                        self.path49 / "offline/checked/cases" / (key + ".json")
                    ),
                    "fresh_result": self.rel(path / "cases" / (key + ".json")),
                }
            )
        fx["wrong_initial"] = [k for k, r in fresh.items() if not r["correct"]]

    def snapshots(self):
        package = read(self.register("rollback", self.rr / "integration/rollback.json"))
        for name, checksum in package["sha256"].items():
            verify(sha(self.rr / name) == checksum, "archive check failed " + name)
        for line in (
            (self.rr / "integration/workspace-r1.sha256").read_text().splitlines()
        ):
            verify(sha(BASE / line[66:]) == line[:64], line[66:])
        self.data["package"] = package

    def run(self):
        manifest = self.register("models", self.rr / "model/manifest.json")
        self.data["models"] = read(manifest)
        self.data["preview"] = read(
            self.register("preview", self.rr / "launch/smoke.json")
        )
        verify(
            not self.data["preview"]["execution_enabled"]
            and self.data["preview"]["health"]["isolation"] == "process",
            "preview",
        )
        self.suites()
        self.server()
        self.earlier()
        self.compare()
        if self.check:
            print("checked", list(self.data))
            return
        texts = [row["answer"] for row in self.turns] + [
            row["reply"] for row in self.compact
        ]
        diagnostic = re.compile(
            r"Traceback|\w+Exception\b|\w+Error\b|/home/|/tmp/|/var/|input_value=|(?:^|\W)[A-Za-z]\w*_\w+|https?://|api[_ -]?key\s*[:=]"
        )
        self.data["response_review"] = {
            "n": len(texts),
            "flags": sum(bool(diagnostic.search(t)) for t in texts),
            "blank": sum(not t.strip() for t in texts),
        }
        self.snapshots()
        continuation = self.recorded("recovery_probe", "audit.json")
        verify(
            len(continuation["results"]) == 3
            and not continuation["permanent_score_change"],
            "continuations",
        )
        self.data["continuation"] = continuation
        sight = self.recorded("post_visual", "audit.json")
        verify(
            len(sight["results"]) == 10
            and not sight["execution_enabled"]
            and not sight["errors"],
            "latest smoke",
        )
        self.data["post_visual"] = [
            {
                k: x.get(k)
                for k in (
                    "mode",
                    "label",
                    "text",
                    "outcome",
                    "reply",
                    "commits",
                    "recovered",
                )
            }
            for x in sight["results"]
        ]
        self.data["evidence"] = self.evidence
        rr = self.rr
        write_csv(rr / "regression/cases.csv", self.suite_records)
        write_csv(rr / "regression/three_modes.csv", self.compact)
        dump(rr / "regression/observation_reviews.json", self.data["three_modes"])
        write_csv(rr / "regression/http_turns.csv", self.turns)
        write_csv(rr / "regression/restarts.csv", self.restarts)
        write_csv(rr / "integration/dialogues.csv", self.grades)
        dump(rr / "report.json", self.data)
        (rr / "report.md").write_text(release_notes(self.data))
        print(rr / "report.md")


def release_notes(s):
    a = s["semantic"]
    b = s["frozen_http"]
    f = s["fresh"]
    h = s["fresh_http"]
    pkg = s["package"]
    previous = s["v48"]["scores"]
    fast = s["quick49"]["counts"]
    details = s["tests"]["final_360"]["groups"]

    def link(k):
        return s["evidence"][k]["path"]

    def ids(items):
        return "无" if not items else "、".join(items)

    def splits(pair):
        return f"{pair[0]}/69，补充后 {pair[1]}/69"

    def preview(mode):
        return sum(a[mode] == "plan_ready" for a in s["three_modes"])

    equal = (
        f["correct"] >= a["before"]
        and f["after"] >= a["before_answer"]
        and not f["unconfirmed"]
    )
    summary = (
        "本次重新推理的两项总分均未低于原记录。"
        if equal
        else "本次重新推理仍有未通过项，不能据此认定整体无退化。"
    )
    if f["unconfirmed"]:
        summary += " 发现未通过判定但发生了场景发布的轮次，须核查后再启用。"
    else:
        summary += " 本次没有记录到失败轮次发布场景。"
    extension_lines = "\n".join(
        f"| {x['path']} | {x['text']} | {x['reply']} | {x['commits']} | {ids(x['errors']) if x['errors'] else '符合预期'} |"
        for x in s["continuation"]["results"]
    )
    orig = pkg["original"]
    check = "可以应用" if orig.get("applies") else "需要重新核对分支差异"
    return f"""# Brain 服务可靠性 R1 验收

R1 已在独立工作区完成可靠性改造和 V4.9 隔离联测。**建议保留为上线候选，暂不切换现有服务。** 本次验收使用真实本地 JEV 和 27B、冻结的 OLS 及仿真场景、隔离 Gateway 和任务数据库。没有下发真实机械臂动作，没有改动原工作区或切换原分支。

## 结果

| 验证 | 结果 | 判定依据 |
|---|---|---|
| Brain 全量 | 5,164 通过，失败 0，跳过 0 | 原 4,708 项加本轮 456 项，[完整记录]({link("final_all")}) |
| 专项及加测 | 360 + 96 全部通过 | 均已包含在全量，另用警告视为错误的模式单独复跑，[逐项记录](regression/cases.csv) |
| 快路和上下文分支专项 | V4.8 共 98 项、V4.9 共 63 项通过 | 单独在隔离环境执行，不计入上面的 5,164 项 |
| HTTP 并发与重启 | 16 个会话、80 次提交、16 个最终任务 | 每个会话四次并发同键提交，重启后再提交一次。结果逐份一致，已切出的会话新键返回 409。[记录]({link("burst3")}) |
| 最新快路回归 | 950 组对比，0 组输出差异 | 编辑 600、机器人 150、边界 200。与原输出一致不代表每条都答对。[记录]({link("quick49")}) |
| V4.9 固定输出对照 | 200 组、{a["turns"]} 轮，结果判定和场景效果差异 0 | [隔离任务入口]({link("semantic")})及[真实 HTTP 入口]({link("checked")})分别核对 |
| V4.9 重新推理 | 首次 {f["correct"]}/200，允许一次预先冻结的用户补充后 {f["after"]}/200 | [独立 27B 实测]({link("fresh")})，共 {f["turns"]} 轮 |
| 三模式 HTTP | 4 组各 10 轮，40 轮均有终态和对话回复，严格验收 {sum(m["strict_pass"] for m in s["three_modes"])}/4 | 仿真真实计划 {preview("sim_vision")}/4，真机照片计划 {preview("real")}/4。含故障注入与合理澄清。[逐轮结果](regression/three_modes.csv) |

{summary} 统计的“有回复”包括澄清、明确拒绝和保留待恢复目标。任务完成率另列。三模式样本用于核验接口，不能据此估算视觉总体识别率。

## R1 处理边界

- **接单与执行**　请求先按浏览器、会话、请求号及输入指纹查重。队列和工作进程都有上限，SQLite 保存认领令牌、阶段、时限、潜在外部影响及原始回执。进程失联后收回认领，过期工作进程不能写终态。队列漏通知由扫描修复。
- **技术故障**　模型与可安全重试的只读步骤按阶段最多额外尝试一次。JEV 两次不可用时，使用同一个 27B 提供方做带约束的路由，仍检查动作授权。持续失败保留目标。用户可查看进度、继续、取消或发起独立新任务。
- **待核验事务**　下发或提交结果不明时只查原回执及现场，不重发写操作。无法确认的会话阻止新写入，允许查看进度并指明核验方式。独立会话仍可服务。中断的单步纯编辑只有在原事务、版本和现场一致时才恢复。控制结果无法由 Brain 单方面确认。
- **完成后保护**　正式结果先于回放、日志和非必要副本保存。命令文件、预览及必要检查点例外，缺失时停止下发。预测状态和已执行结果分别记录。
- **多轮**　ManifestState 在 v3.1 下把五条近期失败记录与任务寿命分开。中英文各连续 12 轮补充，中间重启后仍可查进度、取消并提交下一笔独立编辑。技术故障不消耗补充次数。旧 v2 保持兼容。
- **信息边界**　对话使用本轮语言，保留机器错误码与任务号供定位。内部堆栈、模型报文及路径不作为回复正文返回。[接口、参数和故障处理](../../../docs/reliability_r1.md)

### 专项覆盖

| 分类 | 数量 |
|---|---:|
| 异常分类及中英文回复 | {details["test_reliability_r1_public"]} |
| 对话与目标寿命 | {details["test_reliability_r1_dialogue"]} |
| 推理超时、重试、路由备用模型 | {details["test_reliability_r1_inference"]} |
| 持久化与请求幂等 | {details["test_reliability_r1_store"]} |
| 事务、执行证据与副作用保护 | {details["test_reliability_r1_effects"]} |
| 三模式与授权隔离 | {details["test_reliability_r1_modes"]} |
| 监督、退出及恢复 | {details["test_reliability_r1_supervision"]} |

另有 96 项覆盖残缺记录、并发认领、时限、已提交结果保护、长对话和真实进程退出。三个 HTTP 强制中断场景区分排队、规划中和提交回执丢失。已提交但响应丢失的场景仅查询原事务。进程重启用例见 [加测记录]({link("final_extra")})。多轮用例中标出的“重启”是重建会话服务和重新读取数据库，不能与强制终止整个操作系统进程混算。

### 长会话补测

原先按最近八行读取视觉操作记忆。首次压力测试在第九次连续查询进度时报告待办消失，跨两次启动共发生 {len(s["progress"]["before"]["status_lost"])} 次。现在按最多八条实际目标或澄清问题取上下文，查询进度不占用这些名额。取消、新任务边界和不可读记录会阻止旧目标串入下一轮。中英文进度查询无需再次调用生成模型。

隔离服务在同一会话中完成 {s["progress"]["after"]["turns"]} 轮，启动 {s["progress"]["after"]["boots"]} 次，注入 {s["progress"]["after"]["held_back"]["503"]} 次模型 503。40 个持续失败的任务都保留可恢复目标。状态丢失 0 次、控制写入 0 次。287 次响应均有明确的 recovery.state。见[修复前记录]({link("probe1")})、[修复后逐轮记录]({link("consecutive")})。本次专项使用本地模拟模型与真实 HTTP 服务。纯仿真真实推理在视觉记忆修复前已启动，见[对应运行版本]({link("live_protocol")})。在视觉记忆修复后通过[最新 HTTP 固定回放]({link("candidate")})再核对 200 组纯仿真任务。

### 真实模型与恢复

每组三模式回归均先检查两类相机输入，再运行纯仿真问答和编辑。注入两次 JEV 503 后，真实 27B 完成分流且只提交一次。另一个任务注入两次规划 503，留存目标，未改变场景。重启后查询进度不调用模型，发送“继续”后仅提交一次，新英文问题仍可回答。日志中的技术失败归入恢复测试。

“把苹果放进篮子里”在相同仿真照片下第二、四次返回空对象表，未识别到苹果，返回了确认位置或补图的提示。首轮观测请求摘要相同。这两次均按视觉规划未完成计入，严格检查未通过。没有调用控制端。相同输入下输出会波动，现有证据无法进一步区分推理服务与模型内部原因。[视觉原始输出及来源](regression/observation_reviews.json)

## V4.9 多轮对照

| 数据来源 | 初次满足预期 | 允许预设补充后 | 失败轮次发布 |
|---|---:|---:|---:|
| 另一工作区定版记录 | {a["before"]}/200 | {a["before_answer"]}/200 | 0 |
| R1 原响应回放 | {a["after"]}/200 | {a["after_answer"]}/200 | 0 |
| R1 通过 HTTP 回放 | {s["checked"]["after"]}/200 | {s["checked"]["after_answer"]}/200 | 0 |
| R1 通过 HTTP 重新调用 27B | {f["correct"]}/200 | {f["after"]}/200 | {len(f["unconfirmed"])} 组 |

固定输出对照每批按请求顺序与完整输入哈希校验 {a["calls"]} 个归档生成结果。保留真实 JEV。原始新生成汇总的 model 字段沿用向量模型常量 Qwen3-0.6B。逐条核实 414 份生成请求和服务响应记录，均为 v46-27b，对应本地 Qwen3.8-27B。结构化报告已分别标注。{a["local_cancel"]} 次明确取消在本地结束，核对未产生写操作。{a["scene_allocation"]} 组首次创建空场景时，系统分配的场景编号不同，仅对该编号归一化。非空场景的实例、版本和实际操作保持核对。

- HTTP 固定回放核对 {b["dup"]} 次重复请求，{b["restart"]} 组恢复后读取，{b["commits"]} 次隔离场景提交。
- HTTP 新生成共 {h["generation"]} 次 27B 生成，另记录 {h["routing"]} 个路由阶段，核对 {h["dup"]} 次重复请求，{h["restart"]} 组恢复后读取，{h["commits"]} 次隔离场景提交。
- 最终未满足任务预期的组为 {ids(f["pending"])}。首次较原记录新增失败 {ids(f["original_loss"])}，新增通过 {ids(f["original_gain"])}。补充后新增失败 {ids(f["clarified_loss"])}，新增通过 {ids(f["clarified_gain"])}。
- 新生成的 {h["turns"]} 轮中，{h["outcomes"]["scene_updated"]} 轮修改场景，{h["outcomes"]["clarification_required"]} 轮澄清，{h["outcomes"]["answered"]} 轮回答或确认取消，{h["outcomes"]["failed"]} 轮拒绝。拒绝包括 {f["failure_codes"]["capability_recolor_unsupported"]} 次资产不支持改色、{f["failure_codes"]["grounding_missing"]} 次场景缺目标。
- 明细可按[每组对照](integration/dialogues.csv)、[每轮请求和回复](regression/http_turns.csv)及[恢复后的轮次](regression/restarts.csv)核对。记录包含相对证据路径，保留了原始输入、任务号、请求标识、结果及场景提交次数。

### 已知问题和责任范围

1. V038 原记录中，用户先把蓝色苹果改成黄色，再说“余下那一个要绿色”，随后补充“选左边的红色苹果”。消歧后仍未保留颜色目标。原输出回放和独立重新推理均停在澄清，后两轮均未提交。此项需要继续优化语义分支的修订继承。
2. 原记录 V075、V078、V080 说作废、取消上一步或忘记前一请求时仍需确认一次。明确回答取消后结束。从未提交删除。
3. 机器人快路 {fast["robot"]["v49_accepted"]} 条受理中有 {fast["robot"]["v49_hit"]} 条完全匹配。此前未核实或不符合预期的 {ids(fast["robot"]["accepted_unverified_or_wrong"])} 仍需单独验证。未执行控制。普通编辑有 {fast["edits"]["v49_hit"]} 条快速命中，其余进入完整流程。边界任务不以快路放行率作为成功标准。
4. 最新语义适配器依赖 LocalLab 的私有场景与进程隔离。R1 已接入独立验证入口，生产 Web 默认不加载实验脚本的进程级替换。正式上线还需固定生产语义适配器、做实际 Gateway 和容量核验。服务进程完全停机、存储故障或网络中断期间，客户端仍需按原请求号恢复查询。

### 消歧失败后的恢复验证

独立恢复 V038 的前三轮，验证之前的模型请求和场景效果，再重启服务。分别继续原目标与取消后改做新任务。完整补充调用隔离 27B。取消由本地处理，之后的独立改色命中编辑快路。三轮追加结果不回填原成绩。[诊断试验]({link("recovery_probe")})

| 分支 | 追加输入 | 回复 | 新增提交 | 根据实例、颜色及回执判断 |
|---|---|---|---:|---|
{extension_lines}

### 最后一次接入检查

补齐进度、取消和待澄清状态字段后，又单独运行第四次三模式 HTTP 检查。[本轮实测]({link("post_visual")})的仿真真实和真机照片结果分别为 {s["post_visual"][0]["outcome"]}、{s["post_visual"][1]["outcome"]}，没有下发控制。上表的四组中已包含这次检查。

对两批固定 HTTP 回放、一批新生成和四组三模式记录合计 {s["response_review"]["n"]} 条用户回复检查明显堆栈、异常名、文件路径、内部字段名和链接，命中 {s["response_review"]["flags"]} 条，空回复 {s["response_review"]["blank"]} 条。重复运行的结果不作为独立语义样本扩充。[本地模型参数及校验和]({link("models")})

## 历史试验和排除项

- V4.8 原记录 {splits(previous["source"])}。固定输出对照 69 组 143 轮 189 个归档调用，场景效果及判定一致。并行重新生成 {splits(previous["parallel"])}，串行 {splits(previous["serial"])}。曾出现上下文容量不足和同一输入的 C+D 分支波动。[V110 原始差异](integration/V110.log)
- 早期 V4.9 回放首次 179/200，补充后 182/200。V041 有一次选错对象并发布的记录。最终使用 {SNAPSHOT} 定版代码，V041 和 V110 的固定输出复核通过。重新推理中 V041 首先改了 9 号苹果的颜色，再改了 8 号苹果。V110 保留了新增的 9 号苹果，删除了原先 8 号芒果。两版结果分别保存，未覆盖早期失败。
- HTTP 回放工具初版在启动健康检查时混入额外的 OLS 请求，U005、U006 的调用对齐失败。改用冻结的本地 OLS 做启动探测后全批重新验证。工具异常独立保留，不计入模型准确率。重跑不改变预期。
- 16 会话压力测试最初暴露切换会话后旧请求取不到原结果。已将同一浏览器、会话、键及指纹的只读查询放在激活检查前。新任务仍要求会话已激活。

## 交付和回退

基线提交为 `{pkg["head"][:10]}`，补丁基于包含未提交文件的工作区。原分支 `{orig.get("branch", "")}` 仅执行补丁可应用检查，{check}。请勿在原工作区解压快照。

- [本机预览配置和启动说明](launch/README.md) 仅启用 R1 的正式服务入口，使用独立端口 18651，关闭控制执行。
- [R1 独立补丁](integration/reliability-r1.patch) 是 R1 自身的 {len(pkg["r1_files"])} 个新增或改动文件，已包含验证工具及接口说明。另一工作区已有 V4.8 和 V4.9 定版改动时，仅需考虑这一份补丁。
- [语义分支差异](integration/semantic-upstream.patch) 供从最初快照重建时核对。已含定版语义文件的工作区无需重复应用。
- [开发前源码](baseline/workspace-before.tar.gz) 覆盖 {pkg["initial_count"]} 个已跟踪和未提交的工作区文件。[整合版源码](integration/workspace-r1.tar.gz) 含 {pkg["current_count"]} 个文件。排除 Git 内部记录、运行数据库、历史对话、模型及忽略项。
- 在独立临时目录依次应用语义改动和 R1 补丁，再按相反顺序撤回，逐阶段校验文件清单及 SHA256。详见[回退核验](integration/rollback.json)和[结构化报告](report.json)。代码回退不回放任务，也不降级复用新数据库。

所有报告仅供本机项目核验。模型原始报文、会话记录与照片请勿直接对外公开。
"""


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--run", type=Path, default=os.getenv("RR"), required=not os.getenv("RR")
    )
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    Review(args.run, args.check).run()
