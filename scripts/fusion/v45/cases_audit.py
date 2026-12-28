"""Read-only reference checks and a standalone image-plane annotation viewer."""

import json
import re
import sys
from collections import Counter
from hashlib import sha256
from pathlib import Path

from cases45 import ROOT
from PIL import Image


def fingerprint(path):
    return sha256(path.read_bytes()).hexdigest()


def info(item, entry, manifest):
    p = Path(entry["image"])
    ref = manifest["photos"][str(p)]
    assert p.is_file() and ref["sha256"] == fingerprint(p)
    with Image.open(p) as image:
        size = list(image.size)
        image.verify()
    if ref["mode"] == "real":
        src = p
        if p.name == "original.rgb":
            src = (
                ROOT / json.loads(p.with_name("input.json").read_text())["image"]
            ).resolve()
            if src.exists():
                assert fingerprint(src) == ref["sha256"]
        metadata = src.with_suffix(".json")
        if metadata.is_file():
            meta = json.loads(metadata.read_text())
            assert ref["sha256"] == meta["sha256"]
            source = meta["source"]
            group = "用户实拍" if not source else "公开实拍"
        else:
            source = str(src)
            group = "用户实拍"
    else:
        src = p
        source = entry["scene_path"]
        scene = json.loads(Path(source).read_text())
        assert entry["scene_id"] == scene["scene_id"]
        assert all(
            any(x["object_id_in_scene"] == o["id"] for x in scene["objects"])
            for o in entry["objects"]
        )
        group = "MuJoCo 自建" if "mjcf" in scene else "历史仿真"
    return {
        "kind": group,
        "source": source,
        "image": str(p),
        "sha256": ref["sha256"],
        "size": size,
        "first_case": item["id"],
        "ids": [],
    }


def audit(folder):
    manifest = json.loads((folder / "cases_frozen.json").read_text())
    sections = {}
    for k, signature in manifest["splits"].items():
        p = folder / (k + ".jsonl")
        assert signature == fingerprint(p)
        sections[k] = [json.loads(s) for s in p.read_text().splitlines()]
    assert {k: len(v) for k, v in sections.items()} == {
        "dev": 30,
        "eval": 150,
        "negative": 30,
    }
    records = sections["eval"] + sections["negative"]
    assert len({t["id"] for t in records}) == 180
    assert (
        len({re.sub("[^a-z0-9一-龥]", "", t["text"].casefold()) for t in records})
        == 180
    )
    links = {}
    for row in records:
        a = row["modes"]
        assert a["sim_truth"] == a["sim_vision"]
        assert a["sim_truth"]["arms"] == a["real"]["arms"]
        assert a["sim_truth"]["image"] != a["real"]["image"]
        assert {
            k: v for k, v in a["sim_truth"]["expected"].items() if k not in ("s", "d")
        } == {k: v for k, v in a["real"]["expected"].items() if k not in ("s", "d")}
        for key in ("sim_vision", "real"):
            ev = a[key]
            by_id = {o["id"]: o for o in ev["objects"]}
            assert len(by_id) == len(ev["objects"])
            for obj in by_id.values():
                x, y, right, bottom = obj["bbox_2d"]
                assert 0 <= x < right <= 1000 and 0 <= y < bottom <= 1000
            required = ev["expected"]
            if row["task"] == "standard":
                assert not required
            else:
                assert required["s"] in by_id
                if "d" in required:
                    assert required["s"] != required["d"] and required["d"] in by_id
                if required.get("m") == "visual":
                    assert "region" in ev
                if row["task"] in ("Open", "Close"):
                    assert by_id[required["s"]]["open_state"] == (
                        "open" if row["task"] == "Close" else "closed"
                    )
            if ev["image"] not in links:
                links[ev["image"]] = info(row, ev, manifest)
            links[ev["image"]]["ids"].append(row["id"])
    assert (
        len(links)
        == len({v["sha256"] for v in links.values()})
        == len(manifest["photos"])
    )
    groups = Counter(v["kind"] for v in links.values())
    counts = Counter(
        links[row["modes"][m]["image"]]["kind"]
        for row in sections["eval"]
        for m in ("sim_vision", "real")
    )
    extra = {}
    for mode in ("sim_vision", "real"):
        held = {t["modes"][mode]["image"] for t in records}
        dev = {t["modes"][mode]["image"] for t in sections["dev"]}
        extra[mode] = {"held_frames": len(held), "overlap_with_dev": len(dev & held)}
    summary = {
        "frame_counts": groups,
        "eval_sources": counts,
        "frames": list(links.values()),
        "frame_overlap": extra,
    }
    (folder / "sources.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2)
    )
    gallery(folder, records, links)
    print(groups, counts, extra)


