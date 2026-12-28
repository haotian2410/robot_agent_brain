"""Read-only comparison of the frozen single-instance task module calls."""
from collections import Counter
from pathlib import Path
import json
from common import R, input_rows, save,read,sha
from experiment import load_row,decode_response,grade
root=R/'semantic_slots'
labels={'F':'Qwen3.5-4B + JEV','G':'Qwen3.5-9B + JEV','I':'Gemma 4 E4B + JEV','H':'Gemma 4 E4B 直选','D':'27B + JEV','E':'27B 直选'}
def gather():
    rows=[]
    for split,folder in [('test','parameter_benchmark'),('blind','blind_test')]:
        cases=input_rows(split)
        assert sha(cases)==read(R/'inputs/freeze.json')[split]
        for p,label in labels.items():
            v0=read(R/f'model_comparison/{p}.json')['best']
            for v in dict.fromkeys([v0,'P2','P6','P7'] if split=='test' else [v0]):
                rec=read(R/f'{folder}/{p}-{v}/scored.json')
                for d in rec:
                    if not d['is_simple'] or d['task']!='PickAndPlace':continue
                    f=R/d['evidence']
                    a=load_row(f);c=cases[a['idx']]
                    assert sha(c)==a['case_sha']
                    try:b=json.loads(a['raw'])
                    except Exception:b=a.get('raw')
                    reason='通过' if d['correct'] else ('填错 '+', '.join(d['oracle_wrong']) if d['proposed'] else a.get('reason') or d['raw_status'])
                    trial=None
                    if reason=='relation_residual':
                        alt=json.loads(a['raw'])
                        alt['placement']['description']=None
                        try:
                            values,plan=decode_response(c,p,v,a['body'],json.dumps(alt))
                            trial=', '.join(grade(c,values)) or '通过'
                        except ValueError as ex:trial=str(ex)
                    rows.append(dict(split=split,p=p,model=label,v=v,chosen=v0==v,i=d['idx'],text=c['text'],expected=c['expected'],objects=c['objects'],raw=b,
                      status=reason,alternate=trial,path=d['evidence'],gate=d['gate'],actual='快速命中' if d['hit'] else '错受理' if d['accepted'] else '填参回退' if d['inference'] else '首轮拦截'))
    return rows
def main():
    rows=gather()
    assert len(rows)==110*18+19*6
    data=json.dumps(rows,ensure_ascii=False,separators=(',',':')).replace('<','\\u003c')
    save(root/'pick_and_place.json',rows)
    (root/'pick_and_place.html').write_text('''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>单物体抓放 · 参数核查</title><style>
body{font:15px/1.65 system-ui,sans-serif;background:#f2f6f9;color:#153247;margin:24px auto;width:min(1320px,96%)}h1{font-size:26px;margin:6px 0}small{color:#346681;font-weight:600}section{background:white;border-radius:12px;padding:18px;margin-top:16px}select,input{padding:9px;border:1px solid #b7cad4;border-radius:7px;margin:4px;font-size:14px;background:white}strong{color:#006860}table{width:100%;border-collapse:collapse;text-align:left}td,th{padding:10px;border-bottom:1px solid #e2ebf1;vertical-align:top;overflow-wrap:anywhere}th{background:#e6eff4;position:sticky;top:0}summary{cursor:pointer;color:#075889}pre{white-space:pre-wrap;font:13px/1.45 monospace;max-width:550px;overflow-wrap:anywhere}.bad{color:#ac3b19}.ok{color:#007865}#stat{font-weight:bold;margin:12px 4px}p{margin:5px 0}td:first-child{width:7em}td:nth-child(2){width:38%}</style>
<small>BRAIN  /  V4.4　 模块测试</small><h1>PickAndPlace 单物体抓放</h1>
<p>共 110 条单臂模块题，另有 19 条历史盲测抓放。只看预期能单次完成的抓放。点击指令查看输入对象、原始响应、逐项核验和证据文件。</p>
<section><select id="data"><option value="test">独立模块集</option><option value="blind">历史盲测</option></select>
<select id="model"></select><select id="v"><option value="">开发集选定版本</option><option>P2</option><option>P6</option><option>P7</option></select>
<select id="kind"><option value="">所有结果</option><option>参数未通过</option><option>错受理</option><option>首轮拦截</option><option>快速命中</option></select><input type="search" id="q" placeholder="指令或错误码"><div id="stat"></div>
<p>填参核验按已指定正确 Task 评分，直选路径自行选 Task。快速路径列再计入首轮分类结果。首轮拦截时，左侧填参仅为隔离对照。未调用控制端。</p>
<p>预期字段中 s 是源物，d 是目标，r 是关系，m 是放置模式，distance_m 的单位为米。单臂 left 对应 arm1。盲测仅保留开发集选定版本。</p></section>
<section><table><thead><tr><th>路径 / 索引</th><th>用户指令与证据</th><th>独立填参核验</th><th>快速路径</th></tr></thead><tbody id="body"></tbody></table></section>
<script>
const records='''+data+''';
const get=id=>document.getElementById(id);
const el=(e,t,z)=>{let n=document.createElement(t);n.textContent=z||'';e.append(n);return n};
for(const [k,m] of new Map(records.map(r=>[r.p,r.model])))el(get("model"),'option',k+' · '+m).value=k;
get("model").value="G";
function render(){
const mode=get('data').value,version=get('v'),typ=get('kind').value,search=get('q').value.trim().toLowerCase();
version.disabled=mode==='blind';if(version.disabled)version.value='';
let all=records.filter(r=>r.split===mode && r.p===get('model').value && (version.value?r.v===version.value:r.chosen));
let sel=all.filter(r=>(!typ||(typ==='参数未通过'?r.status!=='通过':r.actual===typ))&&(r.text+' '+r.status).toLowerCase().includes(search));
get('stat').textContent='全部 '+all.length+' 条　填参完全正确 '+all.filter(r=>r.status==='通过').length+'　快速命中 '+all.filter(r=>r.actual==='快速命中').length+'　错受理 '+all.filter(r=>r.actual==='错受理').length+'　当前筛选 '+sel.length+' 条';
let box=get('body');box.replaceChildren();
for(const r of sel){
 let tr=el(box,'tr');el(tr,'td',r.p+' '+r.v+' / '+r.i);
 let detail=el(el(tr,'td'),'details');el(detail,'summary',r.text);
 const add=(k,v)=>{el(detail,'strong',k);el(detail,'pre',typeof v==='string'?v:JSON.stringify(v,null,2))};
 add('本轮对象表',r.objects);add('预期',r.expected);add('原始输出',r.raw);if(r.alternate)add('诊断复核，仅将 description 置空，不修改原成绩',r.alternate);
 add('证据路径，相对实验根目录',r.path);
 el(tr,'td',r.status).className=r.status==='通过'?'ok':'bad';el(tr,'td',r.actual).className=r.actual==='错受理'?'bad':'';
}}
for(const x of document.querySelectorAll('select,input'))x.addEventListener('input',render);render();
</script></html>''')
    print(len(rows),Counter(x['alternate'] for x in rows if x['split']=='test' and x['p']=='F' and x['v']=='P7' and x['alternate']))
if __name__=='__main__':main()
