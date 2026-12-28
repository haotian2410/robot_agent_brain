"""Build a request-local OLS view when MuJoCo cannot decode OBJ diffuse JPEGs."""
from pathlib import Path
import re
import shutil


_DIFFUSE = re.compile(r"(?im)^([ \t]*map_Kd[ \t]+)([^\r\n]+?\.jpe?g)(?=[ \t]*$)")


def texture_view(root, scene, workspace):
    root = Path(root).resolve()
    affected = {}
    for obj in scene.get("objects", []):
        for comp in obj.get("components", []):
            if comp.get("component_type") != "MetadataRef":
                continue
            meta = comp["properties"]
            number = meta.get("path", "").rsplit("/", 1)[-1]
            if meta.get("type") not in {"robot", "model"} or not number.isdecimal():
                continue
            folder = root / (meta["type"] + "s") / number
            if folder in affected:
                continue
            for mtl in folder.rglob("*.mtl"):
                content = mtl.read_text(encoding="utf-8-sig")
                if _DIFFUSE.search(content):
                    affected.setdefault(folder, {})[mtl] = content
    if not affected:
        return None
    from PIL import Image
    view = Path(workspace) / "render_assets"
    view.mkdir()
    for child in root.iterdir():
        if child.name not in ("models", "robots"):
            (view / child.name).symlink_to(child)
            continue
        (view / child.name).mkdir()
        for asset in child.iterdir():
            dst = view / child.name / asset.name
            if asset not in affected:
                dst.symlink_to(asset)
                continue
            shutil.copytree(asset, dst)
            for mtl, content in affected[asset].items():
                target = dst / mtl.relative_to(asset)

                def png(match):
                    source = (mtl.parent / match[2]).resolve()
                    if not source.is_relative_to(asset) or not source.is_file():
                        raise ValueError("ols_texture_reference_invalid")
                    output = dst / source.relative_to(asset)
                    output = output.with_name(output.name + ".png")
                    with Image.open(source) as image:
                        image.convert("RGB").save(output, format="PNG")
                    return match[1] + match[2] + ".png"

                target.write_text(_DIFFUSE.sub(png, content), encoding="utf-8")
    return view
