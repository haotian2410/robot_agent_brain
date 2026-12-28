"""Pair ledger with source photographs and manual local-box overlays."""

import sys
from html import escape
from pathlib import Path

from PIL import Image, ImageDraw

from scripts.fusion.v413.compare import read


def build(out):
    rows = read(out / "comparisons/anchors.json")
    sources = out / "comparisons/photos"
    sources.mkdir(exist_ok=True)
    html = [
        """<!doctype html><html lang=zh-CN><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>V4.13 ｜ 实体配对检查</title>
<style>body{font:16px/1.6 system-ui,sans-serif;color:#16364e;background:#f3f6fa;max-width:1080px;margin:auto;padding:20px}header{position:sticky;z-index:2;top:0;background:#f3f6fa;padding:8px 0}article{background:white;border:1px solid #d4e0ec;border-radius:16px;padding:20px;margin:22px 0;scroll-margin-top:80px}h2{font-size:20px;margin:0}p{margin:8px 0}small{color:#55718a}section{display:flex;flex-wrap:wrap;gap:8px}section div{flex:1;min-width:105px;background:#e7f1fd;border-radius:9px;padding:10px}img{display:block;width:100%;height:auto;margin:12px 0}a,button{color:#07578c}button{background:white;border:1px solid #a0b8cc;border-radius:7px;padding:6px 13px;margin-right:8px;cursor:pointer}button.on,.good{background:#d5f5e6;color:#146044}.warn{background:#fff0d9;color:#904408}.bad{background:#ffdddd;color:#ac2823}</style>
<h1>V4.13　物体身份逐项核对</h1>
<p>左边为历史帧，右边为当前帧。青框标记经核对的主体，L 是图片局部编号。缺少可靠主体框时保留原图。卡片中的 E 是各版本分配的稳定编号。</p>
<p>A 原流程　B 移除颜色　C 类别归一　D 双向匹配　E 控制优先　F 加上按需复核。每组图片各自独立建图。</p>
<header>"""
    ]
    for tag in [
        "全部",
        "原样本",
        "新样本",
        "保持",
        "待核验",
        "误关联",
        "重复新建",
        "缺框",
    ]:
        html.append(f'<button onclick="show(this)">{tag}</button>')
    html.append('<b id="count"></b></header>')
    for i, r in enumerate(rows, 1):
        key = r["scene"]
        tag = "原样本" if key.startswith("old") else "新样本"
        status = r["results"]["F"]["status"]
        name = f"{i:02}-{key}"
        pair = Image.new("RGB", (1212, 480), "#132638")
        pen = ImageDraw.Draw(pair)
        for j, f in enumerate(r["imgs"]):
            picture = Image.open(f).convert("RGB")
            picture.thumbnail((596, 425))
            x = 606 * j + (606 - picture.width) // 2
            y = 44 + (425 - picture.height) // 2
            pair.paste(picture, (x, y))
            local = r["first_local" if j == 0 else "second_local"]
            pen.text(
                (606 * j + 14, 8),
                ("BEFORE  " if j == 0 else "AFTER   ")
                + ("L" + str(local) if local else "NO RELIABLE BOX"),
                fill="#e6f3ff",
                font_size=21,
            )
            if box := r["boxes"][j]:
                coords = [
                    round(pos + z * s / 1000)
                    for pos, z, s in zip(
                        [x, y, x, y], box, [picture.width, picture.height] * 2
                    )
                ]
                pen.rectangle(coords, outline="black", width=4)
                pen.rectangle(coords, outline="#45fffa", width=2)
        pair.save(sources / (name + ".jpg"), quality=93)
        lab = escape(r["label"])
        first = "E" + str(r["first_id"]) if r["first_id"] else "无可靠框"
        html.append(
            f'<article id="row{i}" data-tags="{tag} {status}"><h2>{i:02}　{lab}　·　{key}　·　{status}</h2><small>原编号 {first}　｜　{escape(r["before"] or "—")} → {escape(r["after"] or "—")}　｜　{r["reason"]}</small>'
        )
        html.append(
            f'<img loading="lazy" src="comparisons/photos/{name}.jpg" alt="{lab}"><section>'
        )
        for v, decision in r["results"].items():
            value = decision["status"]
            number = "E" + str(decision["id"]) if decision["id"] else "—"
            style = {"保持": "good", "误关联": "bad", "重复新建": "warn"}.get(value, "")
            html.append(f'<div class="{style}"><b>{v}　{number}</b><br>{value}</div>')
        html.append(
            f'</section><p>任务　{escape(r["goal"])}　<a href="{r["trace"]}">查看关联记录</a>'
        )
        if (out / f"comparisons/{key}/review.json").exists():
            html.append(
                f'　<a href="comparisons/{key}/identity_review.png">复核局部图</a>　<a href="comparisons/{key}/review.json">复核判定</a>'
            )
        if r["retry"]:
            html.append("　含协议补测帧")
        html.append("</p></article>")
    html.append(
        """<script>function show(b){let n=0;document.querySelectorAll("button").forEach(x=>x.classList.toggle("on",x===b));document.querySelectorAll("article").forEach(a=>{a.hidden=b.textContent!=="全部"&&!a.dataset.tags.split(" ").includes(b.textContent);if(!a.hidden)n++});document.querySelector("#count").textContent=n+" 项"}show(document.querySelector("button"))</script></html>"""
    )
    (out / "identity_gallery.html").write_text("".join(html))


def audit(out):
    proofs = []
    for p in sorted((out / "comparisons").glob("*/review.json")):
        data = read(p)
        req = read(p.parent / "identity_candidates.json")
        grid = Image.open(p.parent / "identity_review.png")
        cols = grid.width // 224
        e = list(dict.fromkeys(c["entity_id"] for r in req for c in r["candidates"]))
        a = [row["local_id"] for row in req]
        for l, v in data["review"].items():
            if not v:
                continue
            photos = []
            for idx in [e.index(v), len(e) + a.index(int(l))]:
                x, y = (idx % cols) * 224, (idx // cols) * 224
                photos.append(grid.crop((x, y, x + 224, y + 224)))
            proofs.append((p.parent.name, v, l, photos))
    for i, (key, eid, local, photos) in enumerate(proofs):
        if i % 12 == 0:
            sheet = Image.new("RGB", (1360, 1024), "white")
        x = i % 3 * 453
        y = i % 12 // 3 * 256
        ImageDraw.Draw(sheet).text(
            (x + 5, y + 4), f"{key}  E{eid} - L{local}", fill="black", font_size=17
        )
        for j, im in enumerate(photos):
            sheet.paste(im, (x + j * 224, y + 26))
        sheet.save(out / f"comparisons/audit-{i // 12}.jpg", quality=93)
    print("reviewed links", len(proofs))


if __name__ == "__main__":
    build(Path(sys.argv[1]))
    audit(Path(sys.argv[1]))
