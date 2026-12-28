"""Keep the initial experiment immutable and compare a separate post-freeze recheck.

In normal use, run both variants afresh using run_r3.py. This optional tool
imports only a previous *reference* arm of the exact same experiment. The
changed planner must perform all of its own measurements again. A match in
outcome does not imply timing equivalence, so both timings are retained.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from shutil import copy2
from collections import Counter

from paths46 import ROOT, read, save, digest, freeze, lines
from lock_r3 import checked, R3, dataset
from judge46 import load
from collect_r3 import LIVE, SUITES, sets_for_summary, compare


def verify(parent):
    if parent.parent != ROOT.parent or parent == ROOT:
        raise ValueError("expected a distinct adjacent experiment")
    old = read(parent / "round3/lock.json")
    current = read(R3 / "lock.json")
    assert old["files"] == current["files"] and old["parent"] == current["parent"]
    delta = sorted(k for k in current["code"] if old["code"][k] != current["code"][k])
    assert delta == ["guard_r3.py", "roles_r3.py"]
    for name, h in old["code"].items():
        assert digest((parent / "round3/sources" / name).read_bytes()) == h
    for group in ("spoken", "cautions", "transitions", "contrast"):
        assert lines(parent / "inputs" / (group + ".jsonl")) == dataset(group)
        assert (
            read(parent / "round3/datasets" / (group + ".json"))["scenes"]
            == read(R3 / "datasets" / (group + ".json"))["scenes"]
        )
    return dict(
        parent=parent.name, first_lock=digest(old), lock=checked(), changed=delta
    )


def import_reference(parent):
    plan = verify(parent)
    original = parent / "round2/old"
    assert len(list((original / "transitions/records").glob("*.json"))) == 10
    if (ROOT / "round2/new").exists():
        raise FileExistsError("new cohort already started")
    hashes = {}
    for file in sorted(original.rglob("*")):
        assert not file.is_symlink()
        if not file.is_file():
            continue
        rel = file.relative_to(parent)
        dest = ROOT / rel
        hashes[str(rel)] = digest(file.read_bytes())
        if not dest.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            copy2(file, dest)
        if digest(dest.read_bytes()) != hashes[str(rel)]:
            raise ValueError("different baseline " + str(rel))
    for label in ("old", "new"):
        for group in LIVE:
            if not (parent / "round3/audit" / (group + ".json")).exists():
                raise FileNotFoundError(group)
            for file in (parent / "round2" / label / group / "records").glob("*.json"):
                load(file)
    freeze(
        R3 / "reference.json",
        dict(**plan, files=len(hashes), manifest_sha=digest(hashes)),
    )
    original_env = read(parent / "round3/environment.json")
    actual = {}
    for port in ("8160", "8167"):
        pid = int((parent / "logs" / (port + ".owner")).read_text())
        actual[port] = (
            Path(f"/proc/{pid}/cmdline").read_bytes().rstrip(b"\0").decode().split("\0")
        )
    assert actual == original_env["start"]
    save(R3 / "environment.json", dict(original_env, server_owner=parent.name))
    print("Verified paired baseline files", len(hashes), plan, flush=True)


def same_reference(old, new, group):
    assert old["id"] == new["id"]
    for key in ("text", "steps", "want", "eligible", "scene"):
        assert old.get(key) == new.get(key)
    # The quick-path boundary probes have their own shared feature batches.
    if group == "probes":
        assert old["old"]["errors"] == new["old"]["errors"]
        return
    if group not in LIVE:
        return
    for key in ("correct", "hit", "fast", "lane", "status", "ms", "proof"):
        assert old["old"].get(key) == new["old"].get(key), (old["id"], key)
    f = old["old"].get("proof")
    if f:
        assert f.startswith("round2/old/")


def same_except_allocated_scene(a, b, allocated):
    """Only the outer key is generated independently on first creation.

    No object or expression IDs are normalized. Report raw comparisons too.
    """
    return (
        allocated is not None
        and (a.get("scene_id"), b.get("scene_id")) == allocated
        and dict(a, scene_id=0) == dict(b, scene_id=0)
    )


def generated_calls(home, event):
    """Compare traces by stage and occurrence without modifying either run."""
    seen = Counter()
    calls = {}
    for call in event["result"].get("metrics", {}).get("model_call_details", []):
        stage = call["stage"]
        if stage not in ("context_decomposition", "task_understanding"):
            continue
        seen[stage] += 1
        p = home / "round2/new/runtime/traces" / stage / (call["request_id"] + ".json")
        if not p.is_file():
            continue
        item = read(p)
        assert (
            item["task_id"] == event["task_id"]
            and item["call"]["request_id"] == call["request_id"]
        )
        if item.get("response") is None or not item.get("request"):
            continue
        calls[stage, seen[stage]] = (str(p.relative_to(home)), item)
    return calls


def response_content(value):
    # JSON key order and pretty-printing are not a model decision.
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            pass
    return value


def compare_decodes(suite, parent, ac, bc, stats, differences):
    a, b = generated_calls(parent, ac), generated_calls(ROOT, bc)
    for stage, i in sorted(a.keys() & b.keys()):
        file_a, first = a[stage, i]
        file_b, second = b[stage, i]
        summary = stats.setdefault(stage, Counter())
        summary["paired_traces"] += 1
        if first["request"] != second["request"]:
            continue
        summary["identical_payloads"] += 1
        older, newer = (response_content(r["response"]) for r in (first, second))
        if older == newer:
            continue
        summary["response_diff"] += 1
        differences.append(
            dict(
                suite=suite,
                id=ac["id"],
                text=ac["text"],
                stage=stage,
                occurrence=i,
                model=first["request"].get("model"),
                temperature=first["request"].get("temperature"),
                request_sha256=digest(first["request"]),
                traces=[file_a, file_b],
                responses=[older, newer],
                commits=[ac["commits"], bc["commits"]],
                outcomes=[e["result"].get("outcome") for e in (ac, bc)],
            )
        )


def refresh(parent):
    info = verify(parent)
    before = parent / "round3/audit"
    after = R3 / "audit"
    trials = {}
    initial = {}
    verified = {}
    diff = []
    sampling, variations = {}, []
    for suite in SUITES:
        initial[suite] = read(before / (suite + ".json"))
        verified[suite] = read(after / (suite + ".json"))
        for a, b in zip(initial[suite], verified[suite], strict=True):
            same_reference(a, b, suite)
        if suite not in LIVE:
            continue
        old_files = parent / "round2/old" / suite / "records"
        base = parent / "round2/new" / suite / "records"
        stats = Counter()
        for p in sorted(base.glob("*.json")):
            other = ROOT / p.relative_to(parent)
            source = old_files / p.name
            assert (
                source.read_bytes() == (ROOT / source.relative_to(parent)).read_bytes()
            )
            first = load(p)
            second = load(other)
            assert first["turns"][0]["before"] == second["turns"][0]["before"]
            allocated = None
            for ac, bc in zip(first["turns"], second["turns"], strict=True):
                assert ac["id"] == bc["id"] and ac["text"] == bc["text"]
                assert ac["request"] != bc["request"] and ac["session"] != bc["session"]
                stats["turns"] += 1
                compare_decodes(suite, parent, ac, bc, sampling, variations)
                ar, br = ac["route"], bc["route"]
                if ar.get("gate") and br.get("gate"):
                    for col in ("domain_scores", "scores", "edit_scores"):
                        assert ar["gate"].get(col) == br["gate"].get(col)
                    stats["same_scores"] += 1
                if br.get("role_color_checks"):
                    stats["role_checks"] += 1
                initial_equal = ac["before"] == bc["before"]
                aligned_initial = initial_equal or same_except_allocated_scene(
                    ac["before"], bc["before"], allocated
                )
                if (
                    initial_equal
                    and not ac["before"].get("objects")
                    and ac["before"].get("scene_id") == 0
                ):
                    ids = (ac["after"].get("scene_id"), bc["after"].get("scene_id"))
                    if (
                        ac["commits"] == bc["commits"] == 1
                        and ids[0] != ids[1]
                        and all(ids)
                    ):
                        allocated = ids
                output_equal = ac["after"] == bc["after"]
                only_scene_key = same_except_allocated_scene(
                    ac["after"], bc["after"], allocated
                )
                if ar["lane"] in ("edit", "robot") and aligned_initial:
                    same_plan = all(
                        ar.get(k) == br.get(k)
                        for k in (
                            "lane",
                            "operation",
                            "binding",
                            "plan",
                            "parameters",
                            "signature",
                        )
                    )
                    if initial_equal:
                        stats["fast_repeats"] += 1
                        if not (same_plan and output_equal):
                            stats["fast_delta"] += 1
                    stats["paired_fast"] += 1
                    if same_plan and only_scene_key:
                        stats["different_allocation_only"] += 1
                    if not (same_plan and (output_equal or only_scene_key)):
                        stats["different_plan_or_effect"] += 1
                if any(ac[x] != bc[x] for x in ("commits", "after", "before")) or (
                    ar.get("blocked_by_evidence") != br.get("blocked_by_evidence")
                    or ar.get("lane") != br.get("lane")
                    or ac["result"].get("outcome") != bc["result"].get("outcome")
                    or br.get("role_color_checks")
                ):
                    diff.append(
                        dict(
                            group=suite,
                            id=ac["id"],
                            text=ac["text"],
                            initial=ar.get("blocked_by_evidence"),
                            verified=br.get("blocked_by_evidence"),
                            aligned_initial=aligned_initial,
                            different_allocation_only=only_scene_key,
                            equal_input=initial_equal,
                            equal_output=ac["after"] == bc["after"],
                            commits=[ac["commits"], bc["commits"]],
                            report=br.get("role_color_checks"),
                            proof=str(p.relative_to(parent)),
                        )
                    )
        trials[suite] = stats
    before_sets = sets_for_summary(initial)
    after_sets = sets_for_summary(verified)
    scores = {}
    for key in (
        "one_step",
        "previous",
        "spoken",
        "all_moves",
        "contrast",
        "continuation",
        "history_ask",
        "history",
        "robot",
        "cautions",
        "transitions",
        "fresh_robot",
    ):
        old = compare(before_sets[key])
        new = compare(after_sets[key])
        scores[key] = dict(reference=old["old"], first=old["new"], verified=new["new"])
        print(
            key,
            [
                (s["hits"], s["correct"], s["n"], s["total"].get("mean"))
                for s in scores[key].values()
            ],
        )
    merged = sum(trials.values(), Counter())
    assert merged["turns"] == 939
    audit = dict(**info, stats=merged, suites=trials, changes=diff, metrics=scores)
    audit["same_request_calls"] = sampling
    save(
        after / "paired-model-traces.json",
        dict(
            first=parent.name,
            verified=ROOT.name,
            stats=sampling,
            differences=variations,
        ),
    )
    save(after / "recheck.json", audit)
    print("Separate revision recheck", merged, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("step", choices=("copy", "compare"))
    parser.add_argument("baseline", type=Path)
    args = parser.parse_args()
    (import_reference if args.step == "copy" else refresh)(args.baseline.resolve())
