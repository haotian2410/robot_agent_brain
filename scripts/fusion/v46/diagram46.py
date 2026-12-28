"""Editable architecture schematic, rendered deterministically with the host's librsvg."""

from __future__ import annotations

import ctypes as ct
from ctypes.util import find_library
from html import escape

from paths46 import ROOT


def render(svg, png, width, height):
    cairo = ct.CDLL(find_library("cairo"))
    rsvg = ct.CDLL(find_library("rsvg-2"))
    gobject = ct.CDLL(find_library("gobject-2.0"))
    ptr, num, parts = ct.c_void_p, ct.c_int, ct.c_char_p

    def fn(library, name, result, *args):
        f = getattr(library, name)
        f.argtypes, f.restype = args, result
        return f

    image = fn(cairo, "cairo_image_surface_create", ptr, num, num, num)(0, width, height)
    brush = fn(cairo, "cairo_create", ptr, ptr)(image)
    handle = fn(rsvg, "rsvg_handle_new_from_file", ptr, parts, ptr)(bytes(svg), None)
    try:
        if not handle or not fn(rsvg, "rsvg_handle_render_cairo", num, ptr, ptr)(handle, brush):
            raise ValueError("invalid SVG")
        if fn(cairo, "cairo_surface_write_to_png", num, ptr, parts)(image, bytes(png)):
            raise RuntimeError("raster export failed")
    finally:
        if handle:
            fn(gobject, "g_object_unref", None, ptr)(handle)
        fn(cairo, "cairo_destroy", None, ptr)(brush)
        fn(cairo, "cairo_surface_destroy", None, ptr)(image)


