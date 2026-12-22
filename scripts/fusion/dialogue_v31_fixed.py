"""Batch V3.1 replay against frozen prior histories, with independent scoring.

    python scripts/fusion/dialogue_v31_fixed.py SOURCE OUT --prefix RUN \
        --frozen STANDARD --baseline V2 --dry-run

Use --url instead of --dry-run for an explicitly requested local replay.
Each target N restores that case's RUN checkpoint N-1. No candidate turn
becomes the input to another one. --turn CASE:N and --turn '*:N' are
optional restrictions. --audit reads an existing batch without inference.
"""

from __future__ import annotations

import argparse
import io
import json
import sys
from contextlib import redirect_stdout
from copy import copy
from importlib.machinery import PathFinder
from importlib.util import module_from_spec
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx


def sibling(name):
    spec = PathFinder.find_spec(name, [str(Path(__file__).resolve().parent), *sys.path])
    if not spec:
        raise ImportError(f"Place scripts/fusion on PYTHONPATH to import {name}")
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


single = sibling("dialogue_v31")
legacy = single.driver
audit = sibling("review_dialogue_v31")
# The throttler patches scenario.__globals__["replay_turn"]. Keep these
# aliases on the same isolated module that single.replay() actually calls.
scenario, replay_turn = single.scenario, single.replay_turn
read, write, sha, require = single.read, single.write, audit.sha, audit.require
KIND = "dialogue.fixed-history.v1"


def arguments(argv):
    extra = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    extra.add_argument("--prefix", type=Path)
    extra.add_argument("--frozen", type=Path)
    extra.add_argument("--repeat", type=int, default=1)
    batch, remaining = extra.parse_known_args(argv)
    if any(arg in remaining for arg in ("--help", "-h")):
        print(__doc__)
        print("Batch options --prefix V31_RUN --frozen STANDARD [--repeat N]. --prefix supports all turns here.")
    args = legacy.arguments(remaining)
    if not args.audit and not batch.prefix:
        extra.error("--prefix is required for a fixed-history batch")
    if batch.repeat < 1:
        extra.error("--repeat must be positive")
    args.prefix = batch.prefix.resolve() if batch.prefix else None
    args.frozen = batch.frozen.resolve() if batch.frozen else None
    args.repeat = batch.repeat
    args.out = args.out.resolve()
    return args


def batches(args, eligible):
    single_case, turn = "*", None
    if args.turn:
        single_case, _, value = args.turn.rpartition(":")
        turn = int(value)
        require(turn >= 2, "Fixed history starts at turn 2")
    groups = {}
    for case in eligible:
        name = case["id"]
        if single_case not in ("*", name) or (args.group and legacy.group(name) not in args.group):
            continue
        if args.only and not args.only.search(name):
            continue
        for n in range(2, len(case["turns"]) + 1):
            if turn is None or n == turn:
                groups.setdefault(n, []).append(case)
    require(groups, "No matching transitions")
    return dict(sorted(groups.items()))


def signature(paths):
    return {str(p): sha(p) for p in paths}


def preflight(prefix, source_hash, groups, dry_run):
    """Verify all selected histories before model discovery or any C+D request."""
    scope = read(prefix / "scope.json")
    require(
        scope.get("protocol") == single.PROTOCOL and scope.get("source_sha256") == source_hash,
        "Fixed history must use the same V3.1 source",
    )
    require(scope.get("lane") == "continuous" and not scope.get("prefix"), "Expected an independent continuous history")
    records = {}
    prompt_path = prefix / "prompts.jsonl"
    if not dry_run:
        require(prompt_path.is_file(), "Missing continuous transcript")
        records = audit.OLD.unique(legacy.jsonlines(prompt_path), lambda rec: rec["case"])
    hashes, missing = {}, []
    for n, cases in groups.items():
        for case in cases:
            name = case["id"]
            key = f"{name}:{n}"
            path = single.checkpoint(prefix, name, n - 1)
            if not path.is_file():
                missing.append(key)
                continue
            _, prior = single.load_checkpoint(prefix, case, n - 1)
            if not dry_run:
                transcript = records.get(name, {}).get("turns") or []
                require(len(transcript) >= n - 1 and transcript[n - 2] == prior, f"Wrong prefix transcript at {key}")
            hashes[key] = sha(path)
    require(dry_run or not missing, f"Missing fixed histories ({len(missing)}): {', '.join(missing[:8])}")
    return hashes, missing


def bucket(n):
    return f"turn-{n:02d}"


