"""Offline comparison of browser batches, using task-scoped attempts, including failures.

Example: python scripts/fusion/compare_v3.py ROOT --pair gate v01gate \
    --pair stable120 stable120 --v3 core --out ROOT/comparison

ROOT/baseline contains V2. Each suite is one runner batch with input.json.
Run evidence.py first to include verified screenshot and control receipts.
An optional audit/TAG_dimensions.json is a list of independently graded records:
[{"task": 1, "session": "abc", "row": "C01", "turn": 1, "source": "review-7",
  "context": true, "split": true, "binding": false, "skill": null,
  "expected_routes": ["scene_edit"]}].
grade_v3.py can produce these records for the frozen 120, zh, en and 55 suites.
Omit unavailable grades. Whole-turn checks and browser outcomes stay separate.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import statistics
from collections import Counter, defaultdict
from functools import cache
from pathlib import Path

ROUTER = "decision_router"
CD = "context_decomposition"
LEGACY = {"task_decomposition", "dialogue_follow_up", "failure_context"}
QWEN = {
    CD,
    *LEGACY,
    "task_understanding",
    "skill_planning",
    "layout_planning",
    "vision_grounding",
    "arm_assignment",
    "dual_operation_planning",
}
HISTORICAL = (
    "failure_context_u_condition_lost",
    "scene_reference_unresolved",
    "grounding_binding_conflict",
    "explicit_creation_quantity_mismatch",
)
DIMENSIONS = ("context", "split", "binding", "skill")
CHECKERS = ("checks", "effects", "conversation")
COSTS = ("seconds", "prompt_tokens", "completion_tokens")
MODELS = ("all", "qwen", "jev")
ROUTES = {"scene_edit", "scene_query", "scene_layout", "robot_task"}


def read(path):
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def name(value):
    if not isinstance(value, str) or Path(value).name != value or value in ("", ".", ".."):
        raise ValueError(f"Expected a local name, got {value!r}")
    return value


def index(items, key, label):
    result = {}
    for row in items:
        ident = key(row)
        if ident in result:
            raise ValueError(f"Duplicate {label}: {ident}")
        result[ident] = row
    return result


def number(value):
    return type(value) in (float, int) and math.isfinite(value)


def profile(values):
    samples = list(values)
    xs = sorted(x for x in samples if number(x))
    counts = {"n": len(xs), "missing": len(samples) - len(xs)}
    if not xs:
        return counts
    return dict(
        **counts,
        total=sum(xs),
        mean=statistics.mean(xs),
        median=statistics.median(xs),
        p95=xs[math.ceil(0.95 * len(xs)) - 1],
        max=xs[-1],
    )


def rate(values, numerator="passed"):
    counts = Counter(values)
    n = counts[True] + counts[False]
    return {
        numerator: counts[True],
        "total": n,
        "missing": counts[None],
        "percent": round(100 * counts[True] / n, 3) if n else None,
    }


def tally(values):
    return dict(sorted(Counter("unknown" if v is None else str(v) for v in values).items()))


def json_object(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def attempt(root, task, detail, audit, issues):
    """Match one public call to its raw diagnostic. Never pair by stage alone."""
    stage = name(detail["stage"])
    rid = name(detail.get("request_id") or detail.get("request"))
    path = root / (audit.get("evidence") or f"diagnostics/{stage}/{rid}.json")
    if not path.resolve().is_relative_to((root / "diagnostics").resolve()):
        raise ValueError(f"Unexpected diagnostic location {path}")
    diag = read(path)
    raw = diag.get("call") or {}
    if diag:
        if str(diag.get("task_id")) != str(task) or raw.get("request_id") != rid or raw.get("stage") != stage:
            raise ValueError(f"Mismatched diagnostic for task {task}, request {rid}: {path}")
    else:
        issues.append("no_raw_diagnostic")
    if audit and (audit.get("stage") != stage or audit.get("request") != rid):
        raise ValueError(f"Mismatched audit call for task {task}, request {rid}")
    # Keep the original elapsed time and usage even for a rejected response.
    fields = {**audit, **detail, **raw}
    usage = fields.get("usage") or {}
    timings = fields.get("server_timings") or {}
    domain = fields.get("understanding_domain") or fields.get("domain")
    row = {
        "request": rid,
        "stage": stage,
        "domain": domain,
        "model": fields.get("model"),
        "http_status": fields.get("http_status"),
        "prompt_sha": fields.get("prompt_sha256") or fields.get("prompt_sha"),
        "schema_sha": fields.get("schema_sha256") or fields.get("schema_sha"),
        "family": "jev" if stage == ROUTER else "qwen" if stage in QWEN else "other",
        "status": fields.get("status"),
        "retry_index": fields.get("retry_index", 0 if diag else None),
        "retry_reason": fields.get("retry_reason"),
        "finish": fields.get("finish_reason"),
        "error": fields.get("error_code") or fields.get("route_error") or audit.get("error"),
        "seconds": fields.get("elapsed_seconds", fields.get("latency_s", fields.get("seconds"))),
        "computed_tokens": timings.get("prompt_n", fields.get("computed_tokens")),
        "cached_tokens": (usage.get("prompt_tokens_details") or {}).get(
            "cached_tokens", timings.get("cache_n", fields.get("cached_tokens"))
        ),
        "diagnostic": str(path.relative_to(root)) if diag else None,
    }
    for k in ("prompt_tokens", "completion_tokens"):
        row[k] = usage.get(k, fields.get(k))
    error = raw.get("error")
    if isinstance(error, str) and error.startswith("ValueError: "):
        code = error.removeprefix("ValueError: ")
        if code.isidentifier():
            row["validation_error"] = code
    if any(detail.get(k) is not None and detail[k] != row[k] for k in ("status", "prompt_tokens", "completion_tokens")):
        issues.append("public_call_differs")
    if stage == ROUTER:
        row.update(
            routes=fields.get("routes"),
            clauses=fields.get("clauses"),
            guard=fields.get("guard_status"),
            readout=fields.get("readout_sha256"),
        )
    if stage in (CD, "failure_context", "dialogue_follow_up"):
        response = json_object(diag.get("response"))
        row["wire_intent"] = response.get("intent") or response.get("decision")
    if stage in (CD, "task_decomposition"):
        messages = (diag.get("request") or {}).get("messages") or [{}]
        payload = json_object(messages[-1].get("content"))
        row["split_input"] = payload.get("current_input" if stage == CD else "instruction")
    return row


def raw_inventory(root):
    """Fallback for legacy or interrupted batches without a complete turn trace."""
    tasks = defaultdict(list)
    for p in sorted((root / "diagnostics").glob("*/*.json"), key=lambda f: f.stat().st_mtime_ns):
        diagnostic = read(p)
        call = diagnostic.get("call") or {}
        if call.get("request_id") and diagnostic.get("task_id") is not None:
            tasks[str(diagnostic["task_id"])].append(
                {"request": call["request_id"], "stage": call["stage"], "evidence": str(p.relative_to(root))}
            )
    return tasks


def collect_calls(root, task, metrics, record, issues, inventory):
    """The current public trace spans the entire turn. Old traces covered only its last step."""
    public = index(metrics.get("model_call_details") or [], lambda d: d["request_id"], "public request")
    audited = index(record.get("calls") or [], lambda d: d["request"], "audited request")
    expected = metrics.get("model_stage_counts")
    scoped = expected is not None and Counter(x["stage"] for x in public.values()) == expected
    if scoped:
        # A restarted service can reuse numeric task IDs. Do not charge other
        # requests in an audit bucket to a turn with a complete scoped trace.
        ordered = list(public)
        if set(audited) - set(public):
            issues.append("extra_audit_requests_excluded")
    else:
        if not audited or (expected is not None and sum(expected.values()) > len(audited)):
            raw = inventory().get(str(task), [])
            if raw:
                audited = index(raw, lambda d: d["request"], "raw request")
                issues.append("raw_inventory_fallback")
        ordered = list(dict.fromkeys([*audited, *public]))
    if set(public) - set(audited):
        issues.append("audit_calls_missing")
    calls = [attempt(root, task, public.get(k) or audited[k], audited.get(k, {}), issues) for k in ordered]
    complete = bool(scoped or (audited and calls))
    if expected is not None and Counter(x["stage"] for x in calls) != expected:
        issues.append("stage_counts_mismatch")
        complete = False
    reported = metrics.get("model_calls")
    if type(reported) is int:
        if reported != len(calls):
            issues.append("reported_count_mismatch")
        if expected is not None or reported > len(calls):
            complete = complete and reported == len(calls)
        elif reported == len(calls):
            complete = True
    if not complete:
        issues.append("incomplete_call_inventory")
    return calls, complete


def costs(calls, complete):
    """A measured zero is valid. Missing a token count invalidates only that turn total."""
    result = {}
    for group in MODELS:
        subset = [c for c in calls if group == "all" or c["family"] == group]
        known = complete and (group == "all" or not any(c["family"] == "other" for c in calls))
        sums = {"calls": len(subset) if known else None}
        for k in COSTS:
            sums[k] = sum(c[k] for c in subset) if known and all(number(c[k]) for c in subset) else None
        result[group] = sums
    return result


def source_check(pages, calls):
    """Verify step offsets against the actual D or CD input, which can differ from the user text.

    This is an integrity check of accepted pages. It says nothing about
    whether boundaries are semantically appropriate or a task was omitted.
    """
    sources = {c["request"]: c.get("split_input") for c in calls}
    cursors = {}
    for page in pages:
        if not page.get("steps"):
            continue
        text = sources.get((page.get("call") or {}).get("request_id"))
        if not text:
            return None
        group = page.get("source_message")
        original, end = cursors.get(group, (text, 0))
        if original != text or end != page.get("covered_from"):
            return False
        for step in page["steps"]:
            start, stop = step.get("source_span") or (step.get("start"), step.get("end"))
            if start is None or stop is None:
                return None
            if not (
                end <= start < stop <= len(text)
                and text[start:stop] == step.get("source_text", step.get("instruction"))
            ):
                return False
            end = stop
        if end != page["covered_to"]:
            return False
        cursors[group] = text, end
    if cursors:
        return all(
            all(ch.isspace() or ch in "，,。.;；、!?！？" for ch in text[end:]) for text, end in cursors.values()
        )
    return None


def context(root, task, session, text, metrics, calls, issues):
    """Keep the model decision, effective schedule and journal revision distinct."""
    journal = {}
    if session:
        path = root / "runtime/tasks" / name(session) / "conversation/turns" / name(f"web-{task}.json")
        journal = read(path)
    turn = journal.get("turn") or {}
    if journal and (
        turn.get("session_id") != session
        or turn.get("turn_id") != f"web-{task}"
        or turn.get("raw_user_text", "").strip() != text.strip()
    ):
        raise ValueError(f"Stale conversation journal for {session}/{task}")
    revisions = (journal.get("goals") or {}).get("revisions") or []
    last = revisions[-1] if revisions and revisions[-1].get("turn") == f"web-{task}" else {}
    cd = metrics.get(CD) or journal.get(CD) or {}
    if metrics.get(CD) and journal.get(CD) and metrics[CD] != journal[CD]:
        issues.append("context_journal_mismatch")
    decision = cd.get("decision") or {}
    pages = [p for p in metrics.get("decomposition_pages") or [] if "covered_to" in p]
    source = decision.get("steps")
    if source is None and pages:
        source = [s for p in pages for s in p.get("steps", [])]
    segments = cd.get("segments") or []
    effective = cd.get("steps")
    flags = [b for s in segments for b in s.get("prepared", [])]
    reuse = metrics.get("semantic_reuse") or {}
    refs = [r.get("ref") for s in effective or [] for r in s.get("references", [])]
    return {
        "intent": decision.get("intent"),
        "journal_intent": last.get("intent"),
        "offsets_and_tail": source_check(pages, calls),
        "source_steps": source,
        "effective_steps": effective,
        "segments": segments,
        "valid_pages": len(pages),
        "continued_pages": sum(p.get("covered_from", 0) > 0 for p in pages),
        "prepared": flags.count(True),
        "reused": bool(reuse),
        "reuse_field": reuse.get("field"),
        "references": refs,
        "change": (decision.get("change") or {}).get("field"),
    }


def routing(calls, labels, ctx):
    """A route list is an ordered label, not an annotation of where to split text."""
    jev = [c for c in calls if c["stage"] == ROUTER]
    predictions = [r for c in jev for r in c["routes"] or []]
    result = {
        "predictions": predictions,
        "comparable": None,
        "exact": None,
        "guard_passed": None,
        "clauses_correct": None,
        "split_count_match": None,
    }
    if not labels:
        reason = "unlabelled"
    elif not isinstance(labels, list) or not set(labels) <= ROUTES:
        raise ValueError(f"Unknown route label {labels}")
    elif ctx["prepared"] or ctx["reused"]:
        reason = "prepared_or_reused"
    elif not jev:
        reason = "no_jev"
    elif len(jev) > 1:
        reason = "multiple_requests"
    elif not jev[0]["clauses"]:
        reason = "no_clause_trace"
    elif len(jev[0]["clauses"]) != len(labels):
        reason = "clause_count_differs"
    else:
        reason = "same_cardinality"
        if jev[0]["status"] == "succeeded" and len(predictions) == len(labels) and set(predictions) <= ROUTES:
            guard = jev[0]["guard"]
            result.update(
                exact=predictions == labels,
                guard_passed=guard == "passed" if guard else None,
                clauses_correct=sum(a == b for a, b in zip(predictions, labels)),
            )
        else:
            reason = "no_valid_prediction"
    if labels and ctx["source_steps"] is not None and not (ctx["prepared"] or ctx["change"]):
        result["split_count_match"] = len(ctx["source_steps"]) == len(labels)
    result["comparable"] = reason
    return result


def add_grades(root, suite, rows, dimensions_dir=None):
    """Join only task-scoped labels. Automatic effect checks are whole-turn evidence."""
    tasks = index((r for r in rows if r["task"] is not None), lambda r: r["task"], "task")
    for tag in (*CHECKERS, "dimensions"):
        base = dimensions_dir if tag == "dimensions" and dimensions_dir else root / "audit"
        path = base / f"{suite}_{tag}.json"
        data = read(path)
        seen = set()
        for grade in data.values() if isinstance(data, dict) else data:
            task = grade.get("task", grade.get("taskID"))
            if task is None and tag != "dimensions":
                continue
            if task not in tasks or task in seen:
                raise ValueError(f"Missing or duplicate task {task} in {path}")
            seen.add(task)
            row = tasks[task]
            if tag == "dimensions" and (
                not isinstance(grade.get("source"), str) or not grade["source"].strip()
                or not all(k in grade for k in ("row", "turn", "session"))
            ):
                raise ValueError(f"Missing grade identity/source for {task} in {path}")
            for k in ("session", "row", "turn", "user", "folder"):
                value = grade.get(k, row[k])
                if k == "row" and isinstance(value, int):
                    value = f"excel-row-{value:04d}"
                if value != row[k]:
                    raise ValueError(f"Stale grade ({k}) for {task} in {path}")
            if grade.get("directory") and not str(grade["directory"]).endswith(row["folder"]):
                raise ValueError(f"Wrong evidence directory for {task} in {path}")
            if tag == "dimensions":
                for key in DIMENSIONS:
                    if grade.get(key) is not None and not isinstance(grade[key], bool):
                        raise ValueError(f"Non-boolean {key} for {task} in {path}")
                    row["scores"][key] = grade.get(key)
                row["dimension_source"] = grade["source"]
                row["dimension_evidence"] = grade.get("evidence") or {}
                if not isinstance(row["dimension_evidence"], dict):
                    raise ValueError(f"Invalid dimension evidence for {task} in {path}")
                if grade.get("expected_routes") is not None:
                    labels = grade["expected_routes"]
                    if not isinstance(labels, list) or not labels or any(
                        not isinstance(label, str) or label not in ROUTES for label in labels
                    ):
                        raise ValueError(f"Invalid route labels for {task} in {path}")
                    if row["expected_routes"] and labels != row["expected_routes"]:
                        raise ValueError(f"Conflicting route labels for {task} in {path}")
                    row["expected_routes"] = labels
                    row["routing"] = routing(row["calls"], labels, row["context"])
            else:
                verdict = grade.get("semantics")
                ok = grade.get("ok", grade.get("good"))
                row["checkers"][tag] = verdict or ("ok" if ok is True else "failed" if ok is False else "unknown")


def observation(root, folder, browser, audit, row, inventory):
    result = read(folder / "task_result.json")
    request = read(folder / "task_request.json")
    start = read(folder / "start_task.json")
    text_file = folder / "instruction.txt"
    sources = [
        row["user"],
        start.get("command"),
        request.get("instruction"),
        browser.get("instruction"),
        audit.get("user"),
    ]
    if text_file.is_file():
        sources.append(text_file.read_text(encoding="utf-8"))
    if len({s.strip() for s in sources if s is not None}) > 1:
        raise ValueError(f"Instruction mismatch in {folder}")
    ids = {
        t
        for t in (result.get("taskID"), request.get("taskID"), browser.get("taskID"), audit.get("task"))
        if t is not None
    }
    sessions = {s for s in (row["session"], result.get("sessionID"), start.get("sessionID"), audit.get("session")) if s}
    if len(ids) > 1 or len(sessions) > 1 or (audit and audit.get("folder") != row["folder"]):
        raise ValueError(f"Task/session evidence mismatch in {folder}")
    task = next(iter(ids), None)
    row.update(
        task=task,
        session=next(iter(sessions), None),
        browser=browser.get("status"),
        language=start.get("language") or row["language"],
        audited=bool(audit),
        classification=browser.get("classification"),
        outcome=result.get("outcome"),
        code=(result.get("error") or {}).get("code"),
        issues=[],
        calls=[],
        checkers={},
        scores={},
        complete=False,
    )
    if task is None:
        row["missing"] = result.get("status") or browser.get("status") or "missing"
        row["reason"] = result.get("reason") or browser.get("reason") or browser.get("error")
        return row
    issues = row["issues"]
    if not result.get("outcome"):
        issues.append("no_terminal_outcome")
    if not audit:
        issues.append("no_audit")
    elif audit.get("status") != row["outcome"] or audit.get("code") != row["code"]:
        raise ValueError(f"Stale audit outcome in {folder}")
    sync = audit.get("sync") or {}
    errors = list(sync.get("issues") or [])
    proof = sync.get("ok")
    image = folder / "screenshot.png"
    if sync.get("image_sha256") and (
        not image.is_file() or hashlib.sha256(image.read_bytes()).hexdigest() != sync["image_sha256"]
    ):
        errors.append("screenshot_file_changed")
    if errors:
        proof = False
    if proof is True and not sync.get("image_sha256"):
        proof = None
        issues.append("missing_screenshot_hash")
    if proof is None:
        issues.append("no_sync_audit")
    metrics = result.get("metrics") or {}
    calls, complete = collect_calls(root, task, metrics, audit, issues, inventory)
    ctx = context(root, task, row["session"], row["user"], metrics, calls, issues)
    controls = audit.get("control") or []
    timing = metrics.get("task_timing") or {}
    identity = sync.get("identity") or {}
    row.update(
        sync=proof,
        sync_errors=errors,
        capture=sync.get("source"),
        missing_identity=[k for k in identity if result.get(k) is None],
        conflicting_identity=[k for k in identity if result.get(k) not in (None, identity[k])],
        acquire_lease_s=timing.get("acquire_lease_s"),
        lease_state=(result.get("recovery_context") or {}).get("lease_state"),
        legacy_code=(result.get("error") or {}).get("legacy_code"),
        stages=[c["domain"] or c["stage"] for c in calls],
        before_digest=read(folder / "before_scene_identity.json").get("sceneDigest"),
        executed=result.get("executed"),
        planned=bool(result.get("plan")),
        control_requests=[c.get("request") for c in controls],
        verified_runs=sum(
            bool(c.get("matched") and c.get("sim_success") and c.get("verified") and c.get("acknowledged"))
            for c in controls
        ),
        oracle=audit.get("oracle"),
        complete=complete,
        calls=calls,
        context=ctx,
        elapsed=timing.get("agent_through_release_s"),
        queue=timing.get("queue_s"),
        understanding=timing.get("understand_plan_s"),
        cost=costs(calls, complete),
        routing=routing(calls, row["expected_routes"], ctx),
    )
    return row


def load_suite(root, suite, *, dimensions_dir=None, with_grades=True):
    """Expand the input manifest first, so absent sessions and skipped turns stay visible."""
    root = root.resolve()
    inventory = cache(lambda: raw_inventory(root))
    base = root / name(suite)
    manifests = [base / "input.json"] if (base / "input.json").is_file() else list(base.glob("*/input.json"))
    if len(manifests) != 1:
        raise ValueError(f"Expected exactly one batch input.json under {base}, found {len(manifests)}")
    batch = manifests[0].parent
    manifest = read(manifests[0])["sessions"]
    summary = read(batch / "summary.json")
    health = (summary.get("health") or {}).get("agent") or {}
    audit = read(root / "audit" / f"{suite}_evidence.json")
    if any(d.get("suite") != suite for d in audit):
        raise ValueError(f"Wrong suite in {suite} audit")
    evidence = index(audit, lambda d: (d["row"], d["turn"]), "audit turn")
    browser = index(summary.get("turns") or [], lambda d: (d["session"], d["turn"]), "browser turn")
    meta = index([read(p) for p in (batch / "sessions").glob("*/session.json")], lambda x: x["name"], "session")
    records = []
    for i, spec in enumerate(manifest, 1):
        case = spec.get("name") or f"session-{i:03d}"
        session = meta.get(case) or {}
        setup = browser.pop((case, 0), None)
        first = browser.get((case, 1)) or setup or {}
        row = name(session.get("outputName") or first.get("output_name") or case)
        folder = batch / "sessions" / row
        original = read(folder / "original_scene.json")
        # Browser load order increments these counters even for identical fixtures.
        initial = {k: v for k, v in original.items() if k not in {"scene_version", "scene_sub_version"}}
        instructions = spec["instructions"]
        expectations = spec.get("turn_expectations") or [{}] * len(instructions)
        for n, (text, gold) in enumerate(zip(instructions, expectations, strict=True), 1):
            turn = browser.pop((case, n), {})
            sub = folder / "turns" / f"{n:04d}"
            labels = (
                gold.get("routes")
                or (gold.get("assertions") or {}).get("expected_routes")
                or (spec.get("expected_assertions") or {}).get("expected_routes")
            )
            entry = {
                "suite": suite,
                "case": spec.get("test_id") or case,
                "row": row,
                "turn": n,
                "folder": str(sub.relative_to(root)),
                "user": text,
                "session": session.get("sessionID"),
                "history": digest(instructions[: n - 1]),
                "scene": spec.get("scene"),
                "initial": digest(initial) if initial else None,
                "language": spec.get("response_language"),
                "catalog": session.get("runtime_catalog_revision") or health.get("ols_catalog_revision"),
                "expected_routes": labels,
                "control_mode": (health.get("capabilities") or {}).get("control"),
                "expected_outcome": gold.get("outcome") or spec.get("expected_outcome"),
            }
            item = observation(root, sub, turn, evidence.pop((row, n), {}), entry, inventory)
            if setup and item.get("missing") == "missing":
                item.update(missing="session_setup_failed", reason=setup.get("error"))
            records.append(item)
    if evidence or browser:
        raise ValueError(f"Turns outside {suite} manifest: {list(evidence)[:3]}, {list(browser)[:3]}")
    if not records:
        raise ValueError(f"No scheduled turns for {suite}")
    index(records, lambda x: (x["case"], x["turn"]), "test_id/turn")
    if with_grades:
        add_grades(root, suite, records, dimensions_dir)
    return records


def attempts_summary(calls):
    return dict(
        attempts=len(calls),
        status=tally(c["status"] for c in calls),
        errors=tally(c["error"] for c in calls if c["error"]),
        validation_errors=tally(c["validation_error"] for c in calls if c.get("validation_error")),
        retries=sum((c["retry_index"] or 0) > 0 for c in calls),
        retry_unknown=sum(c["retry_index"] is None for c in calls),
        wire_intents=tally(c["wire_intent"] for c in calls if c.get("wire_intent") and c["status"] == "succeeded"),
        rejected_intents=tally(c["wire_intent"] for c in calls if c.get("wire_intent") and c["status"] == "failed"),
        **{k: profile(c[k] for c in calls) for k in (*COSTS, "computed_tokens", "cached_tokens")},
    )


def turn_costs(rows):
    result = {k: profile(r[k] for r in rows) for k in ("elapsed", "queue", "acquire_lease_s", "understanding")}
    for group in MODELS:
        result[group] = {k: profile(r["cost"][group][k] for r in rows) for k in ("calls", *COSTS)}
    return result


def route_summary(sent):
    labelled = [r for r in sent if r["expected_routes"]]
    comparable = [r for r in labelled if r["routing"]["exact"] is not None]
    non_motion = [
        r
        for r in labelled
        if "robot_task" not in r["expected_routes"] and set(r["expected_routes"]) & {"scene_edit", "scene_query"}
    ]
    return {
        "labelled": len(labelled),
        "coverage": tally(r["routing"]["comparable"] for r in sent),
        "guard": tally(c["guard"] for r in sent for c in r["calls"] if c["stage"] == ROUTER),
        "passed_guard_and_exact": rate(r["routing"]["guard_passed"] and r["routing"]["exact"] for r in comparable),
        "predictions": tally(label for r in sent for label in r["routing"]["predictions"]),
        "comparable_clauses": sum(len(r["expected_routes"]) for r in comparable),
        "correct_clauses": sum(r["routing"]["clauses_correct"] for r in comparable),
        "split_count_match": rate(r["routing"]["split_count_match"] for r in labelled),
        "edit_or_query_without_robot": {
            "labelled_tasks": len(non_motion),
            "complete_calls": sum(r["complete"] for r in non_motion),
            "audited": sum(r["audited"] for r in non_motion),
            "raw_robot_route": sum("robot_task" in r["routing"]["predictions"] for r in non_motion),
            "allowed_robot_route": sum(
                any(c.get("guard") == "passed" and "robot_task" in (c["routes"] or []) for c in r["calls"])
                for r in non_motion
            ),
            "routed_to_robot_u": sum(any(c["domain"] == "robot_task" for c in r["calls"]) for r in non_motion),
            "skill_requests": sum(any(c["stage"] == "skill_planning" for c in r["calls"]) for r in non_motion),
            "plans": sum(r["planned"] for r in non_motion),
            "dispatch_receipts": sum(bool(r["control_requests"]) for r in non_motion),
            "reported_execution": sum(r["executed"] is True for r in non_motion),
        },
    }


def summarize(rows):
    sent = [r for r in rows if r["task"] is not None]
    finished = [r for r in sent if r["outcome"] is not None]
    calls = [c for r in sent for c in r["calls"]]
    ctx = [r["context"] for r in sent]
    stages = defaultdict(list)
    for call in calls:
        stage = call["stage"]
        if call["domain"]:
            stage += "." + call["domain"]
        stages[stage].append(call)
    scores = {k: rate(r["scores"].get(k) for r in sent) for k in DIMENSIONS}
    scores["jev"] = rate(r["routing"]["exact"] for r in sent)
    multi = [r for r in sent if r.get("dimension_evidence", {}).get("requires_multiple_steps") is True]
    known = [r for r in sent if r["complete"]]
    return {
        "cases": len({(r["suite"], r["case"]) for r in rows}),
        "scheduled": len(rows),
        "submitted": len(sent),
        "finished": len(finished),
        "complete_costs": sum(r["complete"] for r in sent),
        "unsubmitted": tally(r["missing"] for r in rows if r["task"] is None),
        "issues": tally(flag for r in rows for flag in set(r["issues"])),
        "browser": tally(r["browser"] for r in rows),
        "oracle": tally(r["oracle"] for r in sent),
        "outcomes": tally(r["outcome"] for r in sent),
        "explicit_outcome_match": rate(
            r["outcome"] == r["expected_outcome"] if r["expected_outcome"] and r["outcome"] else None for r in sent
        ),
        "codes": tally(r["code"] for r in finished if r["code"]),
        "legacy_codes": tally(r["legacy_code"] for r in finished if r["legacy_code"]),
        "historical": {k: rate((r["code"] == k for r in finished), "incidents") for k in HISTORICAL},
        "synchronized": rate(r["sync"] for r in sent),
        "captures": tally(r["capture"] for r in sent),
        "sync_errors": tally(k for r in sent for k in r["sync_errors"]),
        "result_identity_missing": sum(
            "result_identity" in r["sync_errors"] and bool(r["missing_identity"]) for r in sent
        ),
        "result_identity_conflicts": sum(
            "result_identity" in r["sync_errors"] and bool(r["conflicting_identity"]) for r in sent
        ),
        "dispatch_receipts": sum(len(r["control_requests"]) for r in sent),
        "verified_runs": sum(r["verified_runs"] for r in sent),
        "accuracy": scores,
        "dimension_sources": tally(r.get("dimension_source") for r in sent),
        "dimension_skips": tally(
            f"{key}: {reason}"
            for r in sent
            for key, reason in r.get("dimension_evidence", {}).items()
            if key.endswith("_skip")
        ),
        "multi_step_split": rate(r["scores"].get("split") for r in multi),
        "routing": route_summary(sent),
        "checkers": {tag: tally(r["checkers"].get(tag) for r in sent) for tag in CHECKERS},
        "context": {
            "cd_intent": tally(x["intent"] for x in ctx),
            "journal_intent": tally(x["journal_intent"] for x in ctx),
            "cd_calls_per_turn": tally(r["stages"].count(CD) for r in known),
            "legacy_turns": sum(not LEGACY.isdisjoint(r["stages"]) for r in known),
            "mixed_protocol_turns": sum(CD in r["stages"] and not LEGACY.isdisjoint(r["stages"]) for r in known),
            "offsets_and_tail": rate(x["offsets_and_tail"] for x in ctx),
            "references": tally(k for x in ctx for k in x["references"]),
            "source_steps": profile(len(x["source_steps"]) if x["source_steps"] is not None else None for x in ctx),
            "effective_steps": profile(
                len(x["effective_steps"]) if x["effective_steps"] is not None else None for x in ctx
            ),
            "multi_step": sum(len(x["source_steps"] or []) > 1 for x in ctx),
            "long_turns": sum(len(x["source_steps"] or []) > 6 for x in ctx),
            "valid_pages": sum(x["valid_pages"] for x in ctx),
            "continued_pages": sum(x["continued_pages"] for x in ctx),
            "prepared_steps": sum(x["prepared"] for x in ctx),
            "prepared_turns": sum(bool(x["prepared"]) for x in ctx),
            "reused_turns": sum(x["reused"] for x in ctx),
            "reuse_fields": tally(x["reuse_field"] for x in ctx if x["reused"]),
            "reuse_without_jev_u": sum(
                (r["context"]["reused"] or bool(r["context"]["prepared"]))
                and r["complete"]
                and not any(c["stage"] in (ROUTER, "task_understanding") for c in r["calls"])
                for r in sent
            ),
        },
        "per_turn": turn_costs(sent),
        "first_turn": turn_costs([r for r in sent if r["turn"] == 1]),
        "later_turns": turn_costs([r for r in sent if r["turn"] > 1]),
        "model_ids": tally(c["model"] for c in calls),
        "stage_paths": tally(" → ".join(r["stages"]) or "no_calls" for r in known),
        "router_weights": tally(c.get("readout") for c in calls if c["stage"] == ROUTER),
        "catalog_revisions": tally(r["catalog"] for r in sent),
        "control_modes": tally(r["control_mode"] for r in sent),
        "attempts": {
            g: attempts_summary([c for c in calls if g == "all" or c["family"] == g]) for g in (*MODELS, "other")
        },
        "stages": {k: attempts_summary(v) for k, v in sorted(stages.items())},
    }


def align_reason(a, b):
    if not a or not b:
        return "v2_only" if a else "v3_only"
    for key in ("user", "history", "scene"):
        if a[key] != b[key]:
            return f"different_{key}"
    if a["task"] is None or b["task"] is None:
        if a["task"] is None and b["task"] is None:
            return "neither_submitted"
        return "v2_unsubmitted" if a["task"] is None else "v3_unsubmitted"
    if not a["outcome"] or not b["outcome"]:
        return "missing_outcome"
    if not (a["initial"] and b["initial"]):
        return "missing_initial_scene"
    for key in ("initial", "language", "catalog", "control_mode"):
        if a[key] != b[key]:
            return f"different_{key}"
    return "aligned"


def align(left, right):
    key = lambda r: (r["case"], r["turn"])
    old = index(left, key, "V2 case/turn")
    new = index(right, key, "V3 case/turn")
    for ident in sorted(set(old) | set(new)):
        a, b = old.get(ident), new.get(ident)
        reason = align_reason(a, b)
        headers = (
            "suite",
            "row",
            "turn",
            "session",
            "task",
            "user",
            "outcome",
            "code",
            "missing",
            "sync",
            "elapsed",
            "cost",
            "before_digest",
            "expected_routes",
            "expected_outcome",
        )
        info = {
            "case": ident[0],
            "turn": ident[1],
            "reason": reason,
            "v2": {k: a.get(k) for k in headers} if a else None,
            "v3": {k: b.get(k) for k in headers} if b else None,
        }
        yield info, a, b


def common_scores(matched, key):
    """Never compare rates over different subsets as a paired improvement."""
    counts = Counter()
    for a, b in matched:
        if key == "jev":
            if a["expected_routes"] != b["expected_routes"]:
                continue
            x, y = a["routing"]["exact"], b["routing"]["exact"]
        elif key == "sync":
            x, y = a["sync"], b["sync"]
        else:
            x, y = a["scores"].get(key), b["scores"].get(key)
        if x is not None and y is not None:
            counts[x, y] += 1
    return {
        "total": counts.total(),
        "missing": len(matched) - counts.total(),
        "both_passed": counts[True, True],
        "both_failed": counts[False, False],
        "v2_only_passed": counts[True, False],
        "v3_only_passed": counts[False, True],
    }


def paired(rows):
    """One observation per requested pair. A shared baseline can match several repetitions."""
    matched = [(a, b) for info, a, b in rows if info["reason"] == "aligned"]

    def changes(get):
        return profile(get(b) - get(a) if number(get(a)) and number(get(b)) else None for a, b in matched)

    delta = {"elapsed": changes(lambda r: r["elapsed"])}
    for group in MODELS:
        delta[group] = {k: changes(lambda r, g=group, field=k: r["cost"][g][field]) for k in ("calls", *COSTS)}
    same_digest = rate(
        a["before_digest"] == b["before_digest"] if a["before_digest"] and b["before_digest"] else None
        for a, b in matched
    )
    return {
        "alignment": tally(i["reason"] for i, _, _ in rows),
        "matched": len(matched),
        "same_before_digest": same_digest,
        "common_scores": {k: common_scores(matched, k) for k in (*DIMENSIONS, "jev", "sync")},
        "different_route_labels": sum(a["expected_routes"] != b["expected_routes"] for a, b in matched),
        "different_outcome_labels": sum(a["expected_outcome"] != b["expected_outcome"] for a, b in matched),
        "transitions": tally(f"{a['outcome']} → {b['outcome']}" for a, b in matched),
        "v2": summarize([a for a, _ in matched]),
        "v3": summarize([b for _, b in matched]),
        "delta_v3_minus_v2": delta,
    }


def fmt(value):
    if value is None:
        return "—"
    return f"{value:.3f}" if isinstance(value, float) else str(value)


def fraction(score):
    hits = score.get("passed", score.get("incidents"))
    return f"{hits}/{score['total']}" if score["total"] else "—"


def distribution(data):
    return "、".join(f"{k} {v}" for k, v in sorted(data.items())) or "—"


def markdown(report):
    """Short, human-readable companion to the full numeric profiles."""
    groups = list(report["suites"].items())
    groups += [(f"{side} 合计", s) for side, s in report["totals"].items()
               if sum(tag.startswith(f"{side}/") for tag in report["suites"]) > 1]
    lines = ["# 仿真 Brain 浏览器批次对照", "",
             ("每个批次保留全部计划指令。相同版本的合计只纳入每个批次一次。"
             "任务以实际 taskID 为准，失败也计入。缺少依据的数值显示为 —。"), ""]

    def table(title, header, rows):
        lines.extend([f"## {title}", "", "| " + " | ".join(header) + " |",
                      "|" + "---|" * len(header)])
        lines.extend("| " + " | ".join(fmt(cell).replace("|", "\\|") for cell in row) + " |"
                     for row in rows)
        lines.append("")

    table("任务与截图", ["批次", "组", "计划轮次", "提交", "有结果", "调用记录完整", "同步/已核验", "未提交原因"],
          ((tag, s["cases"], s["scheduled"], s["submitted"], s["finished"], s["complete_costs"],
            fraction(s["synchronized"]), distribution(s["unsubmitted"])) for tag, s in groups))
    table("实际结果与证据缺口", ["批次", "结果", "终态错误码", "截图问题", "结果场景字段缺失", "结果场景字段冲突", "其他证据问题"],
          ((tag, distribution(s["outcomes"]), distribution(s["codes"]),
            distribution(s["sync_errors"]), s["result_identity_missing"], s["result_identity_conflicts"],
            distribution(s["issues"])) for tag, s in groups))
    lines.extend([("计划来自批次 input.json。截图同步沿用 evidence.py 的回执和图像检查，另复核截图文件散列。"
                  "缺审计时保留实际请求和任务结果，截图不作判定。"), ""])
    if report["pairs"]:
        pairs = list(report["pairs"].items())
        if len(pairs) > 1:
            pairs.append(("全部配对", report["paired"]))
        table("同例配对", ["V2 → V3", "对齐", "未对齐原因", "轮前场景摘要相同/已知", "平均任务耗时差 s",
                          "平均 Qwen 次数差", "平均 JEV 次数差"],
              ((tag, p["matched"], distribution({k: v for k, v in p["alignment"].items() if k != "aligned"}),
                fraction(p["same_before_digest"]), p["delta_v3_minus_v2"]["elapsed"].get("mean"),
                p["delta_v3_minus_v2"]["qwen"]["calls"].get("mean"),
                p["delta_v3_minus_v2"]["jev"]["calls"].get("mean")) for tag, p in pairs))
        lines.extend([("按用例编号、轮次、当前输入、此前用户指令、指定场景和初始场景内容对齐。"
                      "初始场景忽略浏览器加载时的版本计数，后续轮次保留两版执行结果造成的分歧。"
                      "差值为 V3 减 V2，每项只用两边均有测量值的配对。重复指定同一基线时按配对次数加权。"), ""])
        comparable = [(tag, key, x["total"], x["both_passed"], x["v2_only_passed"],
                       x["v3_only_passed"], x["both_failed"])
                      for tag, p in pairs for key, x in p["common_scores"].items() if x["total"]]
        if comparable:
            table("双方均有判定的同例", ["批次", "项目", "可比轮次", "均通过", "仅 V2 通过", "仅 V3 通过", "均未通过"],
                  comparable)
        groups += [(f"{tag} 对齐 {side}", p[side]) for tag, p in pairs for side in ("v2", "v3")
                   if p["matched"] and (tag == "全部配对" or len(p["alignment"]) > 1)]

    table("任务耗时与调用", ["批次", "任务 n", "中位 s", "P95 s", "平均调用次数", "平均 Qwen 次数", "平均 JEV 次数",
                              "模型耗时 n", "模型中位 s", "模型 P95 s"],
          ((tag, t["elapsed"]["n"], t["elapsed"].get("median"), t["elapsed"].get("p95"),
            *(t[g]["calls"].get("mean") for g in MODELS),
            t["all"]["seconds"]["n"], t["all"]["seconds"].get("median"), t["all"]["seconds"].get("p95"))
           for tag, s in groups for t in [s["per_turn"]]))
    lines.extend([("任务耗时来自 task_timing.agent_through_release_s。模型耗时为每任务各次请求时间之和，"
                  "含失败及重试。平均调用次数按有完整调用记录的任务计算，明确未调用记零。P95 取向上取整的顺序统计量。"), ""])
    table("模型请求及用量", ["批次", "模型", "次数", "失败", "重试", "输入 token", "输出 token",
                             "耗时 n", "单次中位 s", "单次 P95 s"],
          ((tag, g, a["attempts"], a["status"].get("failed", 0), a["retries"],
            *(f"{fmt(a[key].get('total'))} ({a[key]['n']})" for key in COSTS[1:]),
            a["seconds"]["n"], a["seconds"].get("median"), a["seconds"].get("p95"))
           for tag, s in groups for g in MODELS for a in [s["attempts"][g]]))
    lines.extend([("JEV 按 decision_router 请求计次，同一请求可处理多个子句。"
                  "括号为有 token 记录的请求数。输入为提示总量，未扣缓存。"), ""])
    table("历史错误发生轮次", ["批次", *HISTORICAL],
          ((tag, *(fraction(s["historical"][k]) for k in HISTORICAL)) for tag, s in groups))
    lines.extend(["错误只统计最终任务 error.code，分母为有终态结果的任务。模型内部失败单列。", ""])
    table("上下文决策", ["批次", "C+D 已采纳意图", "会话日志意图", "旧协议轮次", "新旧协议同轮"],
          ((tag, distribution(x["cd_intent"]) if CD in s["stages"] else "—",
            distribution(x["journal_intent"]), x["legacy_turns"], x["mixed_protocol_turns"])
           for tag, s in groups for x in [s["context"]]))
    table("复用与拆分", ["批次", "原文位置一致/可核验", "多步", "超过六步", "续页", "复用标记", "预备步骤", "复用且无 JEV/U"],
          ((tag, fraction(x["offsets_and_tail"]), x["multi_step"], x["long_turns"], x["continued_pages"],
            x["reused_turns"], x["prepared_steps"], x["reuse_without_jev_u"])
           for tag, s in groups for x in [s["context"]]))
    lines.extend([("会话日志记录目标修订，可能与已采纳的模型意图不同。原文位置核验使用实际进入 D 或 C+D 的输入。"
                  "多步计本轮模型切出的子句，预备步骤计调度记录中的 prepared 标记。"), ""])
    table("有标注的分项", ["批次", "上下文", "拆分", "其中要求多步", "JEV 有标签", "JEV 顺序正确", "绑定", "技能"],
          ((tag, fraction(a["context"]), fraction(a["split"]), fraction(s["multi_step_split"]), s["routing"]["labelled"],
            fraction(a["jev"]), fraction(a["binding"]), fraction(a["skill"]))
           for tag, s in groups for a in [s["accuracy"]]))
    lines.extend([("各项为正确数/可判定数。JEV 仅比较具备输入或外部预标注路由、单次有效 JEV 返回、子句数一致且未复用的轮次。"
                  "其他分项取独立 dimensions 标注。上下文分类、步骤数量、浏览器通过与整体检查均不替代分项判分。"), ""])
    if any(src.startswith("grade_v3/") for _, s in groups for src in s["dimension_sources"]):
        lines.extend([("grade_v3 矩阵按原指令和外部动作边界核验拆分。上下文比较历史指代和规范化目标 ID，"
                      "绑定比较有证据的实际编辑、查询或计划对象。技能只核对有明确预期的计划动作、顺序、目标和指定手臂。"
                      "未提交、缺少证据和不适用均不进相应分母。逐轮依据见 turns.jsonl 的 dimension_evidence。"), ""])
    table("独立整轮检查", ["批次", *CHECKERS],
          ((tag, *(distribution(s["checkers"][k]) for k in CHECKERS)) for tag, s in groups))
    table("阶段请求", ["批次", "阶段", "次数", "失败", "重试", "中位 s", "P95 s", "输入 token", "输出 token"],
          ((tag, k, a["attempts"], a["status"].get("failed", 0), a["retries"],
            a["seconds"].get("median"), a["seconds"].get("p95"),
            a["prompt_tokens"].get("total"), a["completion_tokens"].get("total"))
           for tag, s in report["suites"].items() for k, a in s["stages"].items()))
    lines.extend([("详细口径和各项样本量见 [summary.json](summary.json)。"
                  "[轮次](turns.jsonl)、[请求](attempts.jsonl)、[配对](alignment.jsonl)可按版本、批次、会话和任务编号追溯。"), ""])
    return "\n".join(lines)


def dump_jsonl(path, rows):
    with path.open("w", encoding="utf-8") as stream:
        for item in rows:
            stream.write(json.dumps(item, ensure_ascii=False, allow_nan=False) + "\n")


def compare(root, out, pairs=(), v2=(), v3=(), baseline_root=None, v2_dimensions=None, v3_dimensions=None):
    roots = {"v2": (baseline_root or root / "baseline").resolve(), "v3": root.resolve()}
    dimensions = {"v2": v2_dimensions, "v3": v3_dimensions}
    names = {"v2": [a for a, _ in pairs] + list(v2), "v3": [b for _, b in pairs] + list(v3)}
    if not any(names.values()) or len(set(map(tuple, pairs))) != len(pairs):
        raise ValueError("Provide one or more unique --pair V2 V3, --v2 TAG or --v3 TAG")
    data = {}
    totals = {}
    for side, suites in names.items():
        selected = []
        for suite in dict.fromkeys(suites):
            rows = load_suite(roots[side], suite, dimensions_dir=dimensions[side])
            data[side, suite] = rows
            selected.extend(rows)
        index(
            (r for r in selected if r["task"] is not None), lambda r: (r["session"], r["task"]), f"{side} task source"
        )
        index((c for r in selected for c in r["calls"]), lambda c: c["request"], f"{side} call source")
        totals[side] = summarize(selected)
    aligned = []
    matches = {}
    for a, b in pairs:
        rows = list(align(data["v2", a], data["v3", b]))
        label = f"{a} → {b}"
        matches[label] = paired(rows)
        for info, _, _ in rows:
            info["pair"] = label
        aligned.extend(rows)
    report = {
        "schema": "fusion_browser_comparison.v1",
        "roots": {k: str(v) for k, v in roots.items()},
        "dimensions": {k: str((dimensions[k] or v / "audit").resolve()) for k, v in roots.items()},
        "suites": {f"{k}/{tag}": summarize(rows) for (k, tag), rows in data.items()},
        "totals": totals,
        "pairs": matches,
        "paired": paired(aligned),
    }
    if (out / "input.json").exists() or (out / "sessions").exists():
        raise ValueError("Use a separate output directory, not a browser batch")
    out.mkdir(parents=True, exist_ok=True)
    dump_jsonl(
        out / "turns.jsonl",
        (
            dict(
                side=k,
                **{f: value for f, value in r.items() if f != "calls"},
                requests=[c["request"] for c in r["calls"]],
            )
            for (k, _), rows in data.items()
            for r in rows
        ),
    )
    dump_jsonl(
        out / "attempts.jsonl",
        (
            dict(side=k, suite=suite, row=r["row"], turn=r["turn"], task=r["task"], session=r["session"], order=i, **c)
            for (k, suite), rows in data.items()
            for r in rows
            for i, c in enumerate(r["calls"], 1)
        ),
    )
    dump_jsonl(out / "alignment.jsonl", (i for i, _, _ in aligned))
    (out / "summary.json").write_text(
        json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2) + "\n", encoding="utf-8"
    )
    (out / "report.md").write_text(markdown(report), encoding="utf-8")
    return report


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("root", type=Path)
    p.add_argument("--baseline-root", type=Path, help="V2 evidence root (default ROOT/baseline)")
    p.add_argument("--v2-dimensions", type=Path, help="Override V2 directory for TAG_dimensions.json")
    p.add_argument("--v3-dimensions", type=Path, help="Override V3 directory for TAG_dimensions.json")
    p.add_argument("--out", required=True, type=Path, help="Separate output directory")
    p.add_argument("--pair", action="append", nargs=2, metavar=("V2", "V3"), default=[])
    p.add_argument("--v2", action="append", default=[], metavar="TAG", help="Additional V2 suite")
    p.add_argument("--v3", action="append", default=[], metavar="TAG", help="Additional V3 suite")
    args = p.parse_args()
    result = compare(args.root, args.out, args.pair, args.v2, args.v3, args.baseline_root,
                     args.v2_dimensions, args.v3_dimensions)
    for key, s in result["suites"].items():
        print(
            key,
            f"submitted {s['submitted']}/{s['scheduled']}",
            "Qwen",
            s["attempts"]["qwen"]["attempts"],
            "JEV",
            s["attempts"]["jev"]["attempts"],
            "sync",
            fraction(s["synchronized"]),
            "issues",
            s["issues"],
        )
    for key, stats in result["pairs"].items():
        print(key, stats["alignment"])
    print(args.out / "report.md")


if __name__ == "__main__":
    main()