def draw():
    w, h = 1760, 1220
    colors = {
        "main": ("#e8f3ff", "#8bb5de", "#164f87"),
        "edit": ("#fff3de", "#e7ae5a", "#8d4800"),
        "robot": ("#e5f6ee", "#78ba9d", "#176249"),
        "full": ("#f1ecff", "#ae9cda", "#54338d"),
        "data": ("#f1f4f8", "#a4b2c3", "#415972"),
    }
    chunks = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">',
        "<title>Brain V4.6 · 纯仿真单步编辑与机器人快速路径</title>",
        "<desc>一次 JEV 向量由三个分类头共用。编辑在临时场景提交，机器人只做任务预览。依赖历史或有歧义时交给完整流程。</desc>",
        '<defs><marker id="arrow" markerWidth="9" markerHeight="8" refX="8" refY="4" orient="auto"><path d="M0 0 L8 4 L0 8 L1.5 4 Z" fill="#637990"/></marker></defs>',
        '<rect width="1760" height="1220" fill="#ffffff"/>',
    ]
    add = chunks.append

    def txt(x, y, label, size=21, color="#30455d", weight=400, anchor="middle"):
        add(
            f'<text x="{x}" y="{y}" text-anchor="{anchor}" fill="{color}" font-family="Noto Sans CJK SC, sans-serif" font-weight="{weight}" font-size="{size}">{escape(label)}</text>'
        )

    def rect(x, y, dx, dy, fill, edge="none", rad=18):
        add(
            f'<rect x="{x}" y="{y}" width="{dx}" height="{dy}" rx="{rad}" fill="{fill}" stroke="{edge}" stroke-width="1.8"/>'
        )

    def box(name, x, y, dx, dy, title, note, tone, fontsize=25):
        f, b, c = colors[tone]
        add(f'<g id="{name}">')
        rect(x, y, dx, dy, f, b)
        txt(x + dx / 2, y + dy / 2 - 4, title, fontsize, c, 700)
        txt(x + dx / 2, y + dy / 2 + 27, note, 19, c)
        add("</g>")

    def arrow(points, dashed=False, end=True):
        d = ' stroke-dasharray="7 7"' if dashed else ""
        head = ' marker-end="url(#arrow)"' if end else ""
        add(
            f'<path d="M{points}" stroke="#637990" stroke-width="2.4" fill="none" stroke-linejoin="round"{d}{head}/>'
        )

    txt(60, 66, "Brain V4.6   纯仿真双快速路径", 42, "#112e51", 700, "start")
    txt(
        62,
        108,
        "同一条指令只计算一次首轮向量。编辑和机器人操作各自校验，无法确认时回退一次。",
        22,
        "#465e79",
        400,
        "start",
    )
    for x, key, title in [
        (1015, "main", "共用"),
        (1145, "edit", "场景编辑"),
        (1305, "robot", "机器人"),
        (1450, "full", "完整流程"),
    ]:
        rect(x, 45, 24, 24, colors[key][0], colors[key][1], 6)
        txt(x + 35, 65, title, 20, colors[key][2], 500, "start")
    arrow("1147 101 H1203")
    txt(1217, 108, "处理流程", 19, "#52667c", 400, "start")
    arrow("1370 101 H1426", True)
    txt(1440, 108, "读取或写回数据", 19, "#52667c", 400, "start")
    add('<path d="M60 139 H1700" stroke="#cfdae5" stroke-width="2"/>')
    # Decision pipeline. Parallel Stanza produces tokens, never another classification.
    box("input", 80, 175, 295, 100, "纯仿真用户输入", "sim_truth  ·  当前原句", "main")
    box("qualification", 460, 175, 410, 100, "结构化记忆检查", "持物、待续接任务与现场状态", "main")
    box("context", 1025, 175, 390, 100, "会话记忆", "对象焦点、任务、回执与持物", "data")
    arrow("375 225 H458")
    arrow("1025 225 H873", True)
    arrow("665 275 V344")
    txt(690, 316, "独立指令", 19, "#516a82", 500, "start")
    box(
        "analysis", 438, 346, 454, 104, "JEV 向量与 Stanza 并行", "0.6B 文本向量  ·  中英文依存句法", "main"
    )
    box(
        "heads",
        370,
        504,
        590,
        110,
        "四分类决定领域，再读对应操作",
        "三个分类头共享向量  ·  每次最多进入一条快路",
        "main",
    )
    arrow("665 450 V502")
    box("ols", 80, 346, 300, 104, "本地 OLS", "名称、默认款式、改色权限", "data")
    box("truth", 1004, 346, 316, 104, "仿真 Scene", "物体编号、颜色、姿态与支撑", "data")
    arrow("785 275 V302 H1470 V701")
    txt(1488, 340, "依赖上下文", 19, "#54338d", 500, "start")
    arrow("960 559 H1468")
    txt(1198, 542, "其他领域或置信度不足", 19, "#54338d", 500)
    arrow("515 614 V658 H310 V701")
    arrow("815 614 V658 H875 V701")
    arrow("230 450 V701", True)
    arrow("1040 450 V472 H675 M656 472 H241 M219 472 H46 V757 H78", True)
    arrow("1162 450 V495 H988 V547 M988 570 V701", True)
    box(
        "edit-role",
        80,
        703,
        460,
        110,
        "单目标编辑  ·  Stanza",
        "新增、删除或改色，区分筛选色和目标色",
        "edit",
    )
    box("robot-role", 645, 703, 460, 110, "单 Task  ·  Stanza", "提取搬运对象、目的地、方位和手臂", "robot")
    box(
        "context-decomposition",
        1240,
        703,
        460,
        110,
        "27B 上下文理解与拆分",
        "C+D → 原 JEV 四分类 → 对应 U",
        "full",
    )
    box(
        "edit-effect",
        80,
        890,
        460,
        110,
        "SceneEditPlan → SceneEditor",
        "先私有预览，核对实际变化后原子提交",
        "edit",
    )
    box(
        "robot-preflight",
        645,
        890,
        460,
        110,
        "Task 编译与状态预检",
        "核对对象、方向与依赖，只生成任务预览",
        "robot",
    )
    box("full", 1240, 890, 460, 110, "按原流程处理", "编辑、布局、查询、操作或澄清", "full")
    arrow("310 813 V888")
    arrow("875 813 V888")
    arrow("1470 813 V888")
    # One forward fallback rail leaves both channels above any external write.
    arrow("540 943 H588 V844 H865 Q875 831 885 844 H1177 V758 H1238")
    arrow("1105 943 H1177 V844", False, False)
    txt(950, 870, "提交前仍有歧义", 17, "#54338d", 500)
    box(
        "ledger",
        330,
        1060,
        1100,
        94,
        "统一写回任务记录和实际回执",
        "同一请求不重复提交  ·  预测不改现场  ·  禁止改色的资产保留原状并返回不支持",
        "main",
    )
    arrow("310 1000 V1028 H550 V1058")
    arrow("875 1000 V1058")
    arrow("1470 1000 V1028 H1200 V1058")
    arrow("1430 1106 H1725 V225 H1417", True)
    txt(
        880,
        1197,
        "隔离实验范围    /    场景只提交至临时 Gateway    ·    所有机器人任务均不下发控制端",
        20,
        "#566d87",
        500,
    )
    add("</svg>")
    svg = ROOT / "architecture.svg"
    svg.write_text("\n".join(chunks), encoding="utf-8")
    render(svg, ROOT / "architecture.png", w, h)


if __name__ == "__main__":
    draw()
