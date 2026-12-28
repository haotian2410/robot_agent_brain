"""Build a local, portable controller-developer sample pack. No data transfer."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from shared45 import digest, read

from grounding.review.contract import CHECK, check_file
from grounding.review.report import HOME


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False).encode()


def build():
    with TemporaryDirectory(dir=HOME) as scratch:
        path = Path(scratch) / "visual_task_review.zip"
        seen = set()
        index = []
        with ZipFile(path, "w", compression=ZIP_DEFLATED) as archive:
            for name in ("control_handoff.md", "task.review.schema.json"):
                archive.write(HOME / name, name)
            for p in sorted((HOME / "examples").glob("*/*/task.review.json")):
                task = check_file(p)
                table = read(p.with_name("objects.json"))
                obs = task["observation"]
                src = Path(obs["path"])
                photo = "images/" + obs["image_sha256"] + src.suffix.lower()
                if photo not in seen:
                    archive.write(src, photo)
                    seen.add(photo)
                obs["path"] = photo
                table["observation"] = obs
                dest = p.relative_to(HOME).as_posix()
                files = p.with_name("objects.json").relative_to(HOME).as_posix()
                archive.writestr(dest, encode(task))
                archive.writestr(files, encode(table))
                index.append(
                    {
                        "task": dest,
                        "objects": files,
                        "image": photo,
                        "description": task["task_description"],
                    }
                )
            archive.writestr("index.json", encode(index))
        with ZipFile(path) as archive:
            assert archive.testzip() is None
            for row in json.loads(archive.read("index.json")):
                t = json.loads(archive.read(row["task"]))
                CHECK.validate(t)
                assert (
                    t["observation"]
                    == json.loads(archive.read(row["objects"]))["observation"]
                )
                assert t["observation"]["path"] == row["image"]
                assert (
                    digest(archive.read(row["image"]))
                    == t["observation"]["image_sha256"]
                )
        final = HOME / path.name
        path.replace(final)
        print(
            len(index), "examples", len(seen), "images", final.stat().st_size, "bytes"
        )


if __name__ == "__main__":
    build()
