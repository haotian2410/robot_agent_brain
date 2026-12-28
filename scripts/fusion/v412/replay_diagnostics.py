"""Reproduce technical abstentions from archived parser tokens, without model calls."""

from __future__ import annotations

import argparse
import sys
import traceback
from pathlib import Path
from types import SimpleNamespace

from robot_agent_brain.semantic_planning.engine import Engine
from robot_agent_brain.semantic_planning.parser import Token
from robot_agent_brain.web.gateway import durable_json

sys.path.insert(0, str(Path(__file__).resolve().parent))
from replay_single import load, read_cases


def diagnose(root):
    selected = {
        r["id"]: r for r in load(root / "cases.json") if r.get("outcome") == "technical"
    }
    records = []
    for case, mode, observation, _ in read_cases():
        name = mode + "-" + case["id"]
        if name not in selected:
            continue
        result = load(root / selected[name]["source"])
        trace = result["previous"]["trace"]
        slots = trace.get("robot_slots") or {}
        if not slots.get("tokens"):
            records.append({"name": name, "reason": "no_parser_tokens"})
            continue
        tokens = [Token(**x) for x in slots["tokens"]]
        engine = SimpleNamespace(parser=SimpleNamespace(parsers={}))
        detail = {
            "name": name,
            "instruction": case["text"],
            "trace": slots,
            "fallback": result["current"]["reason"],
            "source": selected[name]["source"],
        }
        try:
            # This invokes the original binder directly, before CameraProbe's
            # LookupError recovery. It never invokes a model or controller.
            Engine.ground(
                engine,
                trace["gate"]["operation"],
                case["text"],
                tokens,
                observation,
                case["modes"][mode]["arms"],
                {"semantic_ms": 0},
                visual=mode != "sim_truth",
            )
        except LookupError:
            detail["stack"] = traceback.format_exc()
        records.append(detail)
    durable_json(root / "technical.json", records)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    diagnose(parser.parse_args().out)
