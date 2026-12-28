"""Single-session demonstration using the same policy as the isolated test.

Run through live46.py with the two isolated local endpoints. A shell argument
is one user turn. Scenes are never written back to an input path.
"""

import argparse
import json
from pathlib import Path
from uuid import uuid4

from guarded46 import GuardedLab
from edit46 import objects
from paths46 import ROOT, read, save
from runtime46 import Dual, Engine
from seal46 import check
from service46 import EMPTY


def delta(before, after):
    old, new = objects(before), objects(after)
    return dict(
        added=sorted(new.keys() - old.keys()),
        removed=sorted(old.keys() - new.keys()),
        changed=sorted(i for i in old.keys() & new.keys() if old[i] != new[i]),
    )


def walkthrough(commands, scene=EMPTY, new_task_at=()):
    check()
    root = ROOT / "playground" / uuid4().hex
    root.mkdir(parents=True)
    print(root, flush=True)
    lab = GuardedLab(root)
    summary = []
    try:
        lab.start(scene)
        engine = Engine(lab.svc.app)
        try:
            for n, text in enumerate(commands, 1):
                hook = Dual(lab, engine)
                event = lab.turn(text, hook=hook, new=n in new_task_at, retry=True)
                event["route"] = hook.trace
                result = event["result"]
                proof = root / f"turn-{n:02}.json"
                save(proof, event)
                gate = hook.trace.get("gate", {})
                latest = read(lab.current)
                if latest["scene"] != event["after"] or result.get("executed"):
                    raise RuntimeError("isolated state diverged")
                row = dict(
                    turn=n,
                    input=text,
                    lane=hook.trace["lane"],
                    reason=hook.trace.get("reason"),
                    operation=hook.trace.get("operation"),
                    calls=event["model_calls"],
                    embeddings=gate.get("embedding_calls", 0),
                    status=result.get("outcome"),
                    error=(result.get("error") or {}).get("code"),
                    reply=result.get("reply"),
                    revision=latest["revision"],
                    commits=event["commits"],
                    diff=delta(event["before"], event["after"]),
                    executed=False,
                    elapsed_ms=event["ms"],
                    evidence=proof.name,
                )
                summary.append(row)
                print(json.dumps(row, ensure_ascii=False), flush=True)
                save(root / "summary.json", summary)
        finally:
            engine.close()
    finally:
        lab.close()
    return root


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description="仅对隔离目录内的仿真副本操作，机器人仅预览。")
    cli.add_argument("--scene", type=Path, help="本地完整 Scene JSON，默认为空场景")
    cli.add_argument(
        "--new-task-at",
        type=int,
        action="append",
        default=[],
        help="明确标为新任务的轮次，从 1 开始，可多次提供",
    )
    cli.add_argument("commands", nargs="+", help="每个带引号的参数代表一轮指令")
    args = cli.parse_args()
    if any(i < 1 or i > len(args.commands) for i in args.new_task_at):
        cli.error("轮次超出本次会话范围")
    walkthrough(args.commands, read(args.scene) if args.scene else EMPTY, args.new_task_at)
