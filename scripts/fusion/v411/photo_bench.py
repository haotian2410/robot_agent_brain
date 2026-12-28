"""Isolated RGB point benchmark with prebound IDs, preview-only output and offline scoring."""

import argparse
import base64
import hashlib
import json
import math
import os
import statistics
import time
from html import escape
from pathlib import Path

import httpx
from jsonschema import ValidationError


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def load_cases(root):
    seen = set()
    for scene, support in (("shelves", "multiple_surfaces"), ("bins", "compartments")):
        folder = root / scene
        metadata = {}
        for manifest in folder.glob("*sources.json"):
            records = json.loads(manifest.read_text())
            if isinstance(records, list):
                records = {r["file"]: r for r in records}
            metadata.update(records)
        for path in sorted(folder.glob("*.json")):
            if path.stem.endswith("sources"):
                continue
            cases = json.loads(path.read_text())
            if not isinstance(cases, list) or not cases or "regions" not in cases[0]:
                continue
            for row in cases:
                if row["id"] in seen or not row["id"].isalnum():
                    raise ValueError("invalid_case_id")
                seen.add(row["id"])
                raw = (folder / row["file"]).read_bytes()
                sha = digest(raw)
                if sha != metadata[row["file"]]["sha256"]:
                    raise ValueError("image_hash_mismatch")
                boxes = [row["support_box"], *row["regions"]]
                if row["source_box"] is not None:
                    boxes.append(row["source_box"])
                for l, t, r, b in boxes:
                    if not (0 <= l < r <= 1000 and 0 <= t < b <= 1000):
                        raise ValueError("bad_fixture_coordinates")
                yield dict(row, scene=scene, support_type=support, sha256=sha)


class Recorder:
    """Use vision.ask's native schema and original RGBs. Store exact PNG payloads once."""

    def __init__(self, client, folder):
        self.client, self.folder, self.calls = client, folder, []

    def _call(self, stage, prompt, parts, schema, *, retry_index, **_):
        body = {
            "model": "v46-27b",
            "temperature": 0,
            "stream": False,
            "max_tokens": 128 if stage.startswith("placement-") else 2048,
            "chat_template_kwargs": {"enable_thinking": False},
            "messages": [
                {"role": "system", "content": prompt},
                {"role": "user", "content": parts},
            ],
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "point", "strict": True, "schema": schema},
            },
        }
        prefix = f"{stage}-{retry_index}"
        evidence = []
        images = iter(
            ("numbered.png",) if stage == "task_skills" else ("rgb.png", "numbered.png")
        )
        for part in parts:
            if part["type"] == "image_url":
                name = next(images)
                payload = base64.b64decode(
                    part["image_url"]["url"].split(",", 1)[1], validate=True
                )
                (self.folder / name).write_bytes(payload)
                evidence.append(
                    {
                        "type": "image_url",
                        "image_url": {"url": name, "sha256": digest(payload)},
                    }
                )
            else:
                evidence.append(part)
        save(
            self.folder / f"{prefix}.request.json",
            {
                **body,
                "messages": [
                    body["messages"][0],
                    {"role": "user", "content": evidence},
                ],
            },
        )
        call = {"prefix": prefix, "retry_index": retry_index}
        self.calls.append(call)
        start = time.perf_counter()
        try:
            response = self.client.post("/v1/chat/completions", json=body)
            call["http_ms"] = round((time.perf_counter() - start) * 1000, 2)
            call["http_status"] = response.status_code
            (self.folder / f"{prefix}.response.json").write_bytes(response.content)
            response.raise_for_status()
            result = response.json()
            call["usage"] = result.get("usage")
            return json.loads(result["choices"][0]["message"]["content"])
        except Exception as exc:
            call.setdefault("http_ms", round((time.perf_counter() - start) * 1000, 2))
            call["error"] = str(exc)[:300]
            raise
        finally:
            save(self.folder / "calls.json", self.calls)


