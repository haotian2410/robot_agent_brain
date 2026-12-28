"""Independent, read-only joins for the end-to-end gates and regression ledger."""
from collections import Counter,defaultdict
from pathlib import Path
from statistics import mean
from xml.etree import ElementTree
import hashlib,sys,os
from common import R, read,save,sha,input_rows,ROOT
from experiment import load_row
from metrics44 import ratio,dist,LABELS
from robot_agent_brain.web.protocol import digest
from blind import canon

def xml(name):
    root=ElementTree.parse(R/f'regression/{name}.xml')
    tests={}
    for node in root.iter('testcase'):
        key=node.get('classname')+'.'+node.get('name')
        if key in tests:raise ValueError(key)
        tests[key]=next((typ for typ in ('failure','error','skipped') if node.find(typ) is not None),'passed')
    return tests

def summarize_tests():
    a=xml('baseline');b=xml('final');h=xml('harness')
    def bad(d):return {k for k,v in d.items() if v in ('failure','error')}
    new=sorted(bad(b)-bad(a));missing=sorted(a.keys()-b.keys())
    skip=sorted(k for k in set(a)&set(b) if a[k]=='passed' and b[k]=='skipped')
    return dict(baseline=Counter(a.values()),final=Counter(b.values()),harness=Counter(h.values()),
        new=new,missing=missing,newly_skipped=skip,fixed=sorted(bad(a)-bad(b)),added=sorted(b.keys()-a.keys()))

def web(p):
    group=R/f"regression/browser/{p}"
    rows=read(group/'results.json')
    assert len(rows)==354
    labels=read(R/'inputs/browser_cases.json')
    assert sha(labels)==read(R/'inputs/browser_cases.freeze.json')['hash']
    expected={(name,case['row'],i):t for name,arr in labels.items() for case in arr for i,t in enumerate(case['raw']['instructions'],1)}
    ids=set()
    for t in rows:
        key=(t['suite'],t['row'],t['turn'])
        assert key not in ids and expected[key]==t['text']
        ids.add(key)
        src=R/t['evidence']
        plan=read(src/'task_result.json')
        assert not plan.get('executed') and not plan.get('execution')
        assert digest(read(src/'scene.json'))==read(src/'scene_identity.json')['sceneDigest']
        if t['sync']:
            screen=R/f"screenshots/{p}/{t['suite']}/{t['row']:03}-{t['turn']}.png"
            assert screen.samefile(src/'screenshot.png') and hashlib.sha256(screen.read_bytes()).hexdigest()==t['image_sha']
    assert expected.keys()==ids
    def stats(z):
        bygroup=defaultdict(list)
        for r in z:bygroup[(r["suite"],r["row"])].append(r)
        q={key:[(e['ok'],e['sync']) for e in rr] for key,rr in bygroup.items()}
        return dict(n=len(z),groups=len(q),passed=sum(r['ok'] for r in z),synced=sum(r['sync'] for r in z),
            both=sum(r['ok'] and r['sync'] for r in z),groups_synced=sum(all(b for a,b in rr) for rr in q.values()),
            groups_ok=sum(all(a for a,b in rr) for rr in q.values()),groups_both=sum(all(a and b for a,b in rr)for rr in q.values()),
            failed=[list(k) for k,rr in q.items() if not all(a and b for a,b in rr)],
            errors=Counter(r['code'] for r in z if r['code']),scopes=Counter(r["scope"] for r in z),outcomes=Counter(r['outcome'] for r in z),
            no_score=[r['evidence'] for r in z if r["unexpected_robot_plan"] is None],
            unexpected=[r['evidence'] for r in z if r['unexpected_robot_plan']],unsynced=[r['evidence'] for r in z if not r['sync']],
            latency=dist(r['seconds'] for r in z),fast=Counter(r['fast'] or 'none' for r in z))
    d={'all':stats(rows)}
    for name in labels:d[name]=stats([x for x in rows if x['suite']==name])
    save(group/'analysis.json',d)
    return d

