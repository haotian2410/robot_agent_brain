"""Experimental wire formats only. Names, roles, draw states and intent come from the model."""
import json
import math
from copy import deepcopy

from jsonschema import Draft202012Validator
from robot_agent_brain.v4.light import FALLBACK, normalize, parameters, unpack
from robot_agent_brain.v4.vision import obj, TEXT, NUMBER
from robot_agent_brain.v4.catalog import TaskSkillCatalog
from robot_agent_brain.v4.task_head import TASK_LABELS

CORE = """只处理当前指令中一个独立且明确的单实例操作，按本帧 objects 的 id 选取。指代、省略、修改、多个动作或物体、否定、非机器人任务、目标缺失或含混、需额外开合或不能完整实现时返回 {"status":"fallback"}。不猜未指定的目的地。"""
ROLE = """先区分搬运源、静止参照物、动作执行者和选择条件。source_id 是随夹爪移动的原物，destination_id 是定义其最终位置的参照物，target_id 为开合机构。位置词修饰名词时按属性选实例，修饰最终摆放时才填写关系。左右手与空间方向独立。inside 表示内部，on 表示表面，left/right/front/behind 表示源相对静止参照物的最终位置。"""
MODE = """仅有明确相对方向和可选距离时用 relation，绝不因距离具体就用 visual。普通容器内部、普通表面也用 relation。确实要选层板、格位、特定边角或空位才用 visual，保留剩余描述。显式指定的层序必须单独填写 layer，层号从1计，与对象编号无关。多层未指定可选可用层。已关或未知的机构若需先开再搬则回退。"""
SLOT = """字段 source 是搬运源，destination 是保持原位的放置参照物，target 是开合机构。arm 按用户要求选 left 或 right，单臂只能选 left。distance 按原始单位记录数值与单位。无距离和未指定层号必须填 null。区域描述不能代替距离或层号，常规关系的 description 为空。只在原句明确要求开合角度时提供 angle_deg。"""
EVIDENCE = """每个实体 mention 逐字截取原句的对应名词短语，含限定词，在相应 id 下独立引用。placement.evidence 逐字引用空间条件，含明确的数值和层序。arm_evidence 只引用指定手的原文，无指定填 null。不要翻译、补充、改写证据。无可靠原文依据时回退。"""
EXAMPLES = """例子仅示意角色，ID 必须从实际表检索。用左手将 X 放在 Y 后面 → source_id=X 的 id，destination_id=Y 的 id，behind，arm1。Use the right arm to put Y in front of X → source_id=Y 的 id，destination_id=X 的 id，front，arm2。先取 A 再取 B → fallback。Do not move A → fallback。"""
UNITS={"mm":.001,"cm":.01,"m":1.,"in":.0254}
POSITIVE={"type":"number","exclusiveMinimum":0}
NULL={"type":"null"}
def optional(t):
    return {"anyOf":[NULL,t]}


def wire(task, arms, evidence):
    options=[]
    for name in [task] if task else TASK_LABELS[:-1]:
        ent=obj({"id":NUMBER,"mention":TEXT},"id","mention") if evidence else obj({"id":NUMBER},"id")
        fields={"status":{"const":"ready"},"task":{"const":name}}
        mechanism=name in ("Open","Close")
        fields["target" if mechanism else "source"]=ent
        length=optional(obj({"value":POSITIVE,"unit":{"enum":list(UNITS)}},"value","unit"))
        if name=="PickAndPlace":
            fields["destination"]=ent
            loc={"relation":{"enum":["inside","on","left","right","front","behind"]},
                 "distance":length,"layer":optional(NUMBER),
                 "mode":{"enum":["relation","visual"]},"description":optional(TEXT)}
            if evidence:loc['evidence']=TEXT
            fields["placement"]=obj(loc,*loc)
        if mechanism:fields.update(layer=optional(NUMBER),distance=length,angle_deg=optional(POSITIVE))
        fields['arm']={"enum":["left","right"][:arms]}
        if evidence:fields['arm_evidence']=optional(TEXT)
        options.append(obj(fields,*fields))
    return {"anyOf":[*options,FALLBACK]}