def preview(
    client,
    folder,
    raw,
    *,
    instruction,
    item,
    support,
    support_type,
    source_box,
    support_box,
):
    from robot_agent_brain.v4 import placement, vision

    model = Recorder(client, folder)
    provider = vision.RealVisionProvider(raw, 1)
    held = source_box is None
    source = {"id": 1, "label": item, "kind": "object"}
    if not held:
        source["bbox_2d"] = source_box
    target = {
        "id": 2,
        "label": support,
        "kind": "support",
        "bbox_2d": support_box,
        "support": support_type,
    }
    objects = [source, target]
    obs = {**provider.meta, "objects": objects}
    numbered = vision.mark(provider.image, [o for o in objects if "bbox_2d" in o])
    save(folder / "objects.json", obs)
    op = {
        "skill": "PlaceOn" if held else "PickAndPlace",
        "step": 1,
        "arm": "arm1",
        "item": 1,
        "target": 2,
        "relation": "visual_placement",
        "group_id": "placement",
        "description": instruction,
    }
    plan = {"status": "ready", "skills": [op]}
    hands = {"arm1": 1 if held else None}
    rows, groups, predicted = vision.compile_preview(plan, objects, 1, hands)
    planner = placement.VisualPlacementPlanner(model, folder, provider, obs, numbered)
    planner.plan(groups, instruction)
    params = rows[0]["parameters"]
    place = params if held else params["PlaceOn"]
    point = place["placement_2d"]
    if (
        point["observation_id"] != obs["observation_id"]
        or place["target"] != 2
        or {"relation", "layer", "base_relation"} & place.keys()
    ):
        raise ValueError("unexpected_visual_protocol")
    manifest = dict(
        **provider.meta,
        runtime_mode="real",
        dispatchable=False,
        executed=False,
        status="ready",
        visual_placement=True,
        task_skills=plan["skills"],
        predicted=predicted,
        prebound=True,
        simulated_hands=hands,
    )
    save(folder / "commands.preview.json", dict(manifest, commands=rows))
    save(folder / "manifest.json", manifest)
    return point["point_xy"]


def run(client, root, output, case):
    folder = output / case["id"]
    folder.mkdir()
    point, error = None, None
    raw = (root / case["scene"] / case["file"]).read_bytes()
    start = time.perf_counter()
    try:
        # Do not supply filenames, case IDs, region labels or scoring notes to the planner.
        point = preview(
            client,
            folder,
            raw,
            instruction=case["text"],
            item=case["source"],
            support=case["support"],
            support_type=case["support_type"],
            source_box=case["source_box"],
            support_box=case["support_box"],
        )
    except (ValueError, RuntimeError, httpx.HTTPError, ValidationError) as exc:
        error = f"{type(exc).__name__}: {str(exc)[:500]}"
        save(
            folder / "diagnostic.json",
            {"error": error, "executed": False, "dispatchable": False},
        )
    elapsed = round((time.perf_counter() - start) * 1000, 2)
    path = folder / "calls.json"
    calls = json.loads(path.read_text()) if path.exists() else []
    hit = point is not None and any(
        l <= point[0] <= r and t <= point[1] <= b for l, t, r, b in case["regions"]
    )
    result = {
        "id": case["id"],
        "scene": case["scene"],
        "text": case["text"],
        "source_url": case["url"],
        "image": case["file"],
        "held": case["source_box"] is None,
        "error": error,
        "point_xy": point,
        "hit": hit,
        "elapsed_ms": elapsed,
        "calls": len(calls),
        "vlm_ms": round(sum(c["http_ms"] for c in calls), 2),
    }
    save(folder / "score.json", result)
    print(result, flush=True)
    return result


def metrics(rows):
    times = sorted(row["vlm_ms"] for row in rows if row["calls"])
    return {
        "count": len(rows),
        "images": len({(r["scene"], r["image"]) for r in rows}),
        "calls": sum(r["calls"] for r in rows),
        "retries": sum(max(0, r["calls"] - 1) for r in rows),
        "previews": sum(r["point_xy"] is not None for r in rows),
        "hits": sum(r["hit"] for r in rows),
        "mean_ms": round(statistics.mean(times), 1) if times else None,
        "p50_ms": round(statistics.median(times), 1) if times else None,
        "p95_ms": times[math.ceil(0.95 * len(times)) - 1] if times else None,
    }