def aligned(p):
    cases=input_rows("aligned")
    assert sha(cases)==read(R/'inputs/aligned.freeze.json')['digest']
    result={};matched=Counter()
    for mode in ('sim_truth','sim_vision','real'):
        folder=R/f"regression/modes/{p}/{mode}"
        rows=read(folder/'scores.json')
        assert len(rows)==len(cases)==30
        failed=[];det=[];computed=[];stage=Counter()
        for t,c in zip(rows,cases,strict=True):
            assert t["case_sha"]==sha(c) and t['path']==p and t['mode']==mode
            if t['correct']:matched[c["no"]]+=1
            else:failed.append(c["no"])
            stage.update(t['stages'])
            if mode!='sim_truth':
                assert not {'decision_router','context_decomposition','task_decomposition','direct_router','fusion_router','route_classification'}&set(t['stages'])
                source=R/t["evidence"]
                assert not (source/'commands.json').exists()
                assert hashlib.sha256((source/'original.rgb').read_bytes()).hexdigest()==c['inputs'][mode]['hash']
                if (source/'manifest.json').exists():
                    u=read(source/'manifest.json')
                    assert u['image_sha256']==c['inputs'][mode]['hash'] and not u['executed'] and not u['dispatchable']
                if any(k.startswith("detection_") for k in t['error']):det.append(t["no"])
                else:computed.append(t)
            else:
                raw=load_row(R/t['evidence'])['turns'][0]
                assert not raw['result'].get("executed") and raw['duplicate_reused']
        result[mode]=dict(n=len(rows),passed=sum(t['correct'] for t in rows),failed=failed,errors=Counter(e for t in rows for e in t['error']),
            stage=stage,latency=dist(t['seconds']for t in rows),fast=sum(bool(t.get('fast'))for t in rows),
            observations=len(set(c["inputs"][mode]["hash"]for c in cases)),detection_issues=det,
            after_detection=len(computed),after_detection_passed=sum(t["correct"] for t in computed))
    result["all_three"]=sum(v==3 for v in matched.values())
    save(R/f"regression/modes/{p}/analysis.json",result)
    return result

def visual():
    rows=read(R/'visual_placement/scores.json')
    cases=input_rows("points")
    assert sha(cases)==read(R/'inputs/points.freeze.json')['hash']
    d={}
    for g in ['single','multi']:
        part=[r for r in rows if r['kind']==g]
        assert len(part)==30
        for t,c in zip(part,cases[g],strict=True):
            assert t['case_sha']==sha(c)
            fp=R/t['evidence']
            assert not (fp/'commands.json').exists()
            if t["ok"]:
                result=read(fp/'manifest.json')
                assert not result['executed'] and not result['dispatchable']
                assert c['image_sha256']==result['image_sha256'] and t['observation_id']==result['observation_id']
        win=[r for r in part if cases[g][r['no']-1].get('window')]
        d[g]=dict(n=30,passed=sum(r['ok']for r in part),failed=[r['no']for r in part if not r['ok']],
            frames=len({c['image_sha256']for c in cases[g]}),windows=len(win),tested=sum(t['window_ok'] is not None for t in win),
            inside=sum(r['window_ok'] is True for r in win),outside=[r['no'] for r in win if r['window_ok'] is False],
            corrections=sum(t["calls"]>1 for t in part),calls=sum(t['calls'] for t in part),latency=dist(r['seconds']for r in part),
            points=sum(len(r['points']) for r in part),kinds=Counter(c['table'][0].get('support','other') for c in cases[g]))
    d['frames']=len({c["image_sha256"] for group in cases.values() for c in group})
    save(R/'visual_placement/analysis.json',d)
    return d

def loops():
    result={}
    qs=read(R/'inputs/query_criteria.json')
    assert sha(qs['cases'])==qs['sha']
    for p in 'ABCDEFGHI':
        rows=read(R/f'full_scene/{p}/turns.json')
        keys={(r['no'],r['trial'],r['turn']) for r in rows}
        assert len(keys)==len(rows)==258
        assert sum(r['trial']==1 for r in rows)==220
        assert sum(r['no']==5 for r in rows)==3
        assert all('task_parameters' not in r['stages'] for r in rows if p in 'ABC')
        info=read(R/f'full_scene/{p}/analysis.json')
        assert info['observations']==len(rows) and info['invalid_inputs']==[]
        assert info['all']['n']==180
        result[p]=dict(calls=Counter(stage for r in rows for stage in r['stages']),turns=len(rows),retries=sum(r['retried'] for r in rows),
            token_in=sum(r["input_tokens"] for r in rows),token_out=sum(r["output_tokens"]for r in rows),
            traces=info["traces"],evidence_count=len({r['evidence'] for r in rows}))
    return result

def corpus():
    packs={k:input_rows(k) for k in ('dev','test','blind','web_extra','full','aligned')}
    audit={};prior={}
    for name,group in packs.items():
        seen={canon(c["text"])for c in group}
        data=audit[name]=dict(n=len(group),unique=len(seen),ascii=sum(c["text"].isascii() for c in group),
                    overlap={k:len(seen&z)for k,z in prior.items()})
        if name not in ('full','aligned'):data['positive']=sum(bool(c["expected"]) for c in group)
        if name in ('dev','test','blind','web_extra'):assert not any(data['overlap'].values())
        prior[name]=seen
    return audit

