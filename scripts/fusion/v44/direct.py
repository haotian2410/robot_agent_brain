"""Original U-Robot wire contract on compact tables, for the C module control only."""
from functools import lru_cache

from jsonschema import Draft202012Validator
from robot_agent_brain.models.qwen_http import QwenHTTPProvider
from robot_agent_brain.models.task_understanding import TaskUnderstandingRequest
from robot_agent_brain.v4.light import normalize
from robot_agent_brain.v4.task_head import TASK_LABELS
from common import BIG,EMB


@lru_cache
def provider(model):
    return QwenHTTPProvider(BIG,model,fusion_router_url=EMB,fusion_router_model='Qwen3-0.6B',live_catalog=False)


def original(row,model):
    r=TaskUnderstandingRequest(instruction=row["text"],route_hint="robot_task",
                               preserve_omissions=True,step_references={})
    r._v4={"arms":row["arms"],"hands":{},"objects":{
        "v"+str(o["id"]):{k:v for k,v in o.items() if k!="id"} for o in row["objects"]}}
    body=provider(model).build_understanding_request(r).payload(model)
    body.update(chat_template_kwargs={"enable_thinking":False},seed=42,stream=False,max_tokens=1024)
    return body


def original_decode(row,data,schema):
    Draft202012Validator(schema).validate(data)
    if data.get("s")!="accepted":raise ValueError("model_abstained")
    if len(data.get("o",()))!=1:raise ValueError("not_a_single_skill")
    from copy import deepcopy
    from robot_agent_brain.models.fusion_roles import _materialize_lengths
    op=deepcopy(data["o"][0])
    if isinstance(op.get("me"),str) or isinstance(((op.get("pt") or {}).get("of") or {}).get("me"),str):
        _materialize_lengths(op,1)
    name=op["op"]
    if name not in TASK_LABELS[:-1] or op.get('dp'):raise ValueError("not_a_single_skill")
    table={"v"+str(o["id"]):o for o in row["objects"]}
    entities={e["id"]:e for e in data["e"]}
    def resolve(ref):
        ent=entities[ref]
        if ent.get("ct",1)!=1 or ent.get("ex"):raise ValueError("not_one_instance")
        if ent.get("view"):return table[ent["view"]]["id"]
        names={x.casefold() for x in [ent["n"],*ent.get("al",[])]}
        ids=[o["id"] for o in row["objects"] if o["name"].casefold() in names and
             (not ent.get("cl") or ent["cl"]==o.get("color"))]
        if len(ids)!=1:raise ValueError("unique_view_not_resolved")
        return ids[0]
    values=dict(s=resolve(op.get("sr") or op.get("t")))
    if "ar" in op:
        values['arm']={"left":"arm1","right":"arm2"}[op["ar"]]
    if "layer" in op:values['layer']=op['layer']
    if name=="PickAndPlace":
        site=op["pt"]
        rel=site.get("rl") or {"container_interior":"inside","support_surface":"on"}[site['ki']]
        values.update(d=resolve(op["ds"]),r={"front_of":"front","left_of":"left","right_of":"right"}.get(rel,rel),m="relation")
        if site.get("of"):
            me=site['of']['me']
            values["distance_m"]=me["vl"]*{"m":1,"cm":.01,"mm":.001}[me["un"]]
    if op.get('me'):
        me=op['me']
        values["distance_m"]=me["vl"]*{"m":1,"cm":.01,"mm":.001}[me["un"]]
    return dict(values,task=name),normalize(values,name,row['objects'],row['arms'],row['text'])
