"""Versioned, optional row/turn expectations for existing batch sources."""
import hashlib
import json
from pathlib import Path
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field


class TurnExpectation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    case_id: str
    pair_id: str
    session: str
    turn: int = Field(ge=1)
    instruction: str
    response_language: Literal["zh-CN", "en-US"] | None = None
    expected_outcome: str
    assertions: dict = Field(default_factory=dict)
    roles: dict = Field(default_factory=dict)


class Expectations(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Literal[1]
    source_sha256: str
    turns: list[TurnExpectation] = Field(min_length=1)


def load_expectations(path, loaded):
    if path is None:
        return {}
    data = Expectations.model_validate_json(Path(path).read_bytes())
    if hashlib.sha256(loaded["path"].read_bytes()).hexdigest() != data.source_sha256:
        raise ValueError("batch_expectations_source_mismatch")
    if loaded["kind"] == "sessions":
        turns = {(s.name, n): text for s in loaded["sessions"] for n, text in enumerate(s.instructions, 1)}
    else:
        turns, counts = {}, {}
        for case in loaded["cases"]:
            group = case.session_group
            counts[group] = counts.get(group, 0) + 1
            turns[group, counts[group]] = case.instruction
    out, unique, pairs = {}, set(), set()
    for item in data.turns:
        key = (item.session, item.turn)
        if item.case_id in unique or key in out or item.pair_id in pairs:
            raise ValueError(f"batch_expectation_duplicate: {item.case_id}")
        if turns.get(key) != item.instruction:
            raise ValueError(f"batch_expectation_instruction_mismatch: {key}")
        unique.add(item.case_id)
        pairs.add(item.pair_id)
        out[key] = item
    return out


def plan_document(result):
    plan = result.get("plan") or result.get("commands")
    if not plan and isinstance(result.get("artifacts"), dict):
        path = result["artifacts"].get("commands")
        if isinstance(path, str) and Path(path).is_file():
            plan = json.loads(Path(path).read_text())
    if not isinstance(plan, dict) or not plan.get("commands"):
        raise ValueError("plan_commands_evidence_missing")
    if plan.get("schema_version") == "4.1":
        from .contracts.commands_sequence_v41 import CommandsFileV41
        parsed = CommandsFileV41.model_validate(plan)
        arms = {cmd.command_id: cmd.arm for cmd in parsed.commands}
        for cmd in plan["commands"]:
            if any(arms[dep] == cmd["arm"] for dep in cmd.get("depends_on", [])):
                raise ValueError("plan_same_arm_dependency")
        actual_map = result.get("command_operation_map")
        if actual_map is not None and actual_map != parsed.command_operation_map():
            raise ValueError("plan_operation_map_mismatch")
    else:
        from .contracts.commands_atomic import AtomicCommandsFile
        AtomicCommandsFile.model_validate(plan)
    return plan


def semantic_stats(rows):
    from collections import Counter, defaultdict
    import math
    samples = defaultdict(list)
    counts = Counter()
    dimensions = defaultdict(Counter)
    for row in rows:
        counts[row.get("semantic_classification") or row["status"]] += 1
        oracle = row.get("oracle") or {}
        for check in oracle.get("checks", []):
            dimension = check["name"]
            dimensions[dimension]["evaluated"] += 1
            dimensions[dimension]["correct"] += int(check["passed"])
        if oracle.get("actual_outcome") and oracle.get("expected_outcome"):
            wants = oracle["expected_outcome"] == "clarification_required"
            got = oracle["actual_outcome"] == "clarification_required"
            key = "expected_clarification" if wants else "unexpected_clarification"
            dimensions[key]["evaluated"] += 1
            dimensions[key]["observed"] += int(got)
        metrics = (row.get("result") or row.get("report") or {}).get("metrics", {})
        for stage, seconds in metrics.get("task_timing", {}).items():
            if stage.endswith("_s") and isinstance(seconds, (float, int)):
                samples[stage].append(seconds)
        calls = metrics.get("model_call_details", metrics.get("model_calls"))
        if isinstance(calls, list):
            samples["model_calls_per_turn"].append(len(calls))
        elif type(calls) is int and calls >= 0:
            samples["model_calls_per_turn"].append(calls)
    quantiles = {}
    for key, values in samples.items():
        ordered = sorted(values)
        quantiles[key] = {"n": len(values), **{f"p{q}": ordered[math.ceil(len(values)*q/100)-1] for q in (50,95)}}
    return {"classifications": dict(counts), "samples": quantiles, "dimensions": dict(dimensions)}


def compare_paired(zh, en):
    """Both languages must pass their own oracle on the same fixture role."""
    def indexed(summary):
        rows = {}
        for row in summary.get("turns", summary.get("cases", [])):
            key = row.get("pair_id")
            if key:
                if key in rows:
                    raise ValueError("duplicate_pair_result: " + key)
                rows[key] = row
        return rows
    left, right = indexed(zh), indexed(en)
    totals = {"both_correct": 0, "evaluated": 0, "unavailable": 0}
    pairs = {}
    for key in sorted(left.keys() | right.keys()):
        statuses = []
        for row in (left.get(key, {}), right.get(key, {})):
            status = row.get("status", "missing")
            if status == "failed" and not row.get("oracle"):
                status = "missing_oracle"
            if status == "passed" and (row.get("oracle") or {}).get("status") not in {
                    "passed", "expected_clarification", "expected_safe_rejection"}:
                status = "missing_oracle"
            statuses.append(status)
        available = all(s in {"passed", "failed"} for s in statuses)
        totals["evaluated" if available else "unavailable"] += 1
        totals["both_correct"] += statuses == ["passed", "passed"]
        pairs[key] = dict(zip(("zh-CN", "en-US"), statuses))
    return {"totals": totals, "pairs": pairs}


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Compare independent zh/en batch assertions by pair ID.")
    for name in ("zh", "en"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    print(json.dumps(compare_paired(json.loads(args.zh.read_text()), json.loads(args.en.read_text())),
                     indent=2, ensure_ascii=False))
