"""One protocol retry, never retry an otherwise valid inventory based on scores."""

import shutil

import graph_vlm
import httpx
from inventory import dump, key
from jsonschema import ValidationError
from shared45 import R, read, save


def capture(manifest):
    refs = []
    for file in manifest:
        frames = read(file)
        refs.extend(frames if isinstance(frames, list) else [frames])
    for ref in sorted(set(refs)):
        p = R / "single_task/frames" / key(ref)
        if (p / "observation.json").exists():
            continue
        if not (p / "failure-0.json").exists():
            dump([ref])
        if (p / "observation.json").exists():
            continue
        if not (p / "failure-0.json").exists() or (p / "retry").exists():
            continue
        prev = graph_vlm.PROMPT
        try:
            graph_vlm.PROMPT += "\n上一次观测出现不合法框或响应截断。压缩为单行 JSON。检查并去掉重复框，不能重复输出同一个实例。"
            obs = graph_vlm.observe(ref, p / "retry", with_meta=True)
            obs.update(attempts=2, first_failure=read(p / "failure-0.json")["error"])
            shutil.copyfile(p / "retry/numbered.png", p / "numbered.png")
            save(p / "observation.json", obs)
            print(ref, "retry", len(obs["objects"]), flush=True)
        except (
            httpx.HTTPError,
            ValueError,
            ValidationError,
            OSError,
            IndexError,
            KeyError,
            TypeError,
        ) as e:
            print("retry failed", ref, repr(e))
        finally:
            graph_vlm.PROMPT = prev


if __name__ == "__main__":
    import sys

    capture(sys.argv[1:])
