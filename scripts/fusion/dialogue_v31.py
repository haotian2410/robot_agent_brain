"""Replay V3.1 at the service C+D boundary, without U, a scene, or execution.

The CLI, provider and history fixture come from dialogue_v3.py. By default
only a baseline/scope audit runs. --url opts into local inference. Supply
--turn CASE:N alone to replay from turn one, or add --prefix V31_RUN to
restore the checkpoint immediately preceding N. --resume uses this run's
own checkpoints. --audit only reads a completed V3.1 run.

The original text probes remain diagnostic. Use review_dialogue_v31.py
against the saved prompts.jsonl for the separate frozen comparison.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from importlib.machinery import PathFinder
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import httpx

from robot_agent_brain.context_v3.manifest.state import PROTOCOL


def _driver():
    # cd_throttled.py runs this file with run_name="dialogue_v3". A normal
    # import under that name would resolve to this script instead of its sibling.
    original = PathFinder.find_spec("dialogue_v3", [str(Path(__file__).resolve().parent), *sys.path])
    if not original or not original.origin:
        raise ImportError("Put scripts/fusion on PYTHONPATH next to the V3.1 replay")
    spec = spec_from_file_location("_offline_dialogue_v3", original.origin)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    module.__doc__ = __doc__
    return module


driver = _driver()
read, encode, sha = driver.read, driver.encode, driver.sha
checkpoint, write = driver.checkpoint, driver.durable_json
MODE = "v3.1"


def check_memory(memory, owner):
    driver.check_memory(memory, owner)
    state = memory.manifest
    if state is None:
        if memory.pending_context:
            raise ValueError("Missing V3.1 ledger")
        return
    state.check(owner, memory.pending_context)
    # A language-only fixture can preserve intent and unresolved dependencies.
    # It has no authority to confirm past effects or select actual instances.
    if state.legacy_map or any(revision.completed for revision in state.revisions):
        raise ValueError("Unexpected migrated or completed steps")
    for turn in memory.recent_turns:
        for fact in turn.context_facts:
            record = fact.record
            if record and (record.confirmed or record.command_ids or record.receipts):
                raise ValueError("Unexpected execution evidence")
    for step in [*memory.pending_context, *(p for group in state.undo.values() for p in group)]:
        if step.roles or step.grants or step.canonical or step.bindings or step.scene_digest:
            raise ValueError("Unexpected authority in V3.1 language history")
        if step.origin and any(
            g.candidate_ids or g.selected_ids or g.excluded_ids for g in step.origin.groups.values()
        ):
            raise ValueError("Unexpected scene membership in V3.1 language history")


def pending(memory):
    return [p.model_dump(mode="json") for p in memory.pending_context]


def load_checkpoint(folder, case, index):
    path = checkpoint(folder, case["id"], index)
    data = read(path)
    if data.get("protocol") != PROTOCOL:
        raise ValueError("A V3.1 checkpoint is required, old protocols cannot supply fixed history")
    digest = data.pop("checkpoint_sha256", None)
    if digest != sha(encode(data).encode()):
        raise ValueError("Checkpoint digest changed")
    memory, turn = driver.load_checkpoint(folder, case, index)
    check_memory(memory, case["id"])
    if turn["pending"] != pending(memory):
        raise ValueError("Checkpoint turn and ledger disagree")
    return memory, turn


def replay_turn(session, service, name, index, item):
    # _maybe_recover, verify, decomposition and _record_conversation_turn are
    # the actual service calls in the V3 driver. The config pins one protocol.
    turn = driver.replay_turn(session, service, name, index, item)
    memory = session.conversation_memory
    check_memory(memory, name)
    run = session.fusion_context.get("cd")
    ordered = None
    if run is not None:
        trace = turn["cd"]
        if (trace.get("protocol") or trace["decision"].get("protocol")) != PROTOCOL:
            raise ValueError("Unexpected C+D protocol in V3.1 replay")
        ordered = run.ordered()
        if not isinstance(ordered, dict) or ordered.get("activated") is not run.activated:
            raise ValueError("Missing or inconsistent activation receipt")
        if turn["intent"] == "unparsed":
            # V3.1 keeps its diagnostic Run even on a failed decoder call.
            # The original CLI reserves cd for a *validated* decision.
            if run.activated:
                raise ValueError("An unparsed model response was activated")
            turn.update(rejected_cd=trace, cd=None, intent=None)
    # A blocked or invalid proposal must remain distinguishable from the
    # previous, still-active plan. Do not manufacture a final list on failure.
    turn.update(ordered=ordered, pending=pending(memory))
    if state := memory.manifest:
        turn["ledger"] = state.model_dump(mode="json", include={"version", "goal_id", "revision", "state", "blocked"})
        if state.revisions:
            turn["ledger"]["latest"] = state.revisions[-1].model_dump(mode="json")
    return turn


def scenario(case, provider, out, *, through=None, prefix=None, resume=False):
    name = case["id"]
    memory, previous = driver.ConversationMemory(), None
    start = through if prefix else 1
    if prefix:
        memory, previous = load_checkpoint(prefix, case, start - 1)
    session, service = driver.session_for(provider, out / "cases" / name, memory)
    service.config.context_mode = MODE
    turns = []
    for index in range(start, (through or len(case["turns"])) + 1):
        path = checkpoint(out, name, index)
        if resume and path.is_file():
            session.conversation_memory, turn = load_checkpoint(out, case, index)
        else:
            turn = replay_turn(session, service, name, index, case["turns"][index - 1])
            error = turn.get("error") or turn.get("service_error") or {}
            if error.get("code") == "router_unavailable" or any(
                c["stage"] == driver.STAGE and c.get("http_status") != 200 for c in turn["calls"]
            ):
                write(path.with_suffix(".interrupted.json"), turn)
                raise RuntimeError(f"Interrupted at {name}:{index}, check diagnostics before --resume")
            data = {
                "protocol": PROTOCOL,
                "case": name,
                "prefix": case["turns"][:index],
                "turn": turn,
                "memory": session.conversation_memory.model_dump(mode="json"),
            }
            data["checkpoint_sha256"] = sha(encode(data).encode())
            write(path, data)
        turns.append(turn)
    return {"case": name, "previous": previous, "turns": turns}


def verify_requests(folder, records):
    counts = driver.verify_requests(folder, records)
    for name, record in records.items():
        for turn in record["turns"]:
            for c in turn["calls"]:
                if c["stage"] != driver.STAGE:
                    continue
                diagnostic = folder / "diagnostics" / driver.STAGE / (c["request_id"] + ".json")
                packet = read(diagnostic)
                body = json.loads(packet["request"]["messages"][-1]["content"])
                if body.get("protocol") != PROTOCOL or body["memory"].get("confirmed_hands"):
                    raise ValueError(f"Wrong V3.1 no-scene projection at {name}:{turn['index']}")
    return counts


def cd_audit(records, through):
    totals, prompts = Counter(), Counter()
    for record in records.values():
        for turn in record["turns"]:
            if through and through != turn["index"]:
                continue
            totals["turns"] += 1
            calls = [c for c in turn["calls"] if c["stage"] == driver.STAGE]
            prompts.update(c["prompt_sha256"] for c in calls)
            totals["multiple_attempts_or_pages"] += len(calls) > 1
            totals["first_attempt_failed"] += bool(calls and calls[0]["status"] != "succeeded")
            totals["paged_turns"] += any(p.get("page_limit") for p in turn["pages"])
            if not turn["cd"]:
                totals["no_validated_decision"] += 1
                continue
            totals["validated_decisions"] += 1
            decision = turn["cd"]["decision"]
            order = turn.get("ordered") or {}
            totals["activated"] += order.get("activated") is True
            totals["multi_pending_inputs"] += len(order.get("prior") or []) > 1
            totals["updates"] += decision["intent"] == "update"
            totals["withdrawals"] += len(decision.get("removed") or [])
            totals["edited_steps"] += sum(bool(s.get("edit")) for s in decision.get("steps") or [])
            totals["multiple_final_steps"] += len(order.get("final") or []) > 1
    return {**totals, "prompt_sha256": prompts}


def summarize(rows, v2, records, through, out):
    # The old cd_audit expects v1 source spans. Never synthesize them for v2.
    summary = driver.summarize(rows, v2, {}, through)
    if not records:
        return summary
    data = [r["v3"] for r in rows]
    summary["v3"] = {
        "markers": Counter(d["mark"] for d in data),
        "assessment": Counter(d["assessment"] for d in data),
        "intents": Counter(d["intent"] or "invalid" for d in data),
        "groups": {
            group: Counter(r["v3"]["assessment"] for r in rows if r["group"] == group)
            for group in sorted({r["group"] for r in rows})
        },
        "cost": driver.cost(records, through),
        "transition_cost": driver.cost(records, through, transitions=True),
        "cd": cd_audit(records, through),
        "verified_requests": verify_requests(out, records),
        "blocked_by": Counter(d["reasons"][0] for d in data if d["assessment"] == "blocked"),
    }
    if through:
        summary["v3"]["including_setup_cost"] = driver.cost(records, None)
    if v2:
        summary["paired"] = {k: Counter(r["v2"][k] + " -> " + r["v3"][k] for r in rows) for k in ("mark", "assessment")}
    return summary


def selection(args, eligible):
    selected = [
        case
        for case in eligible
        if (not args.group or driver.group(case["id"]) in args.group)
        and (not args.only or args.only.search(case["id"]))
    ]
    through = None
    if args.turn:
        name, _, index = args.turn.rpartition(":")
        selected = [case for case in selected if case["id"] == name]
        through = int(index)
        if not selected or not 1 <= through <= len(selected[0]["turns"]) or (args.prefix and through == 1):
            raise ValueError("Select one applicable case and a valid 1-based turn")
    if not selected:
        raise ValueError("No applicable cases selected")
    return selected, through


def trial(args, cases, eligible, excluded, selected, through, source_hash):
    links = driver.scene_links(args.source.parent)
    prefix_digest = None
    if args.prefix:
        prefix_scope = read(args.prefix / "scope.json")
        if prefix_scope.get("protocol") != PROTOCOL or prefix_scope["source_sha256"] != source_hash:
            raise ValueError("Fixed history must use the same V3.1 source")
        # Preflight before any model discovery, even in dry-run mode.
        load_checkpoint(args.prefix, selected[0], through - 1)
        prefix_digest = sha(checkpoint(args.prefix, selected[0]["id"], through - 1).read_bytes())
    return {
        "protocol": PROTOCOL,
        "context_mode": MODE,
        "mode": "inference" if args.url else "dry-run",
        "lane": "fixed-history" if args.prefix else "continuous",
        "source_sha256": source_hash,
        "runner_sha256": sha(Path(__file__).read_bytes()),
        "driver_sha256": sha(Path(driver.__file__).read_bytes()),
        "total": len(cases),
        "eligible": driver.counts(eligible),
        "pending": excluded,
        "groups": {
            g: driver.counts([c for c in eligible if driver.group(c["id"]) == g])
            for g in sorted({driver.group(c["id"]) for c in eligible})
        },
        "language_goals": [c["id"] for c in selected],
        "through": through,
        "selected": driver.counts(selected)
        if through is None
        else {"cases": 1, "utterances": 1, "transitions": int(through > 1)},
        "prefix": str(args.prefix.resolve()) if args.prefix else None,
        "prefix_checkpoint_sha256": prefix_digest,
        "setup_turns": through - 1 if through and not args.prefix else 0,
        "scene_links": {c["id"]: links[c["id"]] for c in selected if c["id"] in links},
        "baseline": str(args.baseline.resolve()) if args.baseline else None,
        "router": args.router_url or "stub:group_as_robot_task",
        "model": args.model,
        "url": args.url,
        "budget": args.budget,
        "cache": args.cache,
        "router_model": args.router_model if args.router_url else None,
        "router_weights_sha256": sha(args.router_weights.read_bytes()) if args.router_weights else None,
        "boundary": [
            "V3.1 service C+D only. A generic language disposition is attached after the decision.",
            "No scene, instance grant, synthetic arm state, typed U, submission or execution.",
            "Activation means acceptance of the plan. No ordered list certifies execution.",
            "v3 is the legacy CLI column for this candidate. Its textual probe is not a semantic grade.",
            "Use review_dialogue_v31.py for the frozen, independent comparison.",
        ],
    }


def replay(args, selected, scope):
    out = args.out
    scope_path = out / "scope.json"
    if scope_path.exists() and not args.resume:
        raise ValueError("Use a new output directory or --resume for the same trial")
    if not scope_path.exists() and any(
        (out / name).exists() for name in ("prompts.jsonl", "cases", "diagnostics", "cache")
    ):
        raise ValueError("Output contains unowned evidence")
    if args.url and not args.model:
        with httpx.Client(trust_env=False, timeout=30) as client:
            scope["model"] = client.get(args.url + "/models").raise_for_status().json()["data"][0]["id"]
    if scope_path.exists() and read(scope_path) != scope:
        raise ValueError("Refusing to mix different trials on resume")
    write(scope_path, scope)
    records = {}
    if args.url:
        # On resume, preserve the previous partial file until all checkpoints
        # have been joined. Every completed turn is already durable on disk.
        final = out / "prompts.jsonl"
        output = final.with_suffix(".resume") if args.resume else final
        with httpx.Client(trust_env=False, timeout=180) as http, output.open("w", encoding="utf-8") as stream:
            provider = driver.make_provider(args, http, scope["model"])
            for i, case in enumerate(selected, 1):
                record = scenario(case, provider, out, through=scope["through"], prefix=args.prefix, resume=args.resume)
                records[case["id"]] = record
                stream.write(encode(record) + "\n")
                stream.flush()
                print(f"{i}/{len(selected)} {case['id']} {len(record['turns'])} turns", flush=True)
        if args.resume:
            output.replace(final)
    return records


def main(argv=None):
    args = driver.arguments(argv)
    cases = read(args.source)
    source_hash = sha(args.source.read_bytes())
    eligible, excluded = driver.split_cases(cases)
    if args.audit:
        scope = read(args.out / "scope.json")
        if scope.get("protocol") != PROTOCOL or scope["source_sha256"] != source_hash or scope["mode"] != "inference":
            raise ValueError("No matching V3.1 inference to audit")
        args.baseline = args.baseline or (Path(scope["baseline"]) if scope["baseline"] else None)
        selected = [c for c in eligible if c["id"] in scope["language_goals"]]
        through = scope["through"]
    else:
        selected, through = selection(args, eligible)
        scope = trial(args, cases, eligible, excluded, selected, through, source_hash)
    baseline, gold = driver.baseline(args.baseline, eligible)
    v2 = {c["id"]: baseline[c["id"]] for c in selected} if baseline else {}
    if args.audit:
        logs = driver.jsonlines(args.out / "prompts.jsonl")
        if [row["case"] for row in logs] != scope["language_goals"]:
            raise ValueError("Incomplete or mismatched replay, use --resume before --audit")
        records = {r["case"]: r for r in logs}
        for case in selected:
            record = records[case["id"]]
            for turn in record["turns"]:
                if load_checkpoint(args.out, case, turn["index"])[1] != turn:
                    raise ValueError("Transcript and saved checkpoint differ")
            if scope.get("prefix"):
                path = Path(scope["prefix"])
                if (
                    sha(checkpoint(path, case["id"], through - 1).read_bytes()) != scope["prefix_checkpoint_sha256"]
                    or load_checkpoint(path, case, through - 1)[1] != record["previous"]
                ):
                    raise ValueError("Fixed history has changed")
    else:
        records = replay(args, selected, scope)
    rows = driver.paired_rows(selected, v2, gold, records, through=through)
    result = summarize(rows, v2, records, through, args.out)
    result.update(
        {
            k: scope[k]
            for k in (
                "protocol",
                "context_mode",
                "lane",
                "mode",
                "eligible",
                "selected",
                "setup_turns",
                "source_sha256",
                "router",
            )
        }
    )
    result.update(
        baseline=str(args.baseline.resolve()) if args.baseline else None,
        excluded=len(excluded),
        linked_scenes=len(scope["scene_links"]),
    )
    if not args.audit:
        write(args.out / ("language_check.json" if records else "expectations.json"), rows)
        write(args.out / "summary.json", result)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return result


if __name__ == "__main__":
    main()
