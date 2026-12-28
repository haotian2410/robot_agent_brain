"""Summarize original vs corrected point proposals, with one local evidence link per case."""
from collections import Counter

from common import R, input_rows, read, save, sha
from module_report import table, save_doc

OUT = R / "visual_placement"


def link(folder, name, label):
    path = folder / name
    if not path.is_file():
        return ""
    return f"[{label}]({path.relative_to(OUT)})"


def proposal(folder, sample, index):
    """Observe only. A matching point cannot overrule the region checks."""
    file = folder / f"placement-1-{index}.json"
    if not file.exists():
        return {}
    data = read(file)
    support = next(obj for obj in sample["table"] if obj["id"] == sample["target"])
    rows = data.get("placements", [])
    whole = [p["item_id"] for p in rows if p.get("surface_bbox") == support["bbox_2d"]]
    in_window = None
    if sample["window"] and len(rows) == 1 and rows[0]["item_id"] == sample["ids"][0]:
        x, y = rows[0]["point_xy"]
        l, t, r, b = sample["window"]
        in_window = l <= x <= r and t <= y <= b
    return dict(full_box=whole, window=in_window, raw=rows,
                path=str(file.relative_to(OUT)))


def audit():
    frozen = input_rows("points")
    packets = read(OUT / "scores.json")
    assert len(packets) == 60
    totals = {}
    by_case = {}
    changed = []
    misses = []
    rejected = []
    details = []
    for entry in packets:
        group, no = entry["kind"], entry["no"]
        sample = frozen[group][no-1]
        assert sample["no"] == no and sha(sample) == entry["case_sha"]
        key = ("s" if group == "single" else "m") + str(no)
        assert key not in by_case
        folder = OUT/group/f"{no:02}"
        assert folder == R / entry["evidence"]
        assert read(folder/"review.json") == entry and not (folder / "commands.json").exists()
        if entry["ok"]:
            commands = read(folder/"commands.preview.json")["commands"]
            items = [cmd["parameters"]["PickUp"]["target"] for cmd in commands]
            points = read(folder/"placement_order.json")
            assert len(points) == len(sample["ids"])
            assert points == entry["points"]
            assert sorted(items) == sorted(t["item_id"] for t in points)
            assert all(cmd["parameters"]["PlaceOn"]["target"] == sample["target"] for cmd in commands)
            assert not read(folder/"manifest.json")["dispatchable"]
        else:
            assert not (folder/"manifest.json").exists()
            assert (folder/"diagnostic.json").is_file()
        labels = "、".join(f"{t['item_id']}@({t['point_xy'][0]}, {t['point_xy'][1]})" for t in entry["points"])
        stage = "未出包" if not entry["ok"] else ("修正后通过" if entry["calls"] > 1 else "首次通过")
        region = "未标" if not sample["window"] else ("命中" if entry["window_ok"] else "未命中")
        if region == "未命中":
            misses.append([key, entry["text"], sample["window"], labels or entry["reason"],
                           link(folder,"placements.png","叠图") or link(folder,"diagnostic.json","诊断")])
        files = [link(folder,"rgb.png","原图"),link(folder,"numbered.png","编号"),link(folder,"placements.png","叠图"),
                 link(folder,"commands.preview.json","预览"),link(folder,"diagnostic.json","诊断")]
        for index in range(entry["calls"]):
            files.append(link(folder,f"placement-1-{index}.json","初选" if not index else "修正"))
        evidence = " · ".join(filter(bool,files))
        if entry["calls"] > 1:
            changed.append([key,entry["text"],stage,labels or entry["reason"],evidence])
        details.append([key,sample["key"],entry["text"],stage,region,labels or entry["reason"],evidence])
        attempts = [proposal(folder, sample, i) for i in range(entry["calls"])]
        last = attempts[-1] if attempts else {}
        if not entry["ok"]:
            check = "未标或缺点" if last.get("window") is None else ("命中" if last["window"] else "未命中")
            rejected.append([key,entry["reason"],last.get("full_box") or "无",check,evidence])
        by_case[key] = dict(stage=stage,window=region,n=len(entry["points"]),source=sample["key"],
                            reason=entry["reason"], attempts=attempts)
    rows=[]
    for letter, label in [("s","单点"),("m","整组")]:
        values=[v for k,v in by_case.items() if k.startswith(letter)]
        d=Counter(v["stage"] for v in values)
        total=totals[label]=dict(first=d["首次通过"],fixed=d["修正后通过"],failed=d["未出包"],
               images=len({v['source'] for v in values}),points=sum(v["n"] for v in values),
               windows=sum(v["window"]!="未标" for v in values),hits=sum(v["window"]=="命中" for v in values))
        rows.append([label,total["images"],total["first"],total["fixed"],total["failed"],total["points"],
                     f"{total['hits']}/{total['windows']}" if total["windows"] else "未标"])
    flat = [k for k,v in by_case.items() if v["reason"] == "invalid_surface_region"
            and v["attempts"] and v["attempts"][-1].get("full_box")]
    inside = [k for k in flat if by_case[k]["attempts"][-1].get("window")]
    save(OUT/"case_index.json",dict(summary=totals,items=by_case,whole_support=flat,within_label=inside))
    tested = totals["单点"]["windows"] - sum(
        t["stage"] == "未出包" and t["window"] != "未标"
        for k, t in by_case.items() if k.startswith("s")
    )
    sections = [
        "# 60 组视觉放置点复核",
        "这一步让 27B 在原图上选择放置中心。输入包括冻结的物体表、支撑面、搬运目标和要求，位置评分使用另行保存的预标窗口。点位检查只覆盖物体、相机、图片版本、归一化坐标、像素换算和交接协议，不保证机械臂可达、层板有足够空间或所选位置在三维上没有碰撞。",
        table("对象|照片数|首次通过|修正后通过|未出包|有效点数|独立窗口内",rows),
        "单点与整组各 30 条，合计 16 张不同原图，部分照片在两个任务组中复用。多层货架使用四张冷藏架实景图。托盘、桌面、分格容器等测试另取相应照片。图案样例保留结果图供人工查看，不按外形评分。",
        "图中 s 对应单点，m 对应多点。点位写为 对象号@(x, y)，坐标从左上角起算，X 向右，Y 向下，两个方向均归一化为 0～1000。结果包只保存候选任务，没有下发。",
        "[已出包的叠图](contact.png) · [未出包的候选图](rejected.html) · [局部区域为何未通过](rejected.md) · [完整数值与用时](scores.json) · [主报告](../report.md)",
        "## 位置和区域证据要分开看",
        f"共有 {len(rejected)} 组未生成交接包。{len(flat)} 组最后一次返回的局部区域与整个支撑物的包围框完全相同，触发 invalid_surface_region。其中 {len(inside)} 组虽然中心落进了单点预标窗口，仍缺少独立的局部支撑面证据。未计入有效交接。这些记录不能直接归因于放不下或控制端碰撞。",
        "建议后续分别检查要求提供局部证据的层板和分格，与已知单一水平面的边角任务。前者需要真实层板或分格的范围，后者可研究复用经确认的平面信息。本轮保留原有校验。",
        table("编号|未出包原因|整框对应成员号|最后候选的预标窗口|证据",rejected) if rejected else "全部生成预览。",
        "## 单点未命中预标区域的样本",
        f"有独立窗口的单点样本共 {totals['单点']['windows']} 条，其中 {tested} 条通过协议并有点可核对，实际落入窗口 {totals['单点']['hits']} 条。其余未交接的样本仍计入整体分母。",
        "检查叠图可见，[s14](single/14/placements.png) 的中心在灰色收纳框朝向相机的外壁上，[s17](single/17/placements.png) 的中心在沥水篮左上边缘外侧。两次都通过了二维包围框检查。由同一个模型同时提出点和局部范围，无法单独证明该处是可承载的空位。对照 [m1](multi/01/placements.png)，模型把两个点放在了事先提供的同一层可见货架范围内。",
        "另有一处值得核对。[m25](multi/25/placements.png) 通过了协议，两个点在图片上看起来都偏到了台面前侧的立面。这里的整张桌面预设框覆盖立面，窗口又没有独立标注。这是人工复核发现的风险，未修改分数。若要区分水平面和立面，需进一步使用可见区域轮廓或深度证据。",
        table("编号|用户目标|预标范围|实际点或诊断|证据",misses) if misses else "带独立区域标注的样本均命中。其余单点仅按协议核对。",
        "## 触发补充选点的任务",
        table("编号|用户目标|结果|最终点或拒绝原因|文件",changed) if changed else "没有触发额外调用。",
        "## 逐项结果",
        table("编号|图片|用户目标|协议|窗口|点位或诊断|文件",details)
    ]
    save_doc(OUT/"review.md",sections)
    print(totals)


if __name__ == "__main__":
    audit()