def gallery(output, rows, totals):
    labels = {
        c["id"]: c for c in json.loads((output / "frozen_cases.json").read_text())
    }
    page = [
        f"""<!DOCTYPE html><html lang="zh-CN"><meta charset="utf-8">
<title>货架与分格容器选点复测</title>
<style>
body{{max-width:1300px;margin:auto;padding:2%;font:16px/1.5 system-ui;background:#f1f5f9;color:#123}}
main{{display:grid;gap:18px;grid-template-columns:repeat(auto-fit,minmax(min(100%,460px),1fr))}}
article{{background:white;border-radius:14px;padding:14px}} h2{{font-size:17px}} a{{color:#076791}}
figure{{position:relative;margin:0}} img{{width:100%;display:block}}
svg{{position:absolute;inset:0;width:100%;height:100%;pointer-events:none}}
rect{{stroke:#008249;fill:#00bb6630;stroke-width:2;vector-effect:non-scaling-stroke}}
label{{display:block;margin-bottom:15px}}body:has(input:not(:checked)) svg{{display:none}}
</style>
<h1>货架与分格容器选点复测</h1>
<p>{totals["images"]} 张实拍 · {totals["previews"]} / {totals["count"]} 生成预览 · {totals["hits"]} 点落入预标区域 · 中位请求耗时 {totals["p50_ms"]} ms</p>
<p>本次预先给定源物和支撑物。蓝框为完整物体，红点为模型建议，绿色区域仅用于离线对照。
绿色矩形保守覆盖可见区域，落在其外的点可结合照片再核对。未执行动作。</p>
<label><input type="checkbox" checked> 显示预标区域</label><main>"""
    ]
    for row in rows:
        key = row["id"]
        case = labels[key]
        image = (
            f"{key}/placements.png"
            if row["point_xy"]
            else f"../{row['scene']}/{row['image']}"
        )
        rects = "".join(
            f'<rect x="{l}" y="{t}" width="{r - l}" height="{b - t}"/>'
            for l, t, r, b in case["regions"]
        )
        result = "命中" if row["hit"] else ("框外" if row["point_xy"] else "未生成")
        artifact = "commands.preview.json" if row["point_xy"] else "diagnostic.json"
        page.append(f'''<article><b>{key} · {result} · {row["point_xy"] or "—"} · {row["vlm_ms"]} ms</b>
<h2>{escape(row["text"])}</h2>
<figure><a href="{image}"><img alt="{key}" src="{image}"></a>
<svg viewBox="0 0 1000 1000" preserveAspectRatio="none">{rects}</svg></figure>
<p>{escape(case["note"])}</p>
<a href="{key}/{artifact}">任务证据</a> · <a href="{key}/calls.json">调用记录</a> ·
<a href="{escape(row["source_url"])}">照片出处</a></article>''')
    (output / "index.html").write_text("\n".join(page) + "</main></html>")


def report(output, rows):
    groups = {"overall": metrics(rows)}
    for scene in ("shelves", "bins"):
        groups[scene] = metrics([r for r in rows if r["scene"] == scene])
    save(output / "report.json", {"metrics": groups, "rows": rows})
    lines = [
        "# 新实拍选点复测",
        "",
        (
            "预先绑定源物与完整支撑物，模型只接收原句、物体表、原图和编号图。"
            "持物状态由实验模拟。命中按原图归一化坐标 0～1000 落入独立预标区域计算，"
            "不评价抓取或实际放置可行性。耗时为每题 VLM 请求耗时之和，包含重试。"
        ),
        "",
        "|类别|图片|任务|产生预览|区域命中|重试|平均 ms|P50 ms|P95 ms|",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for key, label in (("shelves", "货架"), ("bins", "分格容器"), ("overall", "合计")):
        lines.append(
            (
                "|" + label + "|{images}|{count}|{previews}|{hits}|{retries}|"
                "{mean_ms}|{p50_ms}|{p95_ms}|"
            ).format(**groups[key])
        )
    lines += [
        "",
        "|证据|原句|模拟持物|建议点|命中|调用|耗时 ms|来源|",
        "|---|---|---|---|---|---:|---:|---|",
    ]
    for row in rows:
        link = "placements.png" if row["point_xy"] else "diagnostic.json"
        lines.append(
            f"|[{row['id']}]({row['id']}/{link})|{row['text']}|{'是' if row['held'] else '否'}|"
            f"{row['point_xy'] or '未生成'}|{'是' if row['hit'] else '否'}|"
            f"{row['calls']}|{row['vlm_ms']}|[原图来源]({row['source_url']})|"
        )
    (output / "report.md").write_text("\n".join(lines) + "\n")
    gallery(output, rows, groups["overall"])
    print(groups)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--run",
        action="store_true",
        help="Run the isolated VLM. Default only validates photos.",
    )
    parser.add_argument("--name", default="bench")
    args = parser.parse_args()
    root = Path(os.environ["A"]) / "photos"
    cases = list(load_cases(root))
    if not cases or Path(args.name).name != args.name or args.name in ("", ".", ".."):
        raise ValueError("invalid_cases_or_output")
    print(f"{len(cases)} tasks on {len({c['sha256'] for c in cases})} photos")
    if not args.run:
        return
    from policy411 import activate

    output = root / args.name
    output.mkdir()
    save(output / "frozen_cases.json", cases)
    with (
        activate(),
        httpx.Client(
            base_url="http://127.0.0.1:8167", timeout=120, trust_env=False
        ) as client,
    ):
        rows = [run(client, root, output, case) for case in cases]
    report(output, rows)


if __name__ == "__main__":
    main()
