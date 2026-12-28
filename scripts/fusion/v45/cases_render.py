"""Local RGB/segmentation fixture rendering for V4.5, no server needed.

Use only the static CPU renderer. Physical controls or labels from another shot
are never used to produce RGB. Ground truth comes from the same camera's masks.
"""

import json
import os
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

os.environ.update(
    MUJOCO_GL="glfw", LIBGL_ALWAYS_SOFTWARE="true", __GLX_VENDOR_LIBRARY_NAME="mesa"
)
import mujoco as mj
import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[3]
LIB = ROOT.parent / "ObjectLibraryServer/data/models"
PALETTE = {
    "red": "0.83 0.04 0.02",
    "blue": "0.04 0.2 0.72",
    "green": "0.05 0.54 0.08",
    "yellow": "0.98 0.76 0.04",
    "gray": "0.42 0.45 0.5",
    "white": "0.96 0.95 0.92",
    "black": "0.05 0.04 0.03",
    "brown": "0.52 0.31 0.15",
    "orange": "1 0.35 0.03",
    "gold": "0.8 0.58 0.15",
}


def v(vals):
    return " ".join(str(x) for x in vals)


class Fixture:
    def __init__(self, idx, name, arms=1, shelf=False):
        self.name, self.scene_id, self.arms = name, 4500 + idx, arms
        self.root = ET.Element("mujoco", model=name)
        ET.SubElement(self.root, "compiler", angle="degree")
        visual = ET.SubElement(self.root, "visual")
        ET.SubElement(visual, "global", offwidth="800", offheight="600")
        ET.SubElement(
            visual,
            "headlight",
            ambient="0.42 0.42 0.42",
            diffuse="0.34 0.34 0.34",
            specular="0.1 0.1 0.1",
        )
        self.assets = ET.SubElement(self.root, "asset")
        self.world = ET.SubElement(self.root, "worldbody")
        ET.SubElement(
            self.world,
            "light",
            pos="-0.4 -0.3 1.8",
            dir="0.1 0.1 -1",
            diffuse="0.55 0.55 0.55",
            directional="true",
        )
        ET.SubElement(
            self.world,
            "camera",
            name="rgb",
            pos="0 -1 0.87" if shelf else "0 -0.64 1.16",
            xyaxes="1 0 0 0 .48 .88" if shelf else "1 0 0 0 .88 .48",
            fovy="36",
        )
        self.objects = {}
        self.start(
            1, "table", "桌子", "brown", "桌面", "工作台", "tabletop", support="surface"
        )
        self.box((0, 0, -0.025), (0.50, 0.34, 0.025))

    def start(self, i, kind, zh, color, *aliases, **attrs):
        assert i not in self.objects
        self.color = color
        self.holder = ET.SubElement(self.world, "body", name=f"instance{i}")
        self.objects[i] = dict(
            id=i, kind=kind, label=zh, color=color, aliases=list(aliases), **attrs
        )

    def geo(self, shape, xyz, color=None, **attrs):
        ET.SubElement(
            self.holder,
            "geom",
            type=shape,
            pos=v(xyz),
            rgba=PALETTE[color or self.color] + " 1",
            **attrs,
        )

    def box(self, xyz, size, color=None):
        self.geo("box", xyz, color, size=v(size))

    def cyl(self, xyz, r, h, color=None):
        self.geo("cylinder", xyz, color, size=v([r, h]))

    def mesh(self, n, xy, z=0, angle=0, size=1):
        path = next((LIB / str(n)).glob("*/*.obj"))
        mesh = f"mesh{n}_{self.holder.get('name')}"
        ET.SubElement(
            self.assets, "mesh", name=mesh, file=str(path), scale=v([size] * 3)
        )
        self.geo("mesh", (*xy, z), mesh=mesh, euler=v([0, 0, angle]))

    def jar(self, x, y):
        self.cyl((x, y, 0.062), 0.034, 0.062)
        self.cyl((x, y, 0.123), 0.0347, 0.003, "gray")
        self.cyl((x, y, 0.004), 0.0347, 0.003, "gray")
        self.box((x, y, 0.127), (0.006, 0.012, 0.001), "black")

    def bottle(self, x, y):
        self.cyl((x, y, 0.078), 0.031, 0.078)
        self.cyl((x, y, 0.09), 0.032, 0.022, "white")
        self.cyl((x, y, 0.177), 0.015, 0.023)
        self.cyl((x, y, 0.204), 0.018, 0.009, "red")

    def save(self, out):
        if (out.parent / "cases_frozen.json").exists():
            raise FileExistsError(
                "Choose a new fixture directory instead of changing frozen RGB images"
            )
        folder = out / self.name
        folder.mkdir(parents=True, exist_ok=True)
        ET.indent(self.root)
        xml = folder / "model.xml"
        ET.ElementTree(self.root).write(xml)
        model = mj.MjModel.from_xml_path(str(xml))
        data = mj.MjData(model)
        mj.mj_forward(model, data)
        with mj.Renderer(model, 600, 800) as renderer:
            renderer.update_scene(data, camera="rgb")
            Image.fromarray(renderer.render()).save(folder / "screenshot.png")
            renderer.enable_segmentation_rendering()
            seg = renderer.render()
        bodies = []
        for i, item in self.objects.items():
            bid = model.body(f"instance{i}").id
            geo = np.flatnonzero(model.geom_bodyid == bid)
            rows, cols = np.nonzero(
                np.isin(seg[:, :, 0], geo) & (seg[:, :, 1] == int(mj.mjtObj.mjOBJ_GEOM))
            )
            assert len(cols), item
            item["bbox_2d"] = [
                round(int(cols.min()) * 1000 / 800),
                round(int(rows.min()) * 1000 / 600),
                round((int(cols.max()) + 1) * 1000 / 800),
                round((int(rows.max()) + 1) * 1000 / 600),
            ]
            bodies.append(
                {
                    "object_id_in_scene": i,
                    "object_name_in_scene": item["kind"],
                    "mujoco_body": bid,
                    "geom_ids": geo.tolist(),
                    "world_positions_m": data.geom_xpos[geo].tolist(),
                }
            )
        meta = {
            "scene_id": self.scene_id,
            "scene_config": {"arm_count": self.arms},
            "objects": bodies,
            "source": "MuJoCo static tabletop fixture",
            "rgb_camera": "rgb",
            "mjcf": "model.xml",
            "version": mj.__version__,
        }
        (folder / "scene.json").write_text(json.dumps(meta, indent=2))
        (folder / "reference.json").write_text(
            json.dumps(list(self.objects.values()), ensure_ascii=False, indent=2)
        )


