"""Local evidence only: check the optional support-box hypothesis on failed packets.

The production verifier is used on copies of saved responses. No inference, no
publishing or control path. Only an exactly duplicated optional overall box can
be omitted in this counterfactual. A matching semantic label is not inferred.
"""
from copy import deepcopy
from html import escape
from types import SimpleNamespace

from common import input_rows, read, save, sha, R
from robot_agent_brain.v4.placement import VisualPlacementPlanner
from module_report import save_doc, table

OUT = R / "visual_placement"


def verify(folder, obs, sample, placements):
    frame = SimpleNamespace(image=SimpleNamespace(size=tuple(obs["image_size"])))
    verifier = VisualPlacementPlanner(None, folder, frame, obs, None)
    try:
        verifier.verify(deepcopy(placements), [(op, {}) for op in sample["plan"]["skills"]])
    except ValueError as exc:
        return str(exc)
    return None


def check(sample, row):
    dest = R / row["evidence"]
    obs = read(dest / "objects.json")
    assert sha(sample) == row["case_sha"] and obs["objects"] == sample["table"]
    reject = read(dest / "diagnostic.json")
    assert reject["error"] == row["reason"] and not reject["dispatchable"] and not reject["executed"]
    assert not (dest / "commands.preview.json").exists()
    fp = dest / f"placement-1-{row['calls']-1}.json"
    raw = read(fp)
    assert raw["observation_id"] == obs["observation_id"] == row["observation_id"]
    pts = raw["placements"]
    assert verify(dest, obs, sample, pts) == row["reason"]
    support = next(t for t in sample["table"] if t["id"] == sample["target"])
    # Only structurally optional fields. Keep all layer, occupied-area,
    # coordinate, identity, and mandatory region checks unchanged.
    optional = not (
        sample.get("layer") or support.get("surfaces") or
        support.get("support") in {"multiple_surfaces", "compartments", "region_required"}
    )
    duplicate = [p["item_id"] for p in pts if p.get("surface_bbox") == support["bbox_2d"]]
    stripped = deepcopy(pts)
    cause = "required" if not optional else "not_repeated"
    tested = optional and bool(duplicate)
    if tested:
        for p in stripped:
            if p["item_id"] in duplicate:
                del p["surface_bbox"]
        cause = verify(dest, obs, sample, stripped)
    return dict(case=row["kind"][0]+str(row["no"]), folder=dest.relative_to(OUT).as_posix(),
                message=sample["text"], reason=row["reason"], duplicate=duplicate, optional=optional,
                checked=tested, residual=cause, other_checks_passed=tested and cause is None,
                image_size=obs["image_size"], points=pts, proposal=fp.relative_to(OUT).as_posix())


def render(entries):
    page = ['''<!DOCTYPE html><html lang="zh"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>未出包的视觉选点</title>
<style>
*{box-sizing:border-box}body{background:#f6f8fc;color:#183045;font:16px/1.55 system-ui,sans-serif;
max-width:1340px;margin:28px auto;padding:0 18px}h1{margin-bottom:4px;font-size:25px}p{margin:10px 0}
h2{font-size:17px;margin:0 0 14px;line-height:1.5}main{display:grid;
grid-template-columns:repeat(auto-fit,minmax(min(385px,100%),1fr));gap:16px;margin:22px auto}
article{background:white;border:1px solid #d9e1ed;padding:18px;border-radius:12px}
small{font-size:14px;color:#6e4a24}a{color:#075788}svg{display:block;width:100%;max-height:400px}
:target{border-color:#da632a;box-shadow:0 1px 8px #78461c28}
</style><h1>未出包的二维候选</h1><p>只显示被原始检查拦下的最后一份回答。橙色圆点旁的数字为物体编号。
原图、候选、诊断均可打开核对。没有下发，没有重新选点。</p><main>''']
    for row in entries:
        w,h=row["image_size"]
        page.append(f'<article id="{row["case"]}"><h2>{row["case"]} · {escape(row["message"])}</h2>')
        page.append(f'<svg viewBox="0 0 {w} {h}" xmlns="http://www.w3.org/2000/svg">'
                    f'<image href="{row["folder"]}/rgb.png" width="{w}" height="{h}"/>')
        radius=max(w,h)*.014
        for p in row["points"]:
            x,y=[c*(n-1)/1000 for c,n in zip(p["point_xy"],(w,h))]
            page.append(f'<circle cx="{x}" cy="{y}" r="{radius}" fill="#ed571f" stroke="white" stroke-width="{radius*.2}"/>'
                        f'<text text-anchor="middle" x="{x}" y="{y+radius*.42}" fill="white" font-weight="bold" font-size="{radius*1.3}">{p["item_id"]}</text>')
        page.append(f'</svg><p><small>{escape(row["reason"])}</small></p>'
                    f'<a href="{row["folder"]}/numbered.png">原始编号</a> · <a href="{row["proposal"]}">候选</a> · '
                    f'<a href="{row["folder"]}/diagnostic.json">诊断</a></article>')
    (OUT/"rejected.html").write_text("".join(page)+"</main></html>")


def build():
    inputs = input_rows("points")
    rows = read(OUT / "scores.json")
    entries = [check(inputs[row["kind"]][row["no"]-1],row) for row in rows if not row["ok"]]
    tested = sum(r["checked"] for r in entries)
    passed = sum(r["other_checks_passed"] for r in entries)
    render(entries)
    save(OUT/"rejected.json",dict(tested=tested,passed=passed,entries=entries))
    lines=[
        "# 局部空闲区域为何没有通过",
        f"保存的失败记录有 {len(entries)} 组。在 {tested} 组中，局部区域本来是可选字段，模型却原样复制了整个支撑物框。只在离线副本中省略与整体完全相同的可选框，原始位置和其余字段保持不动，另有 {passed} 组通过其余几何检查。没有重新调用模型，没有增加任何交接包，正式通过数保持不变。原检查逻辑可在 [placement.py](../../../../src/robot_agent_brain/v4/placement.py) 中的 verify 查看。",
        "这项对照只能确定在哪项校验被拦。略去可选框无法证明点位足够安全。多层货架、分格容器、指定层数或明确要求区域证据的任务，仍必须提供局部可见范围。已提供且与整体不同的框也不能自动省略。",
        "建议让模型只在任务需要时输出局部空闲区域，提供该字段就继续核验。将整框冒充局部空位与点位落在区域外区分为两种修正原因，便于下一轮保留有效点位。投影深度、实体尺寸和可达性仍需单独核实。",
        table("编号|原始拒绝|重复整框的成员|可选区域|省略后仍被拦的原因|证据",
              [[t["case"],t["reason"],t["duplicate"] or "无","是" if t["optional"] else "否",
                (t["residual"] or "其余检查通过") if t["checked"] else "未省略",
                f"[叠图](rejected.html#{t['case']}) · [原始回答]({t['proposal']})"] for t in entries]),
        "[独立检查的全部记录](rejected.json) · [全部 60 组](review.md)"
    ]
    save_doc(OUT/"rejected.md",lines)
    print(len(entries),tested,passed)


if __name__ == "__main__":
    build()