def gallery(folder, records, links):
    import base64

    imgs = {}
    for path, entry in links.items():
        with Image.open(path) as im:
            mime = im.get_format_mimetype()
        imgs[path] = {
            "uri": "data:"
            + mime
            + ";base64,"
            + base64.b64encode(Path(path).read_bytes()).decode("ascii"),
            "kind": entry["kind"],
            "hash": entry["sha256"],
        }
    page = """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8"><title>V4.5 同题画面与独立标注</title>
<style>body{font-family:system-ui,sans-serif;color:#163047;background:#f2f6fa;max-width:1320px;margin:0 auto;padding:1.25em}h1{font-size:1.6em}
section{display:grid;grid-template-columns:repeat(auto-fit,minmax(400px,1fr));gap:1em}article{padding:1em;border:1px solid #d6e1eb;background:white;border-radius:12px}
small{color:#4d677a}select,button{padding:9px 12px;border:1px solid #bbccd9;border-radius:6px;background:white;max-width:75vw}figure{line-height:0;margin:1em 0;position:relative}
img{width:100%;height:auto}svg{position:absolute;top:0;left:0;width:100%;height:100%}.tag{font-weight:600}
code{word-break:break-word;color:#244661}</style></head><body><h1>V4.5　同题画面与独立标注</h1>
<p>150 条单任务与 30 条干扰指令。相同照片可对应多条任务，左右两栏的编号相互独立。</p>
<select id="pick"></select> <button id="prev">上一条</button> <button id="next">下一条</button>
<p id="role"></p>
<span style="color:#b50d59">粉色框表示操作对象</span>　<span style="color:#007492">青色框表示放置参照物</span>　<span style="color:#575712">黄色框表示视觉选点的近似目标区</span>
<section id="pair"></section><p>标注只用于图像平面上的核对。物理净空、实际设备能力和可执行性仍需控制端确认。双臂对照采用模拟能力。</p>
<script>
const rows=ROWS_HERE, sources=SOURCES_HERE, pick=document.getElementById('pick'), pair=document.getElementById('pair');
rows.forEach((r,i)=>pick.append(new Option(r.id+'　'+r.text,i)));
function render(i){
 i=(i+rows.length)%rows.length;pick.selectedIndex=i;const row=rows[i];pair.replaceChildren();
 document.getElementById('role').textContent='任务标签　'+row.task+'　　分组　'+row.category+'　　能力　'+row.modes.real.arms+' 臂';
 for(const k of ['sim_vision','real']){
  const ev=row.modes[k], im=sources[ev.image], card=document.createElement('article');
  const heading=document.createElement('b');heading.textContent=im.kind+'　'+im.hash.slice(0,12);card.append(heading);
  const frame=document.createElement('figure'), pic=document.createElement('img');pic.src=im.uri;pic.alt=im.kind;frame.append(pic);
  const ns='http://www.w3.org/2000/svg', svg=document.createElementNS(ns,'svg');
  svg.setAttribute('viewBox','0 0 1000 1000');svg.setAttribute('preserveAspectRatio','none');
  function rect(b,h){const r=document.createElementNS(ns,'rect');['x','y','width','height','stroke','stroke-width','fill','vector-effect'].forEach((t,j)=>r.setAttribute(t,[b[0],b[1],b[2]-b[0],b[3]-b[1],h,2,'none','non-scaling-stroke'][j]));svg.append(r);}
  const names=[];
  for(const x of ['s','d']){
   const z=ev.objects.find(o=>o.id===ev.expected[x]);if(z){rect(z.bbox_2d,x==='s'?'#ff3080':'#00ebff');names.push(z.label+' #'+z.id)}
  }
  if(ev.region)rect(ev.region,'#ffff3c');frame.append(svg);card.append(frame);
  const lines=document.createElement('p');lines.textContent=names.length ? names.join(' → ') : '应退出快速路径';card.append(lines);
  const code=document.createElement('code');code.textContent=JSON.stringify(ev.expected);card.append(code);pair.append(card);
 }
}
pick.onchange=()=>render(pick.selectedIndex);document.getElementById('prev').onclick=()=>render(pick.selectedIndex-1);document.getElementById('next').onclick=()=>render(pick.selectedIndex+1);render(0);
</script></body></html>"""
    esc = lambda obj: json.dumps(
        obj, ensure_ascii=False, separators=(",", ":")
    ).replace("<", r"\u003c")
    (folder / "references.html").write_text(
        page.replace("ROWS_HERE", esc(records)).replace("SOURCES_HERE", esc(imgs))
    )


if __name__ == "__main__":
    audit(Path(sys.argv[1]))
