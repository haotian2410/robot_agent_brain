"""Publish compatible contracts. Verify the old fixtures against the current schema."""

import json
import shutil
import sys
import zipfile
from pathlib import Path

from jsonschema import Draft202012Validator

from robot_agent_brain.v4.vision import write
from robot_agent_brain.world.handoff import HANDOFF_SCHEMA, validate_handoff
from robot_agent_brain.world.types import WorldEvent, WorldSnapshot

out, old = map(Path, sys.argv[1:])
base = Path("docs/v4")
for name, data in [
    ("world_graph", WorldSnapshot.model_json_schema()),
    ("world_event", WorldEvent.json_schema()),
    ("task_handoff", HANDOFF_SCHEMA),
]:
    data.setdefault("$schema", "https://json-schema.org/draft/2020-12/schema")
    Draft202012Validator.check_schema(data)
    write(out / (name + ".schema.json"), data)
examples = out / "control_examples"
for p in examples.glob("old*.json"):
    trace = json.loads(p.read_text())
    WorldSnapshot.model_validate(trace["state"])
    Draft202012Validator(WorldSnapshot.model_json_schema()).validate(trace["state"])
    for event in trace["events"]:
        WorldEvent.validate_python(
            {
                k: v
                for k, v in event.items()
                if k
                not in [
                    "at_ns",
                    "world_revision",
                    "before",
                    "after",
                    "bindings",
                    "world_id",
                    "duplicate",
                ]
            }
        )
shutil.copytree(old / "control_examples", examples / "v412", dirs_exist_ok=True)
for f in (examples / "v412").glob("*.task.json"):
    validate_handoff(json.loads(f.read_text()))
for tag in ("before", "held", "arrived", "placed"):
    WorldSnapshot.model_validate_json((examples / "v412" / (tag + ".json")).read_text())
shutil.copytree(old / "mock_controller", out / "mock_controller", dirs_exist_ok=True)
shutil.copyfile(base / "world_graph_v413.md", out / "world_graph_v413.md")
update = (base / "world_graph_v413.md").read_text()
WorldEvent.validate_python(json.loads(update.split("```json")[1].split("```")[0]))
for name in ("world_graph_api.md", "task_handoff_api.md"):
    source = (
        (base / name)
        .read_text()
        .replace("V4.12", "V4.13", 1)
        .replace("本次联调实录", "V4.12 兼容联调实录")
        .replace("交付包 `control_examples/`", "交付包 `control_examples/v412/`")
    )
    heading, text = source.split("\n", 1)
    (out / name).write_text(
        heading
        + "\n\n请先阅读 [V4.13 身份核验与回写示例](world_graph_v413.md)。本轮模拟证据见 `control_examples/old*-*.json`。\n"
        + text
    )
with zipfile.ZipFile(out / "control_kit.zip", "w", zipfile.ZIP_DEFLATED) as z:
    for name in [
        "world_graph_api.md",
        "world_graph_v413.md",
        "task_handoff_api.md",
        "*.schema.json",
        "control_examples/**/*",
        "mock_controller/*",
    ]:
        for p in out.glob(name):
            if p.is_file():
                z.write(p, p.relative_to(out))
