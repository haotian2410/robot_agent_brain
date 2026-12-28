"""Offline photo/event entry. Only creates preview bundles."""

import argparse
import json
from pathlib import Path

from ..models.qwen_http import QwenHTTPProvider
from ..web.protocol import loopback_url
from .vision import RealVisionProvider, SimulationVisionProvider, preview


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    choose = cli.add_mutually_exclusive_group(required=True)
    choose.add_argument("--image", type=Path)
    choose.add_argument("--event", type=Path)
    cli.add_argument("--task")
    cli.add_argument("--camera-id", type=int)
    cli.add_argument("--mode", choices=["real", "sim_vision"], default="real")
    cli.add_argument("--arms", type=int, choices=[1, 2], default=1)
    cli.add_argument("--output", type=Path, required=True)
    cli.add_argument("--base-url", default="http://127.0.0.1:8080/v1")
    cli.add_argument("--model", default="qwen3.8-27b")
    args = cli.parse_args()
    if args.event:
        if args.task or args.mode != "real":
            cli.error("task_agent events supply their own task and require real mode")
        event = json.loads(args.event.read_text())
        task = event["data"]["task_description"]
        frame = RealVisionProvider.notification(event, args.camera_id)
        frame.meta.update(
            {
                k: event[k]
                for k in ("event_id", "task_key", "observation_revision")
                if k in event
            }
        )
    else:
        task = args.task
        cls = RealVisionProvider if args.mode == "real" else SimulationVisionProvider
        frame = cls(args.image.read_bytes(), args.camera_id)
    if not task or not task.strip():
        cli.error("task required")
    loopback_url(args.base_url)
    model = QwenHTTPProvider(args.base_url, args.model, live_catalog=False)
    value = preview(model, args.output, frame, task, mode=args.mode, arms=args.arms)
    print(json.dumps(value, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