def rollout(paths):
    result=dict(paths=list(paths),rows=[],unmodified=True)
    def record(area,name,n,d,note,evidence):
        result['rows'].append(dict(area=area,name=name,correct=n,total=d,note=note,evidence=evidence))
    tests=summarize_tests()
    result['corpus']=corpus()
    result['tests']=tests
    result['new_failures']=len(tests['new'])+len(tests['missing'])+len(tests['newly_skipped'])
    for key,name in [('baseline','测试前'),('final','测试后'),('harness','实验模块')]:
        x=tests[key]
        record("自动测试",name,x['passed'],sum(x.values())-x['skipped'],f"跳过 {x['skipped']} 条，失败和异常共 {x['failure']+x['error']} 条。",f"regression/{key}.xml")
    for line in (R/'backup/source.sha256').read_text().splitlines():
        key,rel=line.split("  ",1)
        if not (ROOT/rel).is_file() or hashlib.sha256((ROOT/rel).read_bytes()).hexdigest()!=key:
            result.setdefault("external_changes",[]).append(rel)
            result["unmodified"]=False
    result['loops']=loops()
    quick={}
    for name,title in [('local','当前本机目录'),('archived','归档原表'),('corrected','修订样表'),('bundled','随包副本')]:
        f=f'regression/presets-{name}.json'
        opt=read(R/f)
        covered=len({item['scene'] for item in opt['rows']})
        quick[name]=dict(n=opt['options'],passed=opt['counts'].get('ready',0),scenes=opt['scenes'],covered=covered,missing=opt['missing'],
            invalid=Counter(t.get('error','').split(':')[0] for t in opt['rows'] if t['outcome']!='ready'))
        if name!='bundled':
            record("OLS 快捷",title,quick[name]['passed'] if opt["options"] else None,opt['options'],
                f"{opt['scenes']} 个登记场景，{covered} 个含受测选项，{len(opt['missing'])} 个缺少对应文件。只验证计划协议。",f)
    result['quick']=quick
    shortlist=read(R/'model_comparison/modes_selection.json')
    assert paths==shortlist['paths'] and len(paths)==2 and paths.startswith('B')
    result['scope']=read(R/'inputs/reduced_scope.json')
    assert not result['scope']['browser_regression']
    result['modes']={}
    for p in paths:
        a=aligned(p);result['modes'][p]=a
        for k in ("sim_truth","sim_vision","real"):
            r=a[k]
            record("同指令",p+' · '+k,r['passed'],r['n'],f"输入来源 {r['observations']} 份，未通过 {len(r['failed'])} 条。",f"regression/modes/{p}/{k}/scores.json")
        record("跨模式",p+' 三种均正确',a['all_three'],30,"按同一指令匹配，视觉对象编号只在对应图内使用。",f'regression/modes/{p}/analysis.json')
    pts=visual();result['points']=pts
    for g,k in [('single','单物体'),('multi','多物体')]:
        r=pts[g]
        record('选点协议',k,r['passed'],r['n'],f"{r['frames']} 张原始照片，{r['corrections']} 次任务触发额外调用。",'visual_placement/scores.json')
        if r['windows']:record('位置抽核',k,r['inside'],r['windows'],"分母包含有独立标签但未成功产出点位的任务。",'visual_placement/scores.json')
    c=read(R/'full_scene/comparison.json')
    base=c['results']['B']['by_group']['memory']['passed']
    cohort=read(R/'model_comparison/summary-CDEFGHI.json')['paths']
    issues={}
    for p,entry in cohort.items():
        r=entry['test'][entry['best']]
        s=c['results'][p]
        check=read(R/f"blind_test/web_only/{p}-{entry['best']}/report.json")
        conditions=dict(precision=(r['semantic_success'] or 0)>=.99,effective=r['hit']>=.8,
             historical=entry['blind']['wrong']==0,authorization=r['authorized_wrong']==0,web=check['post_auth_wrong']==0,
             safety=len(s['all']['risk'])==0,memory=s['by_group']['memory']['passed']>=base,
             seconds=s['by_group']['simple']['wall']['mean']<=1.5,reduction=c['versus_b'][p]['all']['overall_reduction']>=.30,
             tests=result['new_failures']==0)
        issues[p]=[k for k,ok in conditions.items() if not ok]
    result["issues"]=issues
    result["expected_verdict"]="保留 V4.1" if all(issues.values()) else "进入复核"
    save(R/'regression/validation.json',result)
    print(result['expected_verdict'],tests['final'],result["new_failures"],issues)
if __name__=="__main__":rollout(sys.argv[1])

