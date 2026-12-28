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
    d.root[0].text = "Brain V4.14 用户触发规划与控制端回写"
    d.root[1].text = "Brain 仅在用户请求时规划。执行期间控制端独立维护共享状态。"
    d.text(66, 85, "Brain V4.14    /    用户触发规划与控制端回写", 48, INK, True)
    d.text(2010, 80, "真机 · 仿真真实   /   隔离联调", 25, SLATE.ink, True, "end")
    d.text(
        68,
        143,
        "用户请求触发一次整批规划。控制端在执行期间独立更新状态，回执不会启动大模型。",
        27,
        BODY,
    )

    def card(i, title, code, p, lines):
        x = [68, 776, 1484][i % 3]
        y = 210 if i < 3 else 650
        with d.group("stage-" + str(i)):
            d.card(x, y, 530, 290, p, title, code)
            for j, (a, b) in enumerate(lines):
                d.row(x + 30, y + 128 + 85 * j, a, b, p)

    card(
        0,
        "用户发来新信息",
        "请求",
        BLUE,
        [
            ("读取会话目标和共享图版本", "纯仿真继续使用 Scene 真值"),
            ("按工作区或仿真会话隔离", "历史计划与实际反馈分开读取"),
        ],
    )
    card(
        1,
        "物体与角色绑定",
        "按需",
        GOLD,
        [
            ("首次有图时建立物体清单", "后续按稳定 ID 和历史关系绑定"),
            ("空间筛选或身份不明才补图", "普通缺失目标保留语义"),
        ],
    )
    card(
        2,
        "生成整批 Task",
        "Brain",
        BLUE,
        [
            ("快路或完整 Qwen 规划", "保留技能、依赖与用户约束"),
            ("当前画面有效才给二维点", "不可见时保留 description"),
        ],
    )
    d.across(598, 776, 350, BLUE.accent, "读取状态")
    d.across(1306, 1484, 350, GOLD.accent, "角色约束")
    d.down(1749, 500, 650, BLUE.accent, "整批交接")
    card(
        5,
        "自主执行",
        "模拟",
        GREEN,
        [
            ("控制端负责找物、导航和技能执行", "新发现的实例由控制端关联或新增"),
            ("定位、抓取、移动、放置后回写", "执行期不调用 Brain 选点"),
        ],
    )
    card(
        4,
        "共享物体状态图",
        "SQLite",
        PURPLE,
        [
            ("版本校验、原子写入、重复去重", "保存位置、持物、历史与证据来源"),
            ("只更新已确认的物理事实", "失败保留部分成果，预测另存"),
        ],
    )
    card(
        3,
        "等待下一条消息",
        "空闲",
        SLATE,
        [
            ("回执到达只更新状态", "不主动抓图、复核、规划或重发"),
            ("下一次请求读取最新版本", "原位置可查，旧像素不可沿用"),
        ],
    )
    d.across(1306, 1484, 780, GREEN.accent, "控制回执", back=True)
    d.across(598, 776, 780, PURPLE.accent, "持久化", back=True)
    d.path("M 333 650 V 510", BLUE.accent, 3.5)
    d.arrow(333, 500, 0, -1, BLUE.accent)
    d.text(360, 580, "仅新消息触发", 22, BLUE.ink, True)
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
        "控制端负责维护物理状态。两种视觉模式只生成预览和模拟交接，不向机械臂下发命令。",
        24,
        SLATE.ink,
    )
    svg = out / "architecture.svg"
    svg.write_bytes(d.to_bytes())
    render(svg, svg.with_suffix(".png"))


if __name__ == "__main__":
    build(Path(sys.argv[1]))
