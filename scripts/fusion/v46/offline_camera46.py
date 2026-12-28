"""Optional camera positive control for the blocked robot-layout routes.

Render the static model subset from each fixture via MuJoCo. Use actual scene poses,
OLS OBJ textures, and the specified optics. No dynamics, arm rendering, browser or
control. Compare projected box corners against the independently rendered ID masks.
"""

import base64
import itertools
import os
from xml.etree import ElementTree as et

import httpx
import numpy as np

from paths46 import ROOT, BASE, read, save, lines, digest
from service46 import World, validate_web_scene, digest as scene_digest
from judge46 import value, objmap, asset_id
from seal46 import check


OUT = ROOT / "camera"
LIB = BASE.parent / "ObjectLibraryServer/data/models"


def ns(arr):
    return " ".join(str(float(q)) for q in arr)


def items():
    return [x for x in lines(ROOT / "inputs/boundaries.jsonl") if x["group"] == "robot_layout"]


def render(scene, folder):
    os.environ.setdefault("MUJOCO_GL", "egl")
    import mujoco as mj
    from PIL import Image

    actors = objmap(scene)
    (cid,) = [
        k for k, a in actors.items() if value(a, "Camera") and value(a, "Transform").get("parent") is None
    ]
    tf = value(actors[cid], "Transform")
    camera = value(actors[cid], "Camera")
    w, h = camera["resolution"]
    pos = np.array(tf["position"])
    q = np.roll(np.array(tf["quaternion_xyzw"]), 1)
    q /= np.linalg.norm(q)
    cam_q = np.empty(4)
    # Editor optical frame: +Z forward, +Y up, +X left.
    mj.mju_mulQuat(cam_q, q, np.array([0.0, 0.0, 1.0, 0.0]))
    cam_mat = np.empty(9)
    mj.mju_quat2Mat(cam_mat, cam_q)
    f = h / (2 * np.tan(np.deg2rad(camera["fov"]) / 2))
    xml = et.Element("mujoco", model="static_table")
    et.SubElement(xml, "compiler", angle="radian", inertiafromgeom="false")
    visual = et.SubElement(xml, "visual")
    et.SubElement(visual, "global", offwidth=str(w), offheight=str(h))
    et.SubElement(visual, "quality", offsamples="0")
    et.SubElement(
        visual, "headlight", ambient="0.62 0.62 0.62", diffuse="0.5 0.5 0.5", specular=".02 .02 .02"
    )
    catalog = et.SubElement(xml, "asset")
    world = et.SubElement(xml, "worldbody")
    et.SubElement(world, "camera", name="overhead", fovy=str(camera["fov"]), pos=ns(pos), quat=ns(cam_q))
    et.SubElement(world, "light", pos="0 0 2", dir="0 0 -1", diffuse=".35 .35 .35", specular="0 0 0")
    owners = {}
    boxes = {}
    files = {}
    for key, row in actors.items():
        if value(row, "MetadataRef").get("type") != "model":
            continue
        path = LIB / asset_id(row)
        tf = value(row, "Transform")
        assert not tf.get("parent") and not value(row, "MeshRenderer").get("forceOverrideColor")
        quat = np.roll(np.array(tf["quaternion_xyzw"]), 1)
        mat = np.empty(9)
        mj.mju_quat2Mat(mat, quat / np.linalg.norm(quat))
        chunks = []
        for i, mesh in enumerate(sorted(path.glob("*_meshes/*.obj"))):
            name = f"geom{key}_{i}"
            meshid = f"model_{path.name}_{i}"
            files[str(mesh)] = digest(mesh.read_bytes())
            body = et.SubElement(
                world,
                "geom",
                name=name,
                type="mesh",
                mesh=meshid,
                contype="0",
                conaffinity="0",
                pos=ns(tf["position"]),
                quat=ns(quat),
            )
            if catalog.find(f"mesh[@name='{meshid}']") is None:
                et.SubElement(
                    catalog, "mesh", name=meshid, file=str(mesh), scale=ns(tf["scale"]), inertia="shell"
                )
            material = mesh.with_suffix(".mtl")
            if material.is_file():
                textures = [
                    mesh.parent / l.split(maxsplit=1)[1].strip()
                    for l in material.read_text().splitlines()
                    if l.startswith("map_Kd ")
                ]
                if textures:
                    files[str(textures[0])] = digest(textures[0].read_bytes())
                    if catalog.find(f"texture[@name='{meshid}']") is None:
                        et.SubElement(catalog, "texture", name=meshid, type="2d", file=str(textures[0]))
                        et.SubElement(catalog, "material", name=meshid, texture=meshid, specular="0.03")
                    body.set("material", meshid)
            owners[name] = key
            pts = np.array(
                [line.split()[1:4] for line in mesh.read_text().splitlines() if line.startswith("v ")],
                float,
            )
            chunks.append((pts * tf["scale"]) @ mat.reshape(3, 3).T + tf["position"])
        vertices = np.vstack(chunks)
        corners = np.array(list(itertools.product(*zip(vertices.min(axis=0), vertices.max(axis=0)))))
        local = (corners - pos) @ cam_mat.reshape(3, 3)
        assert np.all(-local[:, 2] > camera["near"])
        uv = local[:, :2] * [f, -f] / -local[:, 2:] + [w / 2, h / 2]
        boxes[key] = dict(
            x_min=max(0.0, float(uv[:, 0].min())),
            x_max=min(float(w), float(uv[:, 0].max())),
            y_min=max(0.0, float(uv[:, 1].min())),
            y_max=min(float(h), float(uv[:, 1].max())),
        )
    folder.mkdir(parents=True, exist_ok=True)
    doc = et.tostring(xml, encoding="unicode")
    (folder / "static.xml").write_text(doc)
    model = mj.MjModel.from_xml_string(doc)
    data = mj.MjData(model)
    mj.mj_forward(model, data)
    with mj.Renderer(model, height=h, width=w) as renderer:
        renderer.update_scene(data, camera="overhead")
        rgb = renderer.render().copy()
        renderer.enable_segmentation_rendering()
        seg = renderer.render()
    Image.fromarray(rgb).save(folder / "observation.png")
    visible = {}
    for key, box in boxes.items():
        masks = [
            (seg[:, :, 0] == model.geom(name).id) & (seg[:, :, 1] == int(mj.mjtObj.mjOBJ_GEOM))
            for name in owners
            if owners[name] == key
        ]
        y, x = np.where(np.logical_or.reduce(masks))
        print(key, box, x.size, (x.min(), x.max(), y.min(), y.max()) if x.size else None, flush=True)
        assert x.size and x.min() >= box["x_min"] - 2 and x.max() <= box["x_max"] + 2
        assert y.min() >= box["y_min"] - 2 and y.max() <= box["y_max"] + 2
        visible[str(key)] = dict(visible_pixels=int(x.size), box=box)
    meta = dict(
        scene_id=scene["scene_id"],
        scene_version=scene["scene_version"],
        scene_sub_version=scene.get("scene_sub_version", 0),
        sceneDigest=scene_digest(validate_web_scene(scene)),
        camera_id=cid,
        width=w,
        height=h,
        image_sha=digest((folder / "observation.png").read_bytes()),
        render_engine="MuJoCo " + mj.__version__,
        subset="static table and OLS object meshes only",
        files=files,
        instances=visible,
    )
    save(folder / "frame.json", meta)
    return visible


