"""Inspect recorded fusion HTTP bodies, including unsuccessful attempts and retries."""
from collections import Counter,defaultdict
from pathlib import Path
import argparse
import json

def branches(schema):
    return schema.get("anyOf") or schema.get("oneOf") or [schema]

def inspect(row):
    call = row["call"]
    stage = call["stage"]
    if stage == "composite_understanding":
        return "legacy",["mixed U in fusion run"]
    if stage not in ("task_decomposition","decision_router","task_understanding","failure_context","dialogue_follow_up"):
        return stage,[]
    request = row["request"]
    if stage=="decision_router" and call.get("readout_sha256"):
        from robot_agent_brain.models.route_readout import TEMPLATE_SHA, request as encode
        errors=[]
        if request!=encode(call["model"],call["clauses"]) or call["prompt_sha256"]!=TEMPLATE_SHA:
            errors.append("non-verbatim or additional embedding input")
        if call.get("status")=="succeeded" and len(call["clauses"])!=len(call["routes"]):
            errors.append("router output alignment")
        return stage,errors
    messages = request["messages"]
    errors=[]
    if [m.get("role") for m in messages] != ["system","user"]:
        errors.append("unexpected side channel or extra messages")
    if not all(isinstance(m["content"],str) for m in messages):
        return stage,errors+["unexpected non-text evidence"]
    content = json.loads(messages[-1]["content"])
    schema = request["response_format"]["json_schema"]["schema"]
    if stage=="task_decomposition":
        fields=set(content)-{"instruction","confirmed_steps","covered_to","remaining","page_limit","correction"}
        if fields:
            errors.append("unexpected D input fields "+str(sorted(fields)))
        source = content["instruction"]
        if "correction" in content and not (
                isinstance(content["correction"],str) and call.get("retry_index")):
            errors.append("correction outside retry")
        if "covered_to" in content:
            cursor=content["covered_to"]
            if not 0<=cursor<=len(source) or content.get("remaining")!=source[cursor:]:
                errors.append("continuation does not use exact source text")
        end=0
        for index,step in enumerate(content.get("confirmed_steps",[]),1):
            if (set(step)!={"instruction","step","start","end"} or step["step"]!=index or
                not end<=step["start"]<step["end"]<=len(source)
                or source[step["start"]:step["end"]]!=step["instruction"]):
                errors.append("non-verbatim or extra confirmed step evidence")
                break
            end=step["end"]
        if end!=content.get("covered_to",0):
            errors.append("cursor not at last complete step")
        if '"kind"' in json.dumps(schema) or '"route_hint"' in json.dumps(schema):
            errors.append("D emits a category")
    elif stage=="dialogue_follow_up":
        previous=content.get("previous") or {}
        if (set(content)!={"current","previous"} or not isinstance(content["current"],str) or
                set(previous)-{"state","last_instruction","remaining","unresolved_revision","prior_wording","answers",
                               "shared_action_member_count","completed_domain","editable_selection",
                               "relative_placement"}):
            errors.append("unexpected follow-up task context")
        if "completed_domain" in previous and previous["completed_domain"] not in {
                "scene_edit","scene_layout","scene_query","robot_task"}:
            errors.append("invalid action domain")
        if "relative_placement" in previous and (previous.get("completed_domain") != "scene_edit"
                or previous["relative_placement"] not in {"left_of","right_of","front_of","behind"}):
            errors.append("non-symbolic placement memory")
        if "editable_selection" in previous:
            field = previous["editable_selection"]
            if (not isinstance(field,dict) or set(field)!={"role","criterion"}
                    or field["role"] not in previous.get("answers",{})
                    or field["criterion"] not in {"rank","color","region"}):
                errors.append("unexpected selection evidence")
        count=previous.get("shared_action_member_count")
        if count is not None and (type(count) is not int or count < 2):
            errors.append("invalid pending group cardinality")
        def text_only(rec):
            return (isinstance(rec,dict) and isinstance(rec.get("remaining",[]),list)
                    and all(isinstance(t,str) for t in rec.get("remaining",[]))
                    and isinstance(rec.get("answers",{}),dict)
                    and all(isinstance(t,str) for t in rec.get("answers",{}).values()))
        if not text_only(previous) or not all(isinstance(v,str) or
                (text_only(v) and not set(v)-{"remaining","answers"})
                for v in previous.get("prior_wording",[])):
            errors.append("non-text follow-up context")
        if any(set(item)!={"utterance","question"} or not all(isinstance(v,str) for v in item.values())
               for item in previous.get("unresolved_revision",[])):
            errors.append("non-text revision")
    elif stage=="failure_context":
        for field in ("current_scene_context","catalog_revision","asset_catalog","scene","camera","scene_digest"):
            if content.get(field):
                errors.append("truth in recovery: "+field)
        if any(item.get("effects") or item.get("assistant") for item in content.get("history",[])):
            errors.append("scene answer or effect in history")
        if any(set(step)-{"step_id","instruction","status"} for step in content.get("step_ledger",[])):
            errors.append("recovery step contains additional evidence")
        draft=content.get("latest_task_draft",{})
        if set(draft)-{"current_goal","unresolved","corrections","answers"}:
            errors.append("unexpected recovery draft fields")
        if any(not isinstance(answer,str) for answer in draft.get("answers",{}).values()):
            errors.append("non-language recovery answers")
    elif stage=="decision_router":
        items=list(content.values()) if isinstance(content,dict) else content
        if any(set(c)-{"text","verbs","主谓提示","优先参考","原句","候选标签","提示"} for c in items):
            errors.append("router metadata not on language allowlist")
        if "r" in schema.get("properties",{}):
            if list(content)!=[str(i) for i in range(1,len(content)+1)]:
                errors.append("missing or repeated clause number")
            if [item["原句"] for item in items]!=call.get("clauses"):
                errors.append("non-verbatim routing input")
            for n,item in enumerate(items,1):
                labels=item["候选标签"]
                multiple = isinstance(labels,list) and all(t in tuple("QELR") for t in labels)
                single = isinstance(labels,str) and labels in {f"{n}{t}" for t in "QELR"}
                if set(item)!={"原句","候选标签"} or not (multiple or single):
                    errors.append("invalid hint")
        if (request.get("chat_template_kwargs") or {}).get("enable_thinking") is not False:
            errors.append("router reasoning enabled")
    elif stage=="task_understanding":
        routes=set()
        for b in branches(schema):
            props=b["properties"]
            route=(props.get("k") or props.get("turn_kind") or {}).get("const")
            routes.add(route)
        if len(routes)!=1 or None in routes:
            return stage,["U not locked to one domain"]
        stage,=routes
        if stage=="robot_task":
            allowed={"instruction","task_memory"}
            if call.get("retry_index"):
                allowed.update({"previous_output","validation_error","explicit_actors_in_text"})
            if set(content)-allowed or not {"instruction","task_memory"}<=set(content):
                errors.append("unexpected robot fields "+str(sorted(set(content)-allowed)))
            if any(not isinstance(x,str) for x in content.get("task_memory",[])):
                errors.append("robot memory contains structured truth")
            if any(k in request or k in content for k in ("asset_catalog_sha256", "catalog_revision")):
                errors.append("catalog fingerprint in robot HTTP body")
            for marker in ("$LIBRARY_SERVER/","now_joint_positions_rad","sceneDigest",
                           "placement_quaternion_xyzw","data:image/","asset_key\":\"model:"):
                if marker in json.dumps(request,ensure_ascii=False,separators=(",",":")):
                    errors.append("truth in robot request: "+marker)
        elif content.get('route_hint')!=stage:
            errors.append("transport contradicts locked route")
    if stage in ("task_decomposition","decision_router","failure_context","dialogue_follow_up"):
        for marker in ("$LIBRARY_SERVER/","now_joint_positions_rad","sceneDigest","data:image/",
                       "placement_quaternion_xyzw",'asset_key":"model:'):
            if marker in json.dumps(content,ensure_ascii=False,separators=(",",":")):
                errors.append("truth in language fields: "+marker)
    return stage,errors


