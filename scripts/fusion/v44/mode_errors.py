"""Separate mode misclassification, residual description, and missing replay input."""
from collections import Counter
import json
from common import R,save,read,input_rows,sha
from raw_slots import unpack_raw
from experiment import folder,load_row
from description44 import DEST
from module_report import table,save_doc

def flux(path,version,typed=False):
    out=Counter()
    for i,r in enumerate(input_rows('test')):
        expected=(r.get('expected')or{}).get('m')
        if not expected:continue
        f=f"{i:03}.json.gz"
        base=DEST/f"typed/test-{path}-{version}" if typed else folder("test",path,version)
        row=load_row(base/f)
        assert sha(r)==row['case_sha']
        raw,ok=unpack_raw(row,version)
        observed=raw.get('m')
        assert observed in ('visual','relation',None)
        name=expected+'_'+(observed or 'missing')
        out[name]+=1
        if observed=='relation':
            if json.loads(row['raw'])['placement'].get('description'):
                out[name+'_text']+=1
    assert sum(out['relation_'+k]for k in ('visual','relation','missing'))==80
    assert sum(out['visual_'+k]for k in ('visual','relation','missing'))==30
    return out

def frames(names,complete):
    events=[]
    for p in names:
        group=R/'full_scene'/p
        for fname in sorted(group.glob('???-?.json.gz')):
            row=load_row(fname)
            for i,t in enumerate(row['turns'],1):
                error=t['result'].get('error')or{}
                if (error.get('details')or{}).get('gateway_error_code')!='replay_has_no_live_frame':continue
                param=[u for u in t['calls'] if u['stage']=='task_parameters']
                frame=dict(path=p,trial=row['trial'],no=row['no'],turn=i,text=t['text'],kind=error.get('code'),
                           evidence=str(fname.relative_to(R)),outcome=(t['result'].get('metrics',{}).get('direct_router')or{}).get('outcome'))
                if param:
                    trace=group/'trace/task_parameters'/(param[-1]['request_id']+'.json')
                    rsp=read(trace)['response']
                    item=json.loads(rsp) if isinstance(rsp,str) else rsp
                    frame.update(prompt=str(trace.relative_to(R)),proposal=item)
                events.append(frame)
    if complete:save(DEST/'missing-frame.json',events)
    return events

def analyze():
    rows=[];data={}
    for p,v in [('D','P6'),('E','P6'),('F','P7'),('F','P6'),('G','P6'),('G','P7'),('H','P7'),('I','P7')]:
        key=p+' '+v
        old=flux(p,v)
        new=flux(p,v,True)
        data[key]=dict(primary=old,constrained=new)
        for label,m in [('原始',old),('条件约束',new)]:
            rows.append([key,label,m['relation_relation'],m['relation_relation_text'],m['relation_visual'],m['relation_missing'],
                    m['visual_visual'],m['visual_relation'],m['visual_missing']])
        assert new['relation_relation_text']==new['visual_relation_text']==0
    save(DEST/'mode_errors.json',data)
    all_events=frames('ABCDEFGHI',True)
    events=[t for t in all_events if t['trial']==1]
    def event(z):
        u=z.get('proposal',{});pl=u.get('placement',{})
        return [z['path'],z['no'],z['text'],pl.get('mode','—'),pl.get('relation','—'),pl.get('description')or'—',
                '[记录](../../'+z.get('prompt',z['evidence'])+')']
    save_doc(DEST/'modes.md',[
        '# 放置模式与描述字段分开检查',
        '同一个模型可能犯两种不同的错。普通模式带多余描述会被字段校验拦下。把普通任务判成视觉模式会走相机路径，此时描述是必要参数。清空描述无法改变已经选定的模式。',
        '## 用 110 条抓放任务核对模型原始选择',
        '只看模型的首份 JSON，尚未检查物体编号、方向、JEV、证据和权限。固定技能的链路获得正确任务类型，直选按它自己的判断。未给出模式包括回退和未输出抓放任务。',
        table('链路|条件|普通判普通 / 80|其中有描述|普通误判视觉|普通无模式|视觉判视觉 / 30|视觉误判普通|视觉无模式',rows),
        '普通的三个去向之和为 80，视觉的三个去向之和为 30。出现视觉描述与需要视觉定位是两个不同指标。模式对了还要校验放置层号、方向与目标。',
        '## 完整场景何时索取了画面',
        f"九条链路的首测里有 {len(events)} 轮要求回放器提供未归档的同帧画面。下表保留网关原始失败并另列上一步模型输出。这里没有调用生产网关。缺图以失败保留，不能推断如果有图就能选对点。",
        table('链路|组号|用户输入|模式|关系|描述内容|证据',[event(t)for t in events]),
        '[包含复测的逐条诊断](missing-frame.json) · [模式统计](mode_errors.json)'])
    return events
if __name__=='__main__':
    print('capture requests without RGB',len(analyze()))

