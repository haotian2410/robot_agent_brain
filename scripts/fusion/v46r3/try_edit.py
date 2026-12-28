"""CLI for private R3 sessions, including object focus and follow-up corrections.

The simulator reads the supplied snapshot and writes only to an independent UUID
under the run's playground. No controller process is configured.
"""

from argparse import ArgumentParser
from pathlib import Path
from unittest.mock import patch

import walkthrough46
from fastedit_r3 import FastEdit
from guard_r3 import LocalLab, WithEvidence
from lock_r3 import checked
from paths46 import read
from service46 import EMPTY


def main():
    cli = ArgumentParser(description="纯仿真编辑实验。只操作副本，机器人技能仅预览。")
    cli.add_argument("--scene", type=Path, help="本地完整 Scene JSON，默认从空场景开始")
    cli.add_argument(
        "--new-task-at",
        type=int,
        default=[],
        action="append",
        help="显式开始新任务的轮次，首轮为 1",
    )
    cli.add_argument("commands", nargs="+", help="每一轮作为独立的命令行参数")
    opts = cli.parse_args()
    if any(n < 1 or n > len(opts.commands) for n in opts.new_task_at):
        cli.error("新任务起点超出轮次范围")
    checked()
    scene = read(opts.scene) if opts.scene else EMPTY
    with patch.multiple(
        walkthrough46, GuardedLab=LocalLab, Dual=WithEvidence, Engine=FastEdit
    ):
        return walkthrough46.walkthrough(opts.commands, scene, opts.new_task_at)


if __name__ == "__main__":
    main()