def plan(args, groups, eligible, excluded, source_hash, hashes, missing):
    prefix_files = [args.prefix / "scope.json"]
    if not missing and (args.prefix / "prompts.jsonl").is_file():
        prefix_files.append(args.prefix / "prompts.jsonl")
    if args.frozen:
        require(source_hash == audit.SOURCE_SHA, "Different source from the frozen comparison")
        audit.frozen_rows(args.frozen)
        prefix_files.append(args.frozen / "manifest.json")
    return {
        "kind": KIND,
        "protocol": single.PROTOCOL,
        "lane": "fixed-history",
        "mode": "inference" if args.url else "dry-run",
        "repeat": args.repeat,
        "source_sha256": source_hash,
        "prefix": str(args.prefix),
        "prefix_inputs": signature(prefix_files),
        "runner_sha256": sha(Path(__file__)),
        "single_sha256": sha(Path(single.__file__)),
        "driver_sha256": sha(Path(legacy.__file__)),
        "reviewer_sha256": sha(Path(audit.__file__)),
        "frozen": str(args.frozen) if args.frozen else None,
        "baseline": str(args.baseline.resolve()) if args.baseline else None,
        "eligible": legacy.counts(eligible),
        "excluded": len(excluded),
        "groups": {str(n): [c["id"] for c in cases] for n, cases in groups.items()},
        "selected": sum(map(len, groups.values())),
        "prefix_checksums": hashes,
        "missing": missing,
        "model": args.model,
        "url": args.url,
        "budget": args.budget,
        "cache": args.cache,
        "router": args.router_url or "stub:group_as_robot_task",
        "router_model": args.router_model if args.router_url else None,
        "router_weights": sha(args.router_weights) if args.router_weights else None,
    }


def verify_records(out, prefix, selected, n, records, hashes):
    require([r["case"] for r in records] == [c["id"] for c in selected], f"Incomplete replay of turn {n}")
    entries = []
    for line, (case, record) in enumerate(zip(selected, records, strict=True), 1):
        name = case["id"]
        key = f"{name}:{n}"
        source = single.checkpoint(prefix, name, n - 1)
        target = single.checkpoint(out, name, n)
        require(
            sha(source) == hashes[key] and single.load_checkpoint(prefix, case, n - 1)[1] == record.get("previous"),
            f"Changed prior checkpoint at {key}",
        )
        require([single.load_checkpoint(out, case, n)[1]] == record["turns"], f"Wrong replay checkpoint at {key}")
        prior = record["previous"]
        entries.append(
            {
                "case": name,
                "turn": n,
                "bucket": out.name,
                "line": line,
                "previous": {
                    "path": str(source),
                    "sha256": hashes[key],
                    "index": n - 1,
                    "service_error": prior.get("service_error"),
                    "error": prior.get("error"),
                },
                "target": {"path": str(target), "sha256": sha(target)},
            }
        )
    return entries


def run_batch(args, cases, eligible, excluded, groups, scope, old, gold):
    """Use the same V3.1 provider/checkpoint driver once per target position."""
    outcomes, log, summary = {}, [], {}
    for n, selected in groups.items():
        opts = copy(args)
        opts.out = args.out / bucket(n)
        opts.model = scope["model"]
        if args.audit:
            shard = read(opts.out / "scope.json")
            require(
                shard["protocol"] == single.PROTOCOL
                and shard["through"] == n
                and shard["source_sha256"] == scope["source_sha256"]
                and shard.get("prefix") == str(args.prefix),
                f"Wrong replay bucket {n}",
            )
            raw = legacy.jsonlines(opts.out / "prompts.jsonl")
        else:
            shard = single.trial(opts, cases, eligible, excluded, selected, n, scope["source_sha256"])
            shard["selected"] = {"cases": len(selected), "utterances": len(selected), "transitions": len(selected)}
            shard["prefix_checkpoint_sha256"] = {c["id"]: scope["prefix_checksums"][f"{c['id']}:{n}"] for c in selected}
            print(f"{bucket(n)}  {len(selected)} fixed histories", flush=True)
            single.replay(opts, selected, shard)
            # Spans in the live trace are tuples. Compare the actual saved
            # JSON on both sides and use that same representation for scoring.
            raw = legacy.jsonlines(opts.out / "prompts.jsonl")
        entries = verify_records(opts.out, args.prefix, selected, n, raw, scope["prefix_checksums"])
        records = {r["case"]: r for r in raw}
        baseline = {c["id"]: old[c["id"]] for c in selected} if old else {}
        rows = legacy.paired_rows(selected, baseline, gold, records, through=n)
        stats = single.summarize(rows, baseline, records, n, opts.out)
        if not args.audit:
            write(opts.out / "language_check.json", rows)
            write(opts.out / "summary.json", stats)
        else:
            require(
                read(opts.out / "language_check.json") == json.loads(single.encode(rows)),
                f"Changed diagnostic rows {n}",
            )
        for record in raw:
            outcomes[record["case"], n] = record
        log.extend(entries)
        summary[str(n)] = stats["v3"]["cd"]
    require(len(outcomes) == len(log) == scope["selected"], "Dropped or duplicate target turns")
    return log, {
        "lane": "fixed-history",
        "mode": "inference",
        "selected": scope["selected"],
        "batches": summary,
        "cost": legacy.cost(outcomes, None),
        "setup_turns_billed": 0,
        "first_attempt_failed": sum(stats.get("first_attempt_failed", 0) for stats in summary.values()),
    }


