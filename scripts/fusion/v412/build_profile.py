"""Build an isolated preview-only R1 profile. Never edit the source configuration."""

import argparse
import json
import secrets
from pathlib import Path

from robot_agent_brain.v4.vision import write


def generate(folder, template, world_id="workspace-01", robot="robot-01"):
    folder = folder.resolve()
    folder.mkdir(parents=True, exist_ok=False, mode=0o700)
    cfg = json.loads(template.read_text())
    cfg.update(
        world_config=str(folder / "private.json"),
        output_dir=str(folder / "brain"),
        execution_enabled=False,
        execution_workspace_root=str(folder / "requests"),
        fusion_evidence_dir=str(folder / "traces"),
    )
    control = secrets.token_hex(32)
    write(
        folder / "private.json",
        {
            "database": "world.sqlite3",
            "graph_first": False,  # V4.12 replay requires the legacy placement callback.
            "world_id": world_id,
            "robot_id": robot,
            "brain_token": secrets.token_hex(32),
            "controllers": [{"robot_id": robot, "token": control}],
        },
    )
    write(
        folder / "controller.json",
        {"token": control, "receiver_token": secrets.token_hex(32), "robot": robot},
    )
    for key in ["private.json", "controller.json"]:
        (folder / key).chmod(0o600)
    write(folder / "profile.json", cfg)
    return folder


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    p.add_argument(
        "--template",
        type=Path,
        default=Path("var/integration-r1/20261228-0047/live/preview.json"),
    )
    args = p.parse_args()
    generate(args.folder, args.template)