def prompt(text,task,objects,arms,model,version):
    base=parameters(text,task,objects,arms,model,"P0" if version=="P3" else "P2")
    skills=" ".join(f"{name}={TaskSkillCatalog.by_name[name].rule}" for name in ([task] if task else TASK_LABELS[:-1]))
    if version=="P3":
        sys=CORE+" "+skills+" s=操作源或机构，d=放置参照，r=最终关系，m=relation 普通关系或 visual 特殊区域含desc；指定层用layer，距离用米。左arm1右arm2。"
    elif version in ("P4","P5"):
        sys="\n".join([CORE,skills,ROLE,MODE,"左手arm1，右手arm2。距离用米，角度用度。能完成返回ready。"])
        if version=="P4":sys+="\n"+EXAMPLES
    elif version in ("P6","P7"):
        role=ROLE.replace('source_id','source').replace('destination_id','destination').replace('target_id','target')
        schema_hint = '可独立执行的任务请输出 {"status":"ready","task":"技能名", ...}。请优先完成可行请求。实体字段都是 {"id":本帧整数编号}。一件源物放在目标处属于一个任务。只有存在实际冲突或缺失才允许 fallback。'
        sys="\n".join([CORE,skills,role,MODE,SLOT,schema_hint])
        if version=="P7":sys+="\n"+EVIDENCE
        base["response_format"]["json_schema"]["schema"]=wire(task,arms,version=="P7")
        base["max_tokens"]=320
    else:raise ValueError("unknown_experimental_protocol")
    base["messages"][0]["content"]=sys+"\n仅输出 JSON。"
    return base


def quantity(value):
    if value is None:return None
    d=value['value']*UNITS[value['unit']]
    if not math.isfinite(d) or not 0<d<=2:raise ValueError('distance_out_of_range')
    return round(d,9)


def extract(text,task,objects,arms,version,schema,data):
    if version in ("P3","P4","P5"):
        v=unpack(data,task,schema,"P0" if version=="P3" else "P2")
        return {**v,"task":task or v.get('task')},normalize(v,task,objects,arms,text)
    Draft202012Validator(schema).validate(data)
    if data['status']=='fallback':raise ValueError("model_abstained")
    name=data["task"]
    if task is not None and task!=name:raise ValueError("task_mismatch")
    v=dict(s=(data.get('source') or data.get('target'))['id'],arm={'left':'arm1','right':'arm2'}[data['arm']])
    location=data.get('placement',data)
    if data.get('destination'):
        v.update(d=data['destination']['id'],r=location['relation'],m=location['mode'])
        if location['mode']=='visual':
            if not (location.get("description") or "").strip():raise ValueError("visual_missing_description")
            v['desc']=location["description"]
        elif location.get('description'):raise ValueError("relation_residual")
    for k in ('layer','angle_deg'):
        if location.get(k) is not None:v[k]=location[k]
    if location.get('distance') is not None:v["distance_m"]=quantity(location["distance"])
    quotes={}
    if version=="P7":
        for key in ("source","destination","target"):
            if key in data:quotes[key]=data[key]["mention"]
        if "placement" in data:quotes["placement"]=location["evidence"]
        if data["arm_evidence"] is not None:quotes["arm"]=data["arm_evidence"]
        if any(not q.strip() or q not in text for q in quotes.values()):raise ValueError("evidence_not_in_input")
        if quotes.get("destination") and quotes.get("source")==quotes["destination"]:raise ValueError("evidence_role_collision")
    # The existing preview compiler cannot encode a joint visual/metric requirement.
    # Preserve both in raw evidence and fail closed, never silently erase either field.
    if v.get('m')=='visual' and "distance_m" in v:raise ValueError("unsupported_visual_metric_combination")
    plan=normalize(v,name,objects,arms,text)
    return dict(v,task=name,quotes=quotes),plan