def batch():
    check()
    for row in items():
        scene = read(ROOT / "inputs/scenes" / (row["scene"] + ".json"))
        folder = OUT / "frames" / row["id"]
        visible = render(scene, folder)
        print(row["id"], {key: v["visible_pixels"] for key, v in visible.items()}, flush=True)


class StaticWorld(World):
    def __init__(self, scene, colors, key):
        super().__init__(scene, colors)
        path = OUT / "frames" / key
        meta = read(path / "frame.json")
        assert meta["sceneDigest"] == scene_digest(self.scene)
        self.rgb = (path / "observation.png").read_bytes()
        assert digest(self.rgb) == meta["image_sha"]
        self.ids = meta.pop("instances")
        self.info = {
            k: meta[k]
            for k in [
                "scene_id",
                "scene_version",
                "scene_sub_version",
                "sceneDigest",
                "camera_id",
                "width",
                "height",
            ]
        }
        self.info.update(browserID="b", playback_state="stopped")

    def handle(self, req):
        path = req.url.path
        if path == "/commitWorld":
            raise AssertionError("preview_must_not_mutate")
        if path not in ("/get2DAABB", "/captureScene"):
            return super().handle(req)
        assert self.info["sceneDigest"] == scene_digest(self.scene)
        assert req.url.params.get("browser_id") == "b"
        self.calls.append((req.method, path))
        props = self.info.copy()
        if path == "/captureScene":
            assert int(req.url.params.get("id")) == props["camera_id"]
            props.update(image_encoding="png", image_base64=base64.b64encode(self.rgb).decode("ascii"))
        else:
            assert int(req.url.params.get("camera_id")) == props["camera_id"]
            ident = req.url.params["id"]
            props.update(visible=ident in self.ids, box=self.ids.get(ident, {}).get("box"))
        return httpx.Response(200, json=props)


if __name__ == "__main__":
    batch()
