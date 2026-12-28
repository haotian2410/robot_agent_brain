"""Replay the archived V4.11 camera contracts, with no network or motion.

The replay provider reads the raw archived response for the exact requested
model stage. No target IDs, prompts, selected tasks or points are injected
directly into the compiler. This measures adapter parity, not VLM accuracy.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

from jsonschema.exceptions import ValidationError

from robot_agent_brain.semantic_planning.frame import request_scope
from robot_agent_brain.v4.vision import RealVisionProvider, preview
from robot_agent_brain.web.gateway import durable_json


def load(path):
    return json.loads(path.read_bytes())


class RecordedModel:
    def __init__(self, archive):
        self.archive = archive
        self.calls = []

    def _call(self, stage, prompt, parts, schema, *, retry_index, **kwargs):
        name = f"{stage}-{retry_index}"
        self.calls.append(name)
        answer = load(self.archive / (name + ".response.json"))
        raw = answer["choices"][0]["message"]["content"]
        return json.loads(raw)


def normalized_commands(packet):
    """Observation IDs are nonces. Verify each locally before comparing."""
    result = []
    for cmd in packet["commands"]:
        params = cmd["parameters"]
        point = params["PlaceOn"]["placement_2d"]
        for name in ("camera_id", "observation_id", "image_size", "image_sha256"):
            assert point[name] == packet[name], name
        assert point["coordinate_system"] == "image_normalized_1000"
        result.append(
            {
                "command_id": cmd["command_id"],
                "skill": cmd["skill_name"],
                "arm": cmd["arm"],
                "source": params["PickUp"]["target"],
                "target": params["PlaceOn"]["target"],
                "depends_on": cmd["depends_on"],
                "step": cmd["source_step"],
                "point_xy": point["point_xy"],
                "pixel_xy": point["pixel_xy"],
            }
        )
    return result


def replay(archive, destination):
    cases = {row["id"]: row for row in load(archive / "frozen_cases.json")}
    result = []
    for prior in load(archive / "results.json"):
        key = prior["id"]
        case = cases[key]
        folder, output = archive / key, destination / key
        photo = (folder / "original.rgb").read_bytes()
        assert hashlib.sha256(photo).hexdigest() == case["sha256"]
        ref = load(folder / "commands.preview.json")
        service = RecordedModel(folder)
        report = {
            "id": key,
            "instruction": case["text"],
            "calls": service.calls,
            "validated": False,
        }
        result.append(report)
        try:
            # No hand attestations in this photo-only corpus. The parser must
            # never run a shortcut on unconfirmed hand state.
            with request_scope(SimpleNamespace(), None, {}, "real"):
                preview(
                    service,
                    output,
                    RealVisionProvider(photo, ref["camera_id"]),
                    case["text"],
                    mode="real",
                )
            fresh = load(output / "commands.preview.json")
            assert not fresh["dispatchable"] and not fresh["executed"]
            assert not fresh["light_task"] and fresh["status"] == "ready"
            assert not (output / "commands.json").exists()
            old = normalized_commands(ref)
            new = normalized_commands(fresh)
            report.update(
                before=old,
                after=new,
                image=case["sha256"],
                expected_calls=[c["prefix"] for c in load(folder / "calls.json")],
            )
            report.update(
                validated=bool(new)
                and old == new
                and report["expected_calls"] == service.calls
            )
        except (OSError, ValueError, KeyError, AssertionError, ValidationError) as exc:
            report["problem"] = f"{type(exc).__name__}: {exc}"[:400]
        print(key, report["validated"], report.get("problem", "")[:100])
    durable_json(destination / "review.json", result)
    assert result and all(r["validated"] for r in result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("archive", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    args.destination.mkdir(exist_ok=False, parents=True)
    replay(args.archive, args.destination)