def audit(root,workload=None):
    summary=defaultdict(Counter)
    issues=[]
    for path in sorted((root/"diagnostics").glob("*/*.json")):
        row=json.loads(path.read_text())
        if workload is not None and str(row.get("task_id")) not in workload:
            continue
        try:
            stage,errors=inspect(row)
        except Exception as exc:
            stage,errors=path.parent.name,["unreadable request: "+str(exc)]
        rec=summary[stage]
        if stage == "robot_task" and row["call"].get("asset_catalog_sha256"):
            rec["provider_catalog_hash_logged"]+=1
        rec['attempts']+=1
        rec['retries']+=int(bool(row["call"].get("retry_index")))
        rec["violations"]+=int(bool(errors))
        if errors:
            issues.append(dict(file=str(path.relative_to(root)),task=row.get("task_id"),errors=errors))
    return {"counts":dict(summary),"issues":issues}

if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('root',type=Path)
    cli.add_argument('--label',default='all')
    cli.add_argument('--suites',nargs='+')
    args=cli.parse_args()
    workloads=None
    if args.suites:
        workloads={str(row['task']) for key in args.suites for row in json.loads(
            (args.root/'audit'/(key+'_evidence.json')).read_text()) if row.get('task') is not None}
    data=audit(args.root,workloads)
    out=args.root/'audit'/('domains-'+args.label+'.json')
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(data,ensure_ascii=False,indent=2))
    for k,val in data["counts"].items():print(k,dict(val))
    if data["issues"]:
        print(data["issues"][0])
        raise SystemExit(1)
