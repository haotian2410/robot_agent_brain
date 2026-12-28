"""Exercise V4.6-R2 on a private sim_truth world. The default demo remains unchanged."""

from argparse import ArgumentParser
from pathlib import Path
from unittest.mock import patch

import walkthrough46

from fastedit_r2 import Revised
from locked_r2 import checked
from paths46 import read
from service46 import EMPTY


def main():
    parser = ArgumentParser(description="纯仿真副本对话。机器人操作只生成预览。")
    parser.add_argument("--scene", type=Path, help="仅读取本地完整 Scene JSON。默认从空场景开始。")
    parser.add_argument(
        "--new-task-at", action="append", type=int, default=[], help="显式开始新任务的轮次，从 1 开始。"
    )
    parser.add_argument("commands", nargs="+", help="每轮输入作为一个独立参数。")
    args = parser.parse_args()
    if any(not 1 <= n <= len(args.commands) for n in args.new_task_at):
        parser.error("新任务起点超出输入范围")
    checked()
    with patch.object(walkthrough46, "Engine", Revised):
        walkthrough46.walkthrough(
            args.commands, read(args.scene) if args.scene else EMPTY, args.new_task_at
        )


if __name__ == "__main__":
    main()
