"""Replay language-only goal continuity through the service memory hooks.

The previous user turn's fixture supplies only a disposition (e.g. unresolved).
No fixture action, image, object list, expected ID or requested movement is sent
to a model. Does not measure scene grounding or robot execution.
"""
import argparse
import json
import re
import time
from pathlib import Path
from types import SimpleNamespace as State

import httpx

from robot_agent_brain.models.qwen_http import QwenHTTPProvider
from robot_agent_brain.session.conversation_memory import ConversationMemory
from robot_agent_brain.web.service import AgentService


def scenario(case, provider, out):
    ident = case["id"]
    folder = out / "cases" / ident
    folder.mkdir(parents=True, exist_ok=True)
    s = State(conversation_memory=ConversationMemory(), scene=None, sync_state="synchronized",
              pipeline=State(asset_catalog=None),
              pending_execution_request=None, pending_step_ledger=[], last_recovery_evidence=None)
    app = State(provider=provider, get_session=lambda _: s, _save_session=lambda _: None,
                store=State(directory=lambda _: folder))
    agent = State(app=app, config=State(conversation_recovery_enabled=True,
        conversation_recovery_max_input_chars=20000, conversation_recovery_max_failed_user_turns=5), progress={})
    records = []
    for n, (text, expected, *_) in enumerate(case["turns"], 1):
        req = State(command=text, language="zh" if re.search("[\u3400-\u9fff]", text) else "en",
                    sessionID=ident, clientRequestID=f"{ident}-{n}")
        s.fusion_context = {"predictions":[]}
        provider.fusion_task_id = req.clientRequestID
        provider.calls.clear()
        t = time.perf_counter()
        error = None
        try:
            reply = AgentService._maybe_recover(agent, s, req)
        except Exception as exc:
            reply, error = {}, str(exc)
        if isinstance(reply, str):
            req.command = reply
            # Only provide the *historical disposition* after the reply was
            # captured, to drive the next transition. No plan is fabricated.
            ambiguous = any(word in expected for word in ("needs_clarification","target_not_visible","unsupported"))
            result = ({"outcome":"clarification_required","error":{"code":"grounding_ambiguous"},
                       "clarification_question":"请进一步说明对象或目标。"} if ambiguous
                      else {"outcome":"plan_ready"})
        else:
            result = reply or {"outcome":"failed","error":{"code":"provider_call_failed"}}
        decision = s.fusion_context.get("intent","new_task")
        meta = AgentService._record_conversation_turn(agent, req, n, result, None, False, raw_user_command=text)
        if not meta:
            raise RuntimeError(agent.progress)
        after = s.conversation_memory.goals
        record = dict(index=n, user=text, original_expected=expected, intent=decision,
            effective=reply if isinstance(reply,str) else None, language_reply=result.get("reply"),
            error=error or (None if isinstance(reply,str) else result.get("error")),
            goal_id=after.goal_id, current_goal=after.current_goal, lifecycle=after.lifecycle,
            queued=list(after.queued_goals), calls=list(provider.calls),
            seconds=time.perf_counter()-t)
        records.append(record)
        # Exercise the serialized projection at *every* turn.
        s.conversation_memory = ConversationMemory.model_validate_json(s.conversation_memory.model_dump_json())
    return dict(case=ident, turns=records)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("out",type=Path)
    p.add_argument("--only",default="")
    args = p.parse_args()
    args.out.mkdir(parents=True,exist_ok=True)
    history = args.out / "prompts.jsonl"
    tests = json.loads(args.source.read_text())
    with httpx.Client(trust_env=False, timeout=180) as http:
        url="http://127.0.0.1:8080/v1"
        name=http.get(url+"/models").json()["data"][0]["id"]
        provider = QwenHTTPProvider(url,name,client=http,planner_max_completion_tokens=4096,
              fusion_evidence_dir=args.out/"diagnostics",fusion_router_url="http://127.0.0.1:8101/v1")
        applicable = []
        skipped = {}
        for case in tests:
            callbacks = [turn[0] for turn in case["turns"] if turn[0].startswith("@")]
            if callbacks:
                skipped[case["id"]]={"callbacks":callbacks,"reason":"Real-only pending submission/control review"}
            elif not args.only or re.search(args.only,case["id"]):
                applicable.append(case)
        (args.out/"scope.json").write_text(json.dumps(dict(total=len(tests), pending=skipped,
                    language_goals=[c["id"] for c in applicable]),ensure_ascii=False,indent=2))
        completed={json.loads(x)["case"] for x in history.read_text().splitlines()} if history.exists() else set()
        with history.open("a") as target:
            for i,case in enumerate(applicable):
                if case["id"] in completed:
                    continue
                record=scenario(case, provider, args.out)
                target.write(json.dumps(record,ensure_ascii=False)+"\n")
                target.flush()
                print(i+1, record["case"],len(record["turns"]),round(sum(r["seconds"] for r in record["turns"]),2),flush=True)


if __name__=="__main__":
    main()