def verify_scoring(folder):
    header = read(folder / "manifest.json")
    for filename, digest in header["files"].items():
        require(sha(folder / filename) == digest, f"Changed review output {filename}")
    for filename, digest in header["inputs"].items():
        require(sha(Path(filename)) == digest, f"Changed review input {filename}")
    for part, digest in header.get("slices", {}).items():
        require(sha(folder / part / "manifest.json") == digest, f"Changed turn review {part}")
        verify_scoring(folder / part)
    return header["grades"]


def score_batch(args, groups, lineage):
    """Score each disjoint turn slice with the frozen tool and join only observed targets."""
    folder = args.out / "review"
    if folder.exists():
        require(args.resume or args.audit, "Use a new score directory")
        return verify_scoring(folder)
    require(not args.audit, "Incomplete scoring. Resume the original batch first")
    _, ordered, _ = audit.frozen_rows(args.frozen)
    expected = audit.indexed(lineage)
    results, proofs, slices = {}, [], {}
    with TemporaryDirectory(dir=args.out, prefix=".scoring-") as temp:
        stage = Path(temp)
        combined = stage / "combined"
        for n in groups:
            part = bucket(n)
            run = args.out / part
            sub = stage / part
            with redirect_stdout(io.StringIO()):
                audit.score(args.frozen, run, sub, "fixed-history", args.repeat)
            slices[part] = sha(sub / "manifest.json")
            for row in audit.lines(sub / "all290.jsonl"):
                current = row["candidate"]
                if "line" not in current:
                    continue
                key = row["case"], row["turn"]
                require(
                    row["turn"] == n and key in expected and key not in results,
                    f"Wrong or duplicate scored target {key}",
                )
                evidence = expected[key]
                require(current["line"] == evidence["line"], f"Target line changed {key}")
                current["bucket"] = part
                current["history"] = evidence["previous"]
                results[key] = row
            for rec in legacy.jsonlines(run / "prompts.jsonl"):
                # A setup turn belongs to the prefix directory. Its calls are
                # only provenance and must never be billed to this candidate.
                previous = rec["previous"]
                current = rec["turns"][0]
                proofs.append(
                    {
                        "case": rec["case"],
                        "turn": n,
                        "previous": {"root": str(args.prefix), "attempts": audit.attempts(args.prefix, previous)},
                        "candidate": {"root": str(run), "attempts": audit.attempts(run, current)},
                    }
                )
        require(results.keys() == expected.keys(), "Missing scored targets")
        merged = []
        for row in ordered:
            key = row["case"], row["turn"]
            if key in results:
                merged.append(results[key])
                continue
            current = {"state": "not_run", "flags": ["not_run"], "fixed145": None}
            row["candidate"] = current
            row["pairs"] = {
                tag: {
                    "language290": audit.comparison(result, current, False),
                    "fixed145": audit.comparison(result, current, True) if row["family"] else None,
                }
                for tag, result in row["history"].items()
            }
            merged.append(row)
        totals = audit.small_counts(merged)
        require(totals["submitted"] == len(expected), "Unexpected denominator drift")
        summary = [
            "# 固定前史复核",
            "",
            "每一轮从同一来源的上一轮检查点恢复。当前候选不向下一轮提供历史。原始输出分轮次留存。",
            f"完整清单已观察 {totals['submitted']}/290。固定清单已观察 {totals['fixed_submitted']}/145。",
            f"旧工具原文探针 {totals['raw290']}/290，意图别名和补丁标志适配后 {totals['compatible290']}/290。",
            f"固定 145 原文及控制信号 {totals['fixed145_language_signal']}，经服务和清单证据复核仍有 {totals['fixed145_with_trace']}。",
            "以上均非任务执行成功率。结构补充、领域作用及未运行项独立保留。",
            "",
            "| 证据判定 | 固定 145 | 完整 290 |",
            "|---|---:|---:|",
            *[f"| {state} | {totals['fixed_states'][state]} | {count} |" for state, count in totals["states"].items()],
            "",
            "每行 candidate.bucket 和 line 定位原始回放，lineage.jsonl 提供前序及目标检查点摘要。",
            "attempts.jsonl 的 previous 仅为历史凭据，本批费用只含 candidate。逐轮评分器的 setup 项由原前序目录提供。",
            "",
        ]
        output = {
            "all290.jsonl": merged,
            "fixed145.jsonl": [r for r in merged if r["family"]],
            "review_queue.jsonl": [r for r in merged if r["candidate"]["flags"]],
            "attempts.jsonl": proofs,
            "lineage.jsonl": lineage,
            "summary.md": "\n".join(summary),
        }
        meta = {
            "lane": "fixed-history",
            "repeat": args.repeat,
            "grades": totals,
            "slices": slices,
            "source_sha256": audit.SOURCE_SHA,
            "inputs": signature([args.out / "scope.json", args.out / "lineage.jsonl", args.frozen / "manifest.json"]),
        }
        with redirect_stdout(io.StringIO()):
            audit.save(combined, output, meta)
        for part in slices:
            (stage / part).rename(combined / part)
        combined.rename(folder)
    return verify_scoring(folder)


