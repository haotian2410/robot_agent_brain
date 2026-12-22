"""Render U on each registered preset. Only template/tokenizer RPCs, no model execution."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import httpx

from robot_agent_brain.application import BrainApplication
from robot_agent_brain.batch_service import ServiceBatchRunner
from robot_agent_brain.config import BrainConfig
from robot_agent_brain.contracts.scene import parse_scene_document
from robot_agent_brain.models.qwen_http import QwenHTTPProvider
from robot_agent_brain.session.dialogue_state import DialogueState

ROOT=Path(__file__).resolve().parents[2]
PROBES={"scene_edit":"把杯子改成黄色", "scene_query":"这里有几个杯子？",
        "scene_layout":"把现有的杯子排成一排", "robot_task":"把杯子放到盘子上"}


class Captured(Exception):
    pass


class CaptureProvider(QwenHTTPProvider):
    def understand_turn(self, request):
        self.last_stage = self.build_understanding_request(request)
        raise Captured


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("run",type=Path)
    p.add_argument("--out",default="domain-check")
    p.add_argument("--context-mode", choices=("v2","v3"),default="v2")
    args=p.parse_args()
    unified = args.context_mode == "v3"
    dest=args.run/args.out
    dest.mkdir(parents=True,exist_ok=True)
    config=BrainConfig.load(ROOT/"config/webeditor_ols_latest.json")
    q=CaptureProvider(config.base_url,config.model,live_catalog=True,
        planner_max_completion_tokens=config.planner_max_completion_tokens,
        fusion_router_url="http://127.0.0.1:8101/v1",understanding_wire_format="compact_v1",
        atomic_skill_prompt_path=config.control_skill_prompt_path())
    app=BrainApplication(config.model_copy(update={"output_dir":dest/"tasks","execution_enabled":False,
                                                 "context_mode": args.context_mode}),
                         provider=q, platform_factory=lambda *a,**kw:None)
    identities=set()
    results=[]
    with httpx.Client(base_url="http://127.0.0.1:8080",trust_env=False,timeout=45) as llm:
        def token_count(messages):
            templ=llm.post("/apply-template",json={"messages":messages,
                "chat_template_kwargs":{"enable_thinking":False}})
            if templ.status_code!=200:
                raise RuntimeError("apply-template unavailable")
            tokens=llm.post("/tokenize",json={"content":templ.json()["prompt"],"add_special":False,
                                      "parse_special":True}).raise_for_status().json()["tokens"]
            return len(tokens)
        for file in sorted((args.run/"inputs/presets").glob("*.json")):
            scene=parse_scene_document(ServiceBatchRunner._web_document(json.loads(file.read_text()))).view
            row={"preset":file.stem,"object_count":len(scene.objects)}
            for kind,command in PROBES.items():
                def render(dialogue=None):
                    try:
                        app.pipeline.understand_turn(command, scene=scene, step_kind=kind,
                            dialogue=dialogue, resolved_roles={} if unified else None)
                    except Captured:
                        return q.last_stage
                    raise ValueError(f"no U for {kind}")
                req = render()
                content=json.loads(req.content)
                messages=[{"role":"system","content":req.prompt},{"role":"user","content":req.content}]
                encoded=json.dumps({"messages":messages,"schema":req.schema},sort_keys=True,
                                   separators=(",",":"),ensure_ascii=False).encode()
                ident=hashlib.sha256(encoded).hexdigest()
                if unified:
                    assert b'"task_memory"' not in encoded
                    assert "历史句子仅用于" not in req.prompt
                    assert not any(token in req.prompt for token in (
                        "[[context_scope]]", "[[robot_context]]", "[[pour_roles]]",
                    ))
                    for phrase in ("先把另一个装置装盘 MEMORY_SENTINEL_A", "Pick an unrelated object MEMORY_SENTINEL_B"):
                        other=render(DialogueState(accepted_utterances=[phrase]))
                        assert (req.prompt,req.content,req.schema) == (other.prompt,other.content,other.schema), (kind,file)
                    assert b"MEMORY_SENTINEL" not in encoded
                if kind=="robot_task":
                    assert content==({"instruction":command,"step_references":{}} if unified else
                                     {"instruction":command,"task_memory":[]}),content.keys()
                    identities.add(ident)
                (dest/(file.stem+"-"+kind+".json")).write_bytes(encoded)
                row[kind]={"tokens":token_count(messages),"sha256":ident,"input_keys":list(content),
                           "history_pairs_checked": 2 if unified else 0}
            print(file.stem,row["object_count"],{k:v["tokens"] for k,v in row.items() if isinstance(v,dict)},flush=True)
            results.append(row)
    (dest/"summary.json").write_text(json.dumps(results,ensure_ascii=False,indent=2))
    assert len(identities)==1 and len(results)==11


if __name__=="__main__":
    main()
