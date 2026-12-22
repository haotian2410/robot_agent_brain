"""Live, read-only D and local batch router validation (never creates a session)."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
from time import perf_counter

import httpx

from robot_agent_brain.models.qwen_http import QwenHTTPProvider
from robot_agent_brain.models.task_decomposition import TaskDecompositionRequest, execution_segments

# Annotated goals and labels are used only to check the response.
CN = [
    ("E", "新增一只马克杯"), ("E", "把它改成蓝色"), ("Q", "查询它的颜色"),
    ("R", "拿起苹果"), ("R", "把它放在篮子里"), ("E", "再加四枚棒球"),
    ("L", "把这四枚棒球排成方阵"), ("Q", "桌面上一共有几个球"),
    ("R", "拉开抽屉"), ("R", "把杯子放到抽屉里"), ("R", "关上抽屉"), ("Q", "抽屉现在关好了吗")]
EN = [
    ("E", "Add a bowl"), ("E", "Paint it pink"), ("Q", "Which color is it"),
    ("R", "Pick up the pear"), ("R", "Put it in the bowl"), ("E", "Create four cubes"),
    ("L", "Arrange those cubes in a row"), ("Q", "How many cubes are on the table"),
    ("R", "Open the cabinet"), ("R", "Put the bowl in the cabinet"), ("R", "Close the cabinet"),
    ("Q", "Is the cabinet closed")]
NAMES = dict(E="scene_edit", Q="scene_query", L="scene_layout", R="robot_task")


def suite():
    for lang, source, sep in [("zh",CN,"，然后"),("en",EN,", then ")]:
        for count in [1,6,7,12]:
            yield lang+str(count), source[:count], sep, 4096
    # Keep a conditional request for clarification with its action. A
    # separate unconditional question remains a real query boundary.
    yield "zh_condition", [("E","把最靠左的零件变成蓝色；如果位置一样，先问我选哪个")],"",4096
    yield "en_condition", [("E","Paint the nearest block green, ask me first if two are equally near")],"",4096
    yield "zh_following_query", [("E","把最左边的零件改成蓝色"),("Q","蓝色零件有几个")],"，然后",4096
    yield "zh_unpunctuated", [("E","删掉桌上的红球"),("L","用六个蓝球拼一个正方形")], "", 4096
    yield "zh_comma", [("E","把钢笔改成紫色"),("Q","现在有哪些物体")], "，",4096
    yield "zh_preserve", [("E","把方块移到量杯前面，量杯保持原位")], "",4096
    yield "en_preserve", [("E","Move the brush beside the jar, leaving the jar in place.")], "",4096
    yield "en_shared", [("R","Put the yellow block and the orange in the box.")], "",4096
    yield "forced_pages", [("R","打开橱柜"),("R","把小碗放进橱柜"),("R","把勺子也放进去"),
                           ("R","关上橱柜"),("R","拿起水壶"),("R","把水倒进杯子"),
                           ("R","把水壶放回台面")],"，然后",35


def verbatim(text):
    # Source offsets are verified separately by source_spans(). A boundary
    # can contain more than one discourse connective, e.g. 然后再.
    return re.sub(r"^\s*(?:再|然后|接着|then\s+)+|\s*[,.;，。；]$", "",text,flags=re.I).strip().casefold()


def _unified(provider, text):
    from robot_agent_brain.context_v3.contracts import Snapshot
    from robot_agent_brain.context_v3.reader import read
    from robot_agent_brain.context_v3.scheduler import Run, compile_run
    snapshot = Snapshot(text, '{"task_status":"empty","references":{},"recent_tasks":[]}', "offline")
    decision = read(provider, snapshot)
    if decision.intent != "new_task":
        raise ValueError("context_" + decision.intent)
    run = compile_run(None, Run("probe", snapshot, decision), provider)
    parts = [p for s in run.segments for p in s.parts]
    return dict(actual=[[p.route, p.instruction] for p in parts],
                segments=[s.step.kind.value for s in run.segments],
                sources=[s.clauses for s in run.segments],
                context=run.trace(), motion_segments=sum(s.step.kind.value == "robot_task" for s in run.segments))


def one(provider, name, rows, sep, budget, context_mode="v2"):
    provider.planner_max_completion_tokens = budget
    provider.fusion_task_id = name
    provider.calls.clear()
    provider.fusion_router.calls.clear()
    text = sep.join(c for _,c in rows)
    result = {"id":name,"instruction":text,"budget":budget,"expected":rows,"error":None,
              "context_mode":context_mode}
    start=perf_counter()
    try:
        if context_mode == "v3":
            result.update(_unified(provider,text))
        else:
            plan=provider.decompose(TaskDecompositionRequest(instruction=text))
            groups,sources=execution_segments(plan.steps)
            result.update(actual=[[step.kind.value,step.instruction] for step in plan.steps],
                segments=[s.kind.value for s in groups],sources=sources,
                motion_segments=sum(s.kind.value=="robot_task" for s in groups))
    except Exception as exc:
        result["error"]=str(exc)
    result["seconds"]=perf_counter()-start
    result["d_pages"]=provider.last_decomposition_pages
    result["calls"]=list(provider.calls)
    result["router_calls"]=len(provider.fusion_router.calls)
    result["spans"]=[s for page in result["d_pages"] for s in page.get("steps",[])]
    result["split_ok"]=([verbatim(c) for _,c in rows]==[verbatim(x["instruction"]) for x in result["spans"]])
    result["routes_ok"]=([NAMES[k] for k,_ in rows]==[k for k,_ in result.get("actual",[])])
    result["ok"]=bool(result["split_ok"] and result["routes_ok"] and result["router_calls"]==1 and
                      (budget>100 or (result["motion_segments"]==1 and len(result["d_pages"])>1)))
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("out",type=Path)
    p.add_argument("--cycles",type=int,default=3)
    p.add_argument("--only",default="")
    p.add_argument("--router", choices=["0.6","1.7"], default="1.7")
    p.add_argument("--weights",type=Path,default=None)
    p.add_argument("--context-mode", choices=("v2","v3"), default="v2")
    args=p.parse_args()
    out=args.out
    out.mkdir(parents=True, exist_ok=True)
    with httpx.Client(trust_env=False,timeout=180) as http:
        url="http://127.0.0.1:8080/v1"
        model=http.get(url+"/models").json()["data"][0]["id"]
        router_url = "http://127.0.0.1:"+{"0.6":"8100","1.7":"8101"}[args.router]+"/v1"
        router_name = "Qwen3-"+args.router+"B"
        if router_name not in {m["id"] for m in http.get(router_url+"/models").json()["data"]}:
            raise ValueError("router_model_mismatch")
        provider=QwenHTTPProvider(url,model,client=http,fusion_evidence_dir=out/"diagnostics",
                       fusion_router_weights=args.weights,
                       fusion_router_url=router_url, fusion_router_model=router_name)
        for cycle in range(1,args.cycles+1):
            for name,rows,sep,budget in suite():
                if args.only and not re.search(args.only,name):
                    continue
                key=f"{cycle}-{name}"
                path=out/(key+".json")
                if path.exists():
                    existing = json.loads(path.read_text())
                    if existing.get("router")!=router_name or existing.get("context_mode","v2")!=args.context_mode:
                        raise ValueError("Use a separate output directory for each model and context protocol")
                    continue
                rec=one(provider,key,rows,sep,budget,args.context_mode)
                rec["router"]=router_name
                path.write_text(json.dumps(rec,ensure_ascii=False,indent=2))
                print(key,rec["ok"],rec["split_ok"],rec["routes_ok"],round(rec["seconds"],2),len(rec["d_pages"]),
                      (rec.get("error") or "")[:120],flush=True)


if __name__=="__main__":
    main()