def main(argv=None):
    args = arguments(argv)
    cases = read(args.source)
    source_hash = sha(args.source)
    eligible, excluded = legacy.split_cases(cases)
    scope_path = args.out / "scope.json"
    if args.audit:
        scope = read(scope_path)
        require(
            scope.get("kind") == KIND and scope["source_sha256"] == source_hash and scope["mode"] == "inference",
            "No matching fixed-history inference to audit",
        )
        for key in ("prefix", "baseline", "frozen"):
            if scope[key]:
                path = Path(scope[key])
                option = getattr(args, key)
                require(not option or option.resolve() == path, f"Audit {key} differs from original")
                setattr(args, key, path)
        args.repeat = scope["repeat"]
        cases_by_name = {c["id"]: c for c in eligible}
        groups = {int(n): [cases_by_name[name] for name in names] for n, names in scope["groups"].items()}
        for filename, digest in scope["prefix_inputs"].items():
            require(sha(Path(filename)) == digest, f"Changed history or grading input {filename}")
        hashes, _ = preflight(args.prefix, source_hash, groups, False)
        require(hashes == scope["prefix_checksums"], "Prefix checkpoint contents changed")
    else:
        groups = batches(args, eligible)
        require(not scope_path.exists() or args.resume, "Use a new output directory or --resume")
        require(
            scope_path.exists() or not args.out.exists() or not any(args.out.iterdir()),
            "Output contains unrelated files",
        )
        hashes, missing = preflight(args.prefix, source_hash, groups, not args.url)
        scope = plan(args, groups, eligible, excluded, source_hash, hashes, missing)
    old, gold = legacy.baseline(args.baseline, eligible)
    if not args.audit:
        if args.url and not scope["model"]:
            with httpx.Client(trust_env=False, timeout=30) as client:
                scope["model"] = client.get(args.url + "/models").raise_for_status().json()["data"][0]["id"]
        if scope_path.exists():
            require(read(scope_path) == scope, "Refusing to mix fixed histories or trials on resume")
        else:
            write(scope_path, scope)
        if not args.url:
            summary = {
                "mode": "dry-run",
                "selected": scope["selected"],
                "ready": len(hashes),
                "missing": missing,
                "groups": {bucket(n): len(group) for n, group in groups.items()},
                "setup_turns_billed": 0,
            }
            write(args.out / "summary.json", summary)
            print(json.dumps(summary, ensure_ascii=False, indent=2))
            return summary
    log, summary = run_batch(args, cases, eligible, excluded, groups, scope, old, gold)
    if args.audit:
        require(log == audit.lines(args.out / "lineage.jsonl"), "Changed run lineage")
    else:
        with (args.out / "lineage.jsonl").open("w", encoding="utf-8") as stream:
            for record in log:
                stream.write(single.encode(record) + "\n")
    if args.frozen:
        summary["grades"] = score_batch(args, groups, log)
    if args.audit:
        require(
            json.loads(single.encode(summary)) == read(args.out / "summary.json"), "Different fixed-history summary"
        )
    else:
        write(args.out / "summary.json", summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return summary


if __name__ == "__main__":
    main()
