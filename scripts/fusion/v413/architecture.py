"""Draw a versioned, editable SVG using the R1 report's visual language."""

import sys
from pathlib import Path

from scripts.fusion.v412.architecture import (
    BLUE,
    BODY,
    GOLD,
    GREEN,
    INK,
    PURPLE,
    SLATE,
    Diagram,
    render,
)


def build(out):
    d = Diagram()
    d.root[0].text = "Brain V4.13 共享状态图与按需身份复核"
    d.root[
        1
    ].text = "控制回执维护实际状态。新观测先做全帧匹配，任务相关的歧义才复核一次。"
    d.text(66, 85, "Brain V4.13", 48, BLUE.ink, True)
    d.text(430, 85, "共享物体状态图与按需身份复核", 48, INK, True)
    d.text(2010, 80, "真机 · 仿真真实   /   隔离联调", 25, SLATE.ink, True, "end")
    d.text(
        68,
        143,
        "物理身份跨帧保留，像素坐标只属于当前有效画面。纯仿真继续读取 Scene。",
        27,
        BODY,
    )

    def panel(name, x, y, w, p, title, code, lines):
        with d.group(name):
            d.card(x, y, w, 290, p, title, code)
            for j, (a, b) in enumerate(lines):
                d.row(x + 30, y + 128 + 85 * j, a, b, p)

    xs = [68, 776, 1484]
    y = 210
    w = 530
    panel(
        "observation",
        xs[0],
        y,
        w,
        GOLD,
        "现场观测",
        "RGB",
        [
            ("首次盘点，后续复用或局部更新", "相机移动、导航后旧框失效"),
            ("原始类别与稳定类别分存", "颜色只供指令筛选，不给身份打分"),
        ],
    )
    panel(
        "association",
        xs[1],
        y,
        w,
        BLUE,
        "全帧一对一关联",
        "Python",
        [
            ("先锁定控制端明确核实的编号", "其余比较类名、同视角框和三维位置"),
            ("双向比较最佳与次佳候选", "依据已绑定的支撑物复查位置关系"),
        ],
    )
    panel(
        "pending",
        xs[2],
        y,
        w,
        PURPLE,
        "局部图复核",
        "27B",
        [
            ("只处理当前任务依赖的疑点", "一次批量对照历史与当前局部图"),
            ("核对候选、重复 ID 与持物冲突", "证据不足、无旧图或失败时保留待核验"),
        ],
    )
    d.across(598, 776, 350, GOLD.accent, "当前帧")
    d.across(1306, 1484, 350, PURPLE.accent, "相关歧义")
    panel(
        "control",
        xs[0],
        650,
        w,
        GREEN,
        "控制端回写",
        "模拟",
        [
            ("抓取、导航、放置、开合", "稳定 ID 与已确认位置优先"),
            ("纠正错误关联或物理状态", "回执按事件去重，失败保留已确认部分"),
        ],
    )
    panel(
        "store",
        xs[1],
        650,
        w,
        PURPLE,
        "共享状态图",
        "SQLite",
        [
            ("按版本校验后原子写入", "稳定实体、视野、关系、持物与历史"),
            ("保留当前观测编号和候选集合", "真机按工作区，仿真真实按场景会话"),
        ],
    )
    panel(
        "planner",
        xs[2],
        650,
        w,
        BLUE,
        "统一任务规划",
        "Brain",
        [
            ("JEV + Stanza 或完整 Qwen", "共享绑定逻辑，已持有时复用持物"),
            ("未知目标交接语义和定位要求", "指定历史实例仍不明确时请求澄清"),
        ],
    )
    d.across(598, 776, 780, GREEN.accent, "已确认")
    d.down(1041, 500, 650, BLUE.accent, "关联结果入图")
    d.path("M 1749 500 V 558 H 1244 V 640", PURPLE.accent, 3.5)
    d.arrow(1244, 650, 0, 1, PURPLE.accent)
    d.text(1475, 544, "已复核的候选", 21, PURPLE.ink, True, "middle")
    d.across(1306, 1484, 766, PURPLE.accent, "读取状态", dash=True)
    d.across(1306, 1484, 862, SLATE.accent, "预测单独保存", back=True, dash=True)
    d.path("M 1749 940 V 1020 H 333 V 950", BLUE.accent, 3.5)
    d.arrow(333, 940, 0, -1, BLUE.accent)
    d.text(
        1041,
        1004,
        "轻量 Task 交接    ·    技能、依赖、角色和用户约束    ·    两种视觉模式均不实际下发",
        24,
        BLUE.ink,
        True,
        "middle",
    )
    d.text(66, 1111, "同一个实体在不同阶段的证据", 32, INK, True)
    d.text(2012, 1107, "示意    /    控制端按稳定 ID 回写", 23, SLATE.ink, False, "end")
    for i, (name, details, sub, p) in enumerate(
        [
            ("桌面 · 实体 7", "位于桌面 1", "当前画面可定位", BLUE),
            ("抓取确认", "arm1 持有实体 7", "旧桌面框失效", GREEN),
            ("导航确认", "实体 7 随机器人移动", "历史位置仍可查询", GREEN),
            ("放置确认", "实体 7 位于货架 12", "三维位置有效，新框待定位", GREEN),
        ]
    ):
        x = 68 + 512 * i
        d.rect(x, 1150, 410, 208, p.paper, 18, p.border)
        d.text(x + 23, 1204, name, 29, p.ink, True)
        d.text(x + 23, 1265, details, 25, INK)
        d.text(x + 23, 1315, sub, 22, BODY)
        if i < 3:
            d.across(x + 410, x + 512, 1254, GREEN.accent)
    d.text(
        68,
        1445,
        "V4.12 以类别、颜色和单候选筛选。V4.13 分开记录物理事实与视觉关联，普通观测无权改写已确认的放置结果。",
        24,
        SLATE.ink,
    )
    svg = out / "architecture.svg"
    svg.write_bytes(d.to_bytes())
    render(svg, svg.with_suffix(".png"))


if __name__ == "__main__":
    build(Path(sys.argv[1]))