def generate():
    t = Fixture(1, "bottles")
    for i, x in [(3, -0.36), (16, -0.19)]:
        t.start(i, "bottle", "调料瓶", "brown", "瓶子", "酱油瓶", "sauce bottle")
        t.bottle(x, 0.02)
    t.start(9, "tray", "托盘", "gray", "餐盘", support="surface")
    t.mesh(17, (0.16, 0), angle=90, size=0.92)
    yield t
    t = Fixture(2, "dishes")
    t.start(13, "basket", "篮子", "white", "筐", "篮筐", "收纳筐", "收纳篮", "bin")
    t.box((-0.265, 0.005, 0.003), (0.16, 0.16, 0.003))
    for n in (-1, 1):
        t.box((-0.265 + n * 0.16, 0.005, 0.065), (0.006, 0.16, 0.065))
        t.box((-0.265, 0.005 + n * 0.16, 0.065), (0.16, 0.006, 0.065))
    for i, x in [(2, 0.025), (5, 0.248)]:
        t.start(i, "plate", "盘子", "white", "餐盘", "碟子", "dish")
        t.mesh(39, (x, -0.06))
    t.start(8, "cup", "水杯", "yellow", "杯子", "mug")
    t.mesh(23, (0.285, 0.147), angle=90)
    t.start(6, "fork", "叉子", "gray", "餐叉")
    t.mesh(34, (0.382, -0.07))
    yield t
    t = Fixture(3, "bowl")
    t.start(12, "apple", "苹果", "red")
    t.mesh(1, (-0.23, 0.07), 0.0374)
    t.start(3, "bowl", "碗", "white", "小碗")
    t.mesh(36, (0.0, 0.05), size=1.5)
    t.start(15, "can", "易拉罐", "gold", "罐子", "饮料罐", "soda can")
    t.jar(0.2, 0.045)
    yield t
    t = Fixture(4, "cutting_board")
    t.start(21, "banana", "香蕉", "yellow")
    t.mesh(2, (0.26, -0.05), 0.0174)
    t.start(
        7,
        "cutting_board",
        "砧板",
        "green",
        "菜板",
        "切菜板",
        "cutting board",
        support="surface",
    )
    t.mesh(93, (-0.11, 0.05), size=0.92)
    yield t
    t = Fixture(5, "utensils")
    t.start(4, "fork", "叉子", "red", "餐叉")
    t.mesh(34, (-0.17, -0.01), angle=-13)
    t.start(13, "banana", "香蕉", "yellow")
    t.mesh(2, (0.08, -0.12), 0.0174, angle=36)
    t.start(8, "cup", "杯子", "orange", "水杯", "马克杯", "mug")
    t.mesh(14, (0.046, 0.127), angle=-120)
    yield t
    t = Fixture(6, "storage")
    t.start(
        17,
        "rack",
        "收纳盒",
        "gray",
        "分格收纳盒",
        "分格筐",
        "收纳筐",
        "收纳框",
        "分格架",
        "organizer",
        "bin",
        support="compartments",
    )
    t.box((-0.187, 0.0, 0.004), (0.216, 0.187, 0.004))
    for i in range(4):
        t.box((-0.403 + 0.144 * i, 0, 0.059), (0.005, 0.187, 0.059))
    for j in [-1, 0, 1]:
        t.box((-0.187, 0.187 * j, 0.059), (0.216, 0.005, 0.059))
    t.start(5, "bottle", "调料瓶", "red", "瓶子", "spice bottle")
    t.bottle(0.21, 0.04)
    yield t
    t = Fixture(7, "soda", shelf=True)
    t.start(
        2,
        "shelf",
        "货架",
        "gray",
        "架子",
        "饮料架",
        "置物架",
        "rack",
        support="multiple_surfaces",
    )
    for x in (-0.339, 0.339):
        t.box((x, 0.1, 0.24), (0.012, 0.15, 0.24))
    for z in (0.012, 0.224, 0.436):
        t.box((0, 0.1, z), (0.34, 0.15, 0.008), "white")
    t.box((0, 0.25, 0.225), (0.34, 0.009, 0.225))
    t.start(8, "can", "易拉罐", "red", "饮料罐", "罐子", "可乐", "soda can")
    t.cyl((-0.1, 0.08, 0.294), 0.034, 0.062)
    t.cyl((-0.1, 0.08, 0.356), 0.035, 0.003, "gray")
    t.start(7, "bottle", "水瓶", "white", "瓶子", "water bottle")
    t.cyl((0.245, 0.075, 0.086), 0.03, 0.066)
    t.cyl((0.245, 0.075, 0.154), 0.016, 0.014, "blue")
    yield t
    t = Fixture(8, "blocks")
    t.start(3, "block", "积木", "yellow", "方块", "木块")
    t.box((-0.185, 0.035, 0.015), (0.05, 0.032, 0.015))
    t.start(12, "block", "积木", "green", "方块", "木块")
    t.box((-0.185, 0.035, 0.045), (0.05, 0.032, 0.015))
    t.start(10, "block", "积木", "red", "方块", "木块")
    t.box((0.225, -0.03, 0.03), (0.035, 0.058, 0.03))
    yield t
    t = Fixture(9, "pens")
    for i, x, angle in [(19, -0.19, 0), (2, -0.04, 52)]:
        t.start(i, "pen", "笔", "black", "水笔", "记号笔", "marker")
        t.mesh(10, (x, -0.05), 0.0093, angle=angle)
    t.start(8, "cube", "魔方", "orange", "方块", "积木")
    t.mesh(15, (0.237, 0.065), 0.0291)
    yield t
    t = Fixture(10, "drawer")
    t.start(2, "drawer", "抽屉", "brown", "抽斗", open_state="open")
    t.box((-0.218, -0.067, 0.019), (0.151, 0.15, 0.01))
    for x in (-0.363, -0.073):
        t.box((x, -0.067, 0.065), (0.006, 0.15, 0.047))
    t.box((-0.218, -0.217, 0.066), (0.151, 0.006, 0.055))
    t.box((-0.218, -0.237, 0.076), (0.047, 0.015, 0.012), "black")
    t.box((-0.218, 0.179, 0.096), (0.16, 0.112, 0.096), "white")
    t.start(8, "banana", "香蕉", "yellow")
    t.mesh(2, (0.02, -0.05), 0.0174)
    yield t


if __name__ == "__main__":
    for t in generate():
        t.save(Path(sys.argv[1]))
        print(t.name, [(x["kind"], x["bbox_2d"]) for x in t.objects.values()])
