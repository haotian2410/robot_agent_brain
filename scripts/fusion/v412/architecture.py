"""Create the editable Brain V4.12 diagram and render it with librsvg.

Run as python scripts/fusion/v412/architecture.py [output_directory].
Only architecture.svg and architecture.png are written. On Ubuntu, /usr/bin/python3
can supply PyGObject even if Brain runs in its own Python environment.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

WIDTH, HEIGHT = 2080, 1500
ROOT = Path(__file__).resolve().parents[3]
DEFAULT = ROOT / "var/fusion-v412/20261228-192052"
INK, BODY, MUTED = "#112D48", "#314B64", "#536B82"
WHITE = "#FFFFFF"


@dataclass(frozen=True)
class Palette:
    ink: str
    accent: str
    paper: str
    border: str


BLUE = Palette("#0C508B", "#2872BC", "#E8F3FF", "#A8CAEB")
GOLD = Palette("#8C4C09", "#B9660B", "#FFF1D9", "#F1CD91")
GREEN = Palette("#0A654B", "#138668", "#E0F5EE", "#9AD7C5")
PURPLE = Palette("#564296", "#7758BA", "#EEEAFD", "#C7B9F1")
SLATE = Palette("#3E5770", "#627B94", "#EEF3F8", "#CBD8E6")


class Diagram:
    def __init__(self):
        self.root = ET.Element(
            "svg",
            xmlns="http://www.w3.org/2000/svg",
            width=str(WIDTH),
            height=str(HEIGHT),
            viewBox=f"0 0 {WIDTH} {HEIGHT}",
            role="img",
        )
        self.here = self.root
        self.add("title").text = "Brain V4.12 共享物体状态图与轻量任务交接"
        self.add("desc").text = (
            "视觉模式下，大脑根据用户指令和共享图生成技能参数。"
            "模拟控制端读取实体与位置，用事件回写抓取、导航、观测及放置结果。"
            "图下方展示饮料从桌面到货架的跨区转移。"
        )
        self.rect(0, 0, WIDTH, HEIGHT, "#F7F9FD")

    def add(self, tag, **attr):
        return ET.SubElement(
            self.here, tag, {k.replace("_", "-"): str(v) for k, v in attr.items()}
        )

    @contextmanager
    def group(self, key):
        previous = self.here
        self.here = self.add("g", id=key)
        try:
            yield
        finally:
            self.here = previous

    def rect(self, x, y, w, h, fill, r=0, stroke="none", sw=2):
        self.add(
            "rect",
            x=x,
            y=y,
            width=w,
            height=h,
            rx=r,
            fill=fill,
            stroke=stroke,
            stroke_width=sw,
        )

    def text(self, x, y, content, size=24, color=BODY, bold=False, anchor="start"):
        self.add(
            "text",
            x=x,
            y=y,
            fill=color,
            font_family="Noto Sans CJK SC,Microsoft YaHei,PingFang SC,sans-serif",
            font_size=size,
            font_weight=700 if bold else 400,
            text_anchor=anchor,
        ).text = content

    def path(self, data, c, sw=3, dash=False):
        attrs = {
            "d": data,
            "stroke": c,
            "stroke_width": sw,
            "fill": "none",
            "stroke_linecap": "round",
            "stroke_linejoin": "round",
        }
        if dash:
            attrs["stroke_dasharray"] = "10 9"
        self.add("path", **attrs)

    def arrow(self, x, y, dx, dy, c):
        # Separate arrowheads remain editable in SVG editors without marker support.
        self.add(
            "polygon",
            points=f"{x},{y} {x - dx * 16 + dy * 8},{y - dy * 16 - dx * 8} {x - dx * 16 - dy * 8},{y - dy * 16 + dx * 8}",
            fill=c,
        )

    def across(self, left, right, y, color, label="", back=False, dash=False):
        end = left if back else right
        direction = -1 if back else 1
        self.path(
            f"M {right if back else left} {y} H {end - 10 * direction}",
            color,
            3.5,
            dash,
        )
        self.arrow(end, y, direction, 0, color)
        if label:
            self.text((left + right) / 2, y - 17, label, 21, color, True, "middle")

    def down(self, x, y1, y2, color, label):
        self.path(f"M{x} {y1} V{y2 - 8}", color, 3.5)
        self.arrow(x, y2, 0, 1, color)
        self.text(x + 18, (y1 + y2) / 2 + 7, label, 21, color, True)

    def card(self, x, y, w, h, palette, title, code):
        self.rect(x, y, w, h, WHITE, 24, palette.border)
        self.rect(x + 1, y + 1, w - 2, 82, palette.paper, 23)
        self.rect(x + 1, y + 42, w - 2, 41, palette.paper)
        self.text(x + 30, y + 54, title, 32, palette.ink, True)
        self.text(x + w - 27, y + 51, code, 20, palette.ink, True, "end")

    def row(self, x, y, title, sub, palette):
        self.text(x, y, title, 26, palette.ink, True)
        self.text(x, y + 36, sub, 23, BODY)

    def chip(self, x, y, w, caption, palette):
        self.rect(x, y, w, 45, palette.paper, 12)
        self.text(x + w / 2, y + 31, caption, 22, palette.ink, True, "middle")

    def to_bytes(self):
        ET.indent(self.root)
        return ET.tostring(self.root, encoding="utf-8", xml_declaration=True)


def build():
    d = Diagram()
    with d.group("heading-and-key"):
        d.text(62, 80, "Brain V4.12", 49, BLUE.ink, True)
        d.path("M 375 38 V 87", "#B6C7D9", 3)
        d.text(408, 80, "共享物体状态图与轻量任务交接", 47, INK, True)
        for x, label, color, dashed in (
            (1400, "任务流", BLUE.accent, False),
            (1604, "读取状态", PURPLE.accent, True),
            (1835, "写入数据", GREEN.accent, False),
        ):
            d.across(x, x + 57, 66, color, dash=dashed)
            d.text(x + 72, 74, label, 22, BODY, True)

    with d.group("scope"):
        for x, w, key, label, p in (
            (64, 564, "sim_truth", "纯仿真保持原 Scene 路径", SLATE),
            (648, 700, "sim_vision", "按场景会话隔离，重置后换图", BLUE),
            (1368, 648, "real", "授权工作区持久化，按机器人记录持物", GREEN),
        ):
            d.rect(x, 121, w, 73, p.paper, 16)
            d.text(x + 24, 166, key, 23, p.ink, True)
            d.text(x + w - 24, 166, label, 23, p.ink, False, "end")

    with d.group("brain-planning"):
        d.card(64, 235, 516, 346, BLUE, "Brain 任务规划", "视觉模式")
        d.row(94, 359, "用户指令与操作记忆", "引用历史目标、当前位置和持物状态", BLUE)
        d.row(94, 441, "JEV + Stanza 快路", "独立单任务直接提取技能参数", BLUE)
        d.row(94, 523, "Qwen 完整规划", "处理修订、长程任务和必要的澄清", BLUE)

    with d.group("task-envelope"):
        d.card(728, 235, 624, 346, GOLD, "轻量任务交接", "task.handoff.json")
        d.text(758, 365, "PickAndPlace   ·   饮料 #7  →  货架 #12", 28, GOLD.ink, True)
        d.text(758, 411, "携带图 ID 与版本、机器人 ID 和请求 ID", 24)
        d.text(758, 454, "保留手臂、顺序、依赖及用户指定条件", 24)
        d.text(758, 497, "目标未知时传语义，标记待定位", 24)
        d.chip(758, 516, 278, "已持有源物用 PlaceOn", GOLD)
        d.chip(1048, 516, 274, "二维点绑定观测版本", GOLD)

    with d.group("mock-controller"):
        d.card(1500, 235, 516, 346, GREEN, "控制端", "模拟联调")
        d.row(
            1530, 359, "查图并重新定位", "用稳定 ID 查现场，缺少 ID 时按语义找", GREEN
        )
        d.row(1530, 441, "规划技能内部动作", "自主安排抓取、导航和放置顺序", GREEN)
        d.row(
            1530, 523, "到达后按需请求二维点", "只使用当前有效视野，过期画面失效", GREEN
        )

    with d.group("vision-ingest"):
        d.card(64, 738, 516, 374, BLUE, "视觉观测", "RGB / VLM")
        d.row(94, 870, "首帧全局建图", "建立物体身份、外观、位置与开合状态", BLUE)
        d.row(94, 963, "按画面变化更新", "无变化复用，局部变化刷新受影响区域", BLUE)
        d.row(94, 1056, "缺少照片仍可规划", "依据历史和语义生成待核验任务", BLUE)

    with d.group("shared-world"):
        d.card(728, 738, 624, 374, PURPLE, "共享物体状态图", "SQLite")
        d.row(
            758,
            870,
            "稳定身份与历史位置",
            "实体 ID 跨帧保留，照片内编号随观测更新",
            PURPLE,
        )
        d.row(
            758,
            959,
            "物体关系与机器人状态",
            "追踪区域、支撑、包含、开合和各机械臂持物",
            PURPLE,
        )
        d.rect(758, 1020, 564, 68, PURPLE.paper, 12)
        d.text(
            1040,
            1063,
            "预测单独保存，实际变化按事件写入历史",
            24,
            PURPLE.ink,
            True,
            "middle",
        )

    with d.group("events"):
        d.card(1500, 738, 516, 374, GREEN, "回写与权限", "/worlds/{id}")
        d.row(1530, 870, "按变化提交事件", "抓取、导航、重定位、放置分别确认", GREEN)
        d.row(1530, 963, "按身份授权读写", "验证工作区、机器人和事件来源", GREEN)
        d.row(1530, 1056, "按版本原子更新", "去重、拒绝过期写入，保留部分成功", GREEN)

    with d.group("connectors"):
        d.across(581, 727, 413, BLUE.accent, "技能编译")
        d.across(1353, 1499, 413, BLUE.accent, "预览交接")
        d.across(581, 727, 931, GREEN.accent, "观测写入")
        d.across(1353, 1499, 931, GREEN.accent, "增量写入", True)
        d.path(
            "M814 737 V 660 Q814 642 796 642 H345 Q327 642 327 624 V593",
            PURPLE.accent,
            3.5,
            True,
        )
        d.arrow(327, 582, 0, -1, PURPLE.accent)
        d.text(568, 627, "绑定实例与历史关系", 22, PURPLE.ink, True, "middle")
        d.path(
            "M1266 737 V660 Q1266 642 1284 642 H1632 Q1650 642 1650 624 V593",
            PURPLE.accent,
            3.5,
            True,
        )
        d.arrow(1650, 582, 0, -1, PURPLE.accent)
        d.text(1451, 627, "查询最新状态", 22, PURPLE.ink, True, "middle")
        d.down(1040, 582, 737, GREEN.accent, "写入预测")
        d.down(1817, 582, 737, GREEN.accent, "回写反馈")

    with d.group("history-example"):
        d.rect(64, 1151, 1952, 290, WHITE, 23, SLATE.border)
        d.text(96, 1211, "跨区域示例", 31, INK, True)
        d.text(311, 1211, "饮料 #7 跨区搬运只需一个 PickAndPlace", 28, SLATE.ink)
        d.text(
            1982, 1208, "保留原位置，支持后续“放回原处”", 24, PURPLE.ink, True, "end"
        )
        for index, (x, title, detail, p) in enumerate(
            (
                (96, "初始观测", "饮料 #7 位于桌面 #1", BLUE),
                (592, "抓取确认", "arm1 持有饮料 #7", GREEN),
                (1088, "跨区导航", "持物不变，旧像素坐标失效", GOLD),
                (1584, "放置确认", "饮料 #7 位于货架 #12", PURPLE),
            ),
            1,
        ):
            with d.group(f"milestone-{index}"):
                d.rect(x, 1248, 400, 147, p.paper, 18)
                d.text(x + 200, 1306, title, 28, p.ink, True, "middle")
                d.text(x + 200, 1354, detail, 24, p.ink, False, "middle")
                if index < 4:
                    d.across(x + 418, x + 478, 1321, GREEN.accent)
    d.text(
        70,
        1480,
        "V4.12 视觉模式仅生成待审核任务并模拟回执，未连接实际运动执行。",
        21,
        MUTED,
        True,
    )
    d.text(
        2012,
        1480,
        "dispatchable = false      /      executed = false",
        21,
        MUTED,
        True,
        "end",
    )
    return d.to_bytes()


def render(svg, png):
    try:
        import gi
    except ImportError:
        if Path(sys.executable).resolve() == Path("/usr/bin/python3").resolve():
            raise
        # PyGObject may be installed only in the system interpreter.
        subprocess.run(
            [
                "/usr/bin/python3",
                str(Path(__file__).resolve()),
                str(svg.parent),
                "--render-only",
            ],
            check=True,
        )
        return
    gi.require_version("Rsvg", "2.0")
    from gi.repository import Rsvg

    pixbuf = Rsvg.Handle.new_from_file(str(svg)).get_pixbuf()
    if pixbuf is None or (pixbuf.get_width(), pixbuf.get_height()) != (WIDTH, HEIGHT):
        raise RuntimeError("Unexpected SVG render size")
    pixbuf.savev(str(png), "png", [], [])


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory", type=Path, nargs="?", default=DEFAULT)
    cli.add_argument("--render-only", action="store_true")
    args = cli.parse_args()
    args.directory.mkdir(parents=True, exist_ok=True)
    path = args.directory / "architecture.svg"
    if not args.render_only:
        path.write_bytes(build())
    render(path, path.with_suffix(".png"))
