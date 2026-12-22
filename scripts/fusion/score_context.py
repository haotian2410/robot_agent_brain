"""Validate archived V3 C+D fixture runs by effects, never just by a green UI badge.

python scripts/fusion/score_context.py <root> v06core ... [--baseline]
Input is the pre-registered cd-core-b.json with the two-apple and OLS fixtures.
The JSON report includes every failed check and links to original evidence.
"""
from __future__ import annotations

import argparse
import json
import math
import re
from pathlib import Path


def read(path):
    return json.loads(path.read_bytes()) if path.is_file() else {}


def objects(scene):
    return {o["object_id_in_scene"]: {c["component_type"]: c["properties"] for c in o["components"]}
            for o in scene.get("objects", [])}


def actual_commands(folder):
    values = []
    for c in read(folder / "artifacts" / "commands.json").get("commands", []):
        args = c.get("parameters", {})
        if c.get("skill_name") == "PickAndPlace":
            values.append((args.get("PickUp", {}).get("target"), args.get("PlaceOn", {}).get("target")))
        else:
            values.append((c.get("skill_name"), args.get("target")))
    return values


TRANSFERS = {
    ("C02",2): [(10,12)], ("C03",2): [(10,12)], ("C03",3): [(10,13)],
    ("C05",1): [(8,12)], ("C05",2): [(8,12),(7,12)], ("C12",2): [(7,12)],
    ("X04",3): [("PickUp",11)], ("X08",2): [(10,13)], ("X08",4): [(7,13)],
    ("X09",1): [(7,13),(8,12)], ("X09",2): [(8,12),(7,13)]}
SPECIAL_COMMITS = {("C07",1):1, ("X07",1):1, ("X02",1):3, ("X03",2):2}


