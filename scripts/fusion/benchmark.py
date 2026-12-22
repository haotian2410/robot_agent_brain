"""Measure routing separately from U, binding, simulator and navigation."""
import argparse
import json
import random
import time
from collections import Counter
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

import httpx
from robot_agent_brain.models.qwen_http import QwenHTTPProvider
from robot_agent_brain.models.task_decomposition import TaskDecompositionRequest

ROOT = Path(__file__).resolve().parents[2]
PLAIN_PROMPT = (
    "把编号指令按用户要求分类。每项只选一个字母。"
    "E=直接编辑虚拟场景，包括增加、删除、修改属性、移动、挪动、move。"
    "L=让一组物体按形状、规律或区域排列。"
    "R=需要机械臂实际动作，例如抓、放已有物体、put、开关门、倾倒。"
    "Q=只询问当前信息、关系、历史或任务状态。"
    "?=缺少动作。注意否定词，按实际要做的事决定。"
    "输出 r 字符串，按原序写每句编号紧跟一个分类字母，不要空格。"
)


def classifier_input(blank_hints, plain):
    """Change only the experiment's input. The response schema/guards stay intact."""
    scope = ExitStack()
    if not (blank_hints or plain):
        return scope
    from robot_agent_brain.models import fusion_router
    if blank_hints:
        scope.enter_context(patch.object(fusion_router, "evidence", return_value={}))
    else:
        packet = fusion_router._packet

        def text_only(clauses):
            _, schema = packet(clauses)
            items = dict(enumerate(clauses, start=1))
            return json.dumps(items, ensure_ascii=False, separators=(",", ":")), schema

        scope.enter_context(patch.object(fusion_router, "_packet", text_only))
        scope.enter_context(patch.object(fusion_router, "PROMPT", PLAIN_PROMPT))
    return scope


def samples():
    examples = []
    for line in (ROOT / "examples/fusion_v2/route_labels.txt").read_text().splitlines():
        if line.startswith("["):
            route = line[1:-1]
            continue
        for lang, text in zip(("zh", "en"), line.split("|"), strict=True):
            examples.append((route, lang, text))
    assert len({row[2] for row in examples}) == 400
    assert set(Counter(row[0] for row in examples).values()) == {100}
    random.Random(20261220).shuffle(examples)
    return examples


def memory_kb(pid):
    if pid:
        for line in Path(f"/proc/{pid}/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1])


def main():
    p = argparse.ArgumentParser()
    p.add_argument("port", type=int)
    p.add_argument("out", type=Path)
    p.add_argument("--pid", type=int)
    p.add_argument("--cycles", type=int, default=1)
    p.add_argument("--limit", type=int, default=400)
    p.add_argument("--batch", type=int, default=1)
    p.add_argument("--holdout", type=Path)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--blank-hints", action="store_true",
                      help="Ablation. Keep the hint-review prompt but provide no cues.")
    mode.add_argument("--plain", action="store_true",
                      help="Pure classification of numbered sentences with no hint fields or review instruction.")
    mode.add_argument("--weights", type=Path, help="Frozen weights for the embedding endpoint, no hints.")
    args = p.parse_args()
    url = f"http://127.0.0.1:{args.port}/v1"
    client = httpx.Client(trust_env=False, timeout=120)
    name = client.get(url + "/models").json()["data"][0]["id"]
    qwen = QwenHTTPProvider(url, name, planner_max_completion_tokens=4096, client=client, live_catalog=True)
    head_sha = None
    if args.port != 8080:
        from robot_agent_brain.models.fusion_router import DecisionRouter, RouteError, protect_actions
        router = DecisionRouter(url, name, client=client, weights=args.weights)
        head_sha = router.readout.sha if router.readout else None
    cases = samples() if not args.holdout else [
        (entry["expected"], entry["lang"], entry["text"])
        for entry in map(json.loads, args.holdout.read_text().splitlines())]
    cases = cases[:args.limit]
    if args.batch < 1 or (args.batch != 1 and args.port == 8080):
        raise ValueError("batching requires the separate router")
    if args.port == 8080 and (args.blank_hints or args.plain or args.weights):
        raise ValueError("The old D has no separate router")
    groups = [cases[i:i+args.batch] for i in range(0,len(cases),args.batch)]
    done = set()
    if args.out.exists():
        for item in map(json.loads,args.out.read_text().splitlines()):
            cycle, i = map(int, item["key"].split(":"))
            if (item["key"] in done or cycle >= args.cycles or item["model"] != name
                    or item.get("head_sha256") != head_sha
                    or item.get("blank_hints", False) != args.blank_hints
                    or item.get("plain", False) != args.plain
                    or item["clauses"] != [r[2] for r in groups[i]]
                    or item["labels"] != [r[0] for r in groups[i]]):
                raise ValueError("Refusing to mix different trials into one measurement file")
            done.add(item["key"])
    with args.out.open("a") as f:
        for cycle in range(args.cycles):
            for i, group in enumerate(groups):
                expected, language, text = group[0]
                clauses = [row[2] for row in group]
                key = f"{cycle}:{i}"
                if key in done:
                    continue
                error = None
                result = []
                calls = []
                qwen.calls.clear()
                start = time.perf_counter()
                try:
                    if args.port == 8080:
                        plan = qwen.decompose(TaskDecompositionRequest(instruction=text))
                        result = [step.kind.value for step in plan.steps]
                    else:
                        with classifier_input(args.blank_hints, args.plain):
                            result = [r.value for r in router.decide(clauses, enforce_policy=False)]
                except Exception as exc:
                    error = str(exc)[:400]
                t = time.perf_counter()-start
                if args.port == 8080:
                    calls = qwen.calls
                    raw = qwen.last_raw_text.get("task_decomposition")
                else:
                    calls = router.calls
                    raw = router.raw
                row = dict(key=key,cycle=cycle,model=name,lang=language,expected=expected,
                           text=text,result=result,ok=result == [expected],seconds=t,
                           rss_kb=memory_kb(args.pid),raw=raw,error=error,calls=calls)
                row["clauses"] = clauses
                if head_sha:
                    row["head_sha256"] = head_sha
                row["labels"] = [x[0] for x in group]
                row["languages"] = [x[1] for x in group]
                if args.port != 8080:
                    row["request"] = router.payload
                    row["blank_hints"] = args.blank_hints
                    row["plain"] = args.plain
                if args.port != 8080 and result:
                    try:
                        protect_actions(clauses, result)
                    except RouteError as exc:
                        row["guard"] = str(exc)
                row["ok"] = row["labels"] == result
                f.write(json.dumps(row, ensure_ascii=False)+"\n")
                f.flush()
                if i%20==0:
                    print(key,round(t,3),result,error,flush=True)
    client.close()


if __name__ == "__main__":
    main()