def audit(case, session, baseline):
    code = session.name
    rows, memory = [], {}
    for turn, exp in enumerate(case["turn_expectations"], 1):
        tag = code, turn
        path = session/"turns"/f"{turn:04d}"
        get = lambda f: read(path/(f+".json"))
        d = get("task_result")
        metrics = d.get("metrics", {})
        cd = metrics.get("context_decomposition", {})
        intent = cd.get("decision", {}).get("intent")
        before, after = objects(get("before_scene")), objects(get("scene"))
        first, final = get("before_scene_identity"), get("scene_identity")
        pic = get("screenshot_metadata")
        commands = actual_commands(path)
        actual = d.get("outcome")
        expected = exp["outcome"]
        commit_count = SPECIAL_COMMITS.get(tag, int(expected == "scene_updated"))
        receipts = [r for r in d.get("commitReceipts", ()) if r.get("status") == "committed"]
        verdict = {}
        def check(label, ok):
            verdict[label] = bool(ok)
        def color(i):
            return after.get(i, {}).get("MeshRenderer", {}).get("forceOverrideColor", "").upper()
        def kind(i):
            return after.get(i, {}).get("Semantic", {}).get("semantic_name","").lower()
        def position(objs, i):
            return objs.get(i,{}).get("Transform",{}).get("position", [math.nan]*3)
        added = set(after) - set(before)
        deleted = set(before) - set(after)
        changed = {i for i in set(before)&set(after) if before[i] != after[i]}
        reply = d.get("reply") or ""
        check("terminal", actual == expected and d.get("executed") is False)
        check("commands_in_order", commands == TRANSFERS.get(tag, []))
        check("receipts", commit_count == len(receipts) and
              len({r["transactionID"] for r in receipts}) == len(receipts))
        check("commit_status", not commit_count or d.get("scene_commit_status") == "committed")
        check("identity", bool(first and final) and (
            first == final and before == after if not commit_count else
            bool(receipts) and receipts[-1].get("sceneDigest") == final.get("sceneDigest")
            and first.get("scene_version",0)+commit_count == final.get("scene_version")))
        check("screenshot", bool(pic.get("status") == "captured" and (path/"screenshot.png").exists()
                                and all(pic.get(k) == final.get(k) for k in
                                    ("sceneDigest","scene_id","scene_version","scene_sub_version"))))
        if turn > 1:
            check("continuity", memory.get("previous") == first)
        memory["previous"] = final
        if not baseline:
            check("decision", bool(intent))
        if code in ("C01","C08"):
            if turn == 1:
                memory["created"] = added
                check("new_apples", len(added) == (2 if code=="C01" else 1)
                      and not changed and not deleted and all(kind(i)=="apple" for i in added))
            elif code=="C01":
                check("blue_set", changed == memory["created"] and all(color(i)=="#0000FF" for i in changed))
            elif turn == 2:
                check("same_ref", any(f"#{i}" in reply for i in memory.get("created", ())))
                check("answer_size", "×" in reply and "cm" in reply)
            else:
                check("delete_created_only", deleted == memory["created"] and not changed and not added)
        if tag == ("C02",1):
            check("left_blue", color(10)=="#0000FF" and changed=={10})
        if tag in {("C04",1),("X05",3)}:
            i, delta = (7,.05) if code=="C04" else (10,.10)
            source = position(before,i)
            check("exact_move", changed == {i} and math.dist([source[0]+delta,*source[1:]],position(after,i)) < 1e-6)
        if tag == ("C04",2):
            # Not every question resolves the ambiguity: the object is
            # known, but an additional and an absolute distance differ.
            check("distance_scope", re.search("累计|合计|总|一共|原[来位点始]|最终|起[点始]",reply)
                  and re.search("再|额外|当前|现在|基础|追加|继续|另|增加|多移",reply))
        if tag == ("C09",2):
            check("clarify_effect", re.search("新|建|添加|加一|生成",reply)
                  and re.search("改|染|蓝|变色|另一个",reply))
        if tag in {("C07",1),("X07",1)}:
            check("banana_once", len(added)==1 and kind(next(iter(added)))=="banana" and not changed and not deleted)
        if tag == ("C07",2):
            check("left_deleted", not added and deleted=={10} and not changed)
        if tag == ("C10",2):
            check("independent_query", (baseline or intent=="new_task") and re.search(r"\b1\b|1 个", reply))
        if tag == ("C12",2):
            check("english", d.get("response_language")=="en-US" and not re.search(r"[\u3400-\u9fff]",reply))
        if code == "X01":
            check("exclusive", color(10)=="#FF0000" and (turn==1 or (color(7)=="#0000FF" and changed=={7})))
        if code == "X02":
            check("created_then_deleted", before==after and len(metrics.get("steps", ()))==3)
        if tag == ("X03",2):
            check("mixed", color(8)=="#0000FF" and set(after)==set(before)
                  and {7,10,11} <= changed and "1 个" in reply)
        if tag == ("X04",2):
            check("cancel", baseline or intent=="cancel")
        if tag == ("X06",2):
            check("suffix", changed=={7} and color(7)=="#0000FF" and "2 个" in reply)
        if tag == ("X07",2):
            check("new_goal", changed=={11} and not added and color(11)=="#00FF00" and "2 个" in reply)
        if tag == ("X08",3):
            check("not_executed", "未执行" in reply or "尚未" in reply)
        errors = [k for k,v in verdict.items() if not v]
        rows.append(dict(case=code,turn=turn,task=d.get("taskID"),session=d.get("session_id"),
                         user=case["instructions"][turn-1],intent=intent,expected=expected,outcome=actual,
                         error=(d.get("error") or {}).get("code"),commands=commands,receipts=len(receipts),
                         changed=sorted(changed),added=sorted(added),deleted=sorted(deleted),
                         reply=reply,checks=verdict,failed=errors,path=str(path)))
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root",type=Path)
    parser.add_argument("labels",nargs="+")
    parser.add_argument("--baseline",action="store_true")
    args = parser.parse_args()
    out = args.root/"audit"
    out.mkdir(exist_ok=True)
    source = read(args.root/"inputs/cd-core-b.json")["sessions"]
    for label in args.labels:
        batch = next((args.root/label).glob("batch-*/sessions"))
        rows = [row for case in source for row in audit(case,batch/case["test_id"],args.baseline)]
        bad = [r for r in rows if r["failed"]]
        groups = len(source)-len({r["case"] for r in bad})
        print(label,len(rows)-len(bad),"/",len(rows),"turns",groups,"/",len(source),"sessions")
        for r in bad:
            print(r["task"],r["case"],r["turn"],r["error"],",".join(r["failed"]))
        (out/f"{label}_core.json").write_text(json.dumps(rows,ensure_ascii=False,indent=1)+"\n")


if __name__=="__main__":
    main()
