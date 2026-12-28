"""Follow-up requested during V4.4. Separate trials, never used to reselect the main paths.

Use the same messages, decoding parameters and object rows. Split the schema at
placement.mode. Ordinary placements require null, visual placements require a
description. No condition uses a gold label for deciding which mode to produce.
"""
import concurrent.futures as cf
import copy,sys,shutil,time
from unittest.mock import patch
from collections import Counter
import httpx
from jsonschema import Draft202012Validator
from common import R,read,save,sha,MODELS,BIG,SMALL,GATED,input_rows
import experiment as exp
from experiment import folder,load_row,write_row
from full import version
from metrics44 import _auth
from description44 import DEST
from storage import RESERVE

NEW=DEST/'typed'
EXTRA={'F':'P6','G':'P7'}
request0=exp.request

def typed(schema):
    new=copy.deepcopy(schema)
    for branch in new['anyOf']:
        props=branch['properties']
        if props.get("task",{}).get("const")!="PickAndPlace":continue
        source=props['placement']
        tgt=[]
        for mode,description in [('relation',{'type':'null'}),('visual',{'type':'string','minLength':1})]:
            entry=copy.deepcopy(source)
            entry['properties']['mode']={'const':mode}
            entry['properties']['description']=description
            tgt.append(entry)
        props["placement"]={'anyOf':tgt}
    return new
def request(c,path,v):
    base=request0(c,path,v)
    op=base["response_format"]["json_schema"]
    op['schema']=typed(op['schema'])
    return base

def freeze():
    policy=dict(title='Post-hoc description ablation requested after viewing module output',
          controls=['F-P6','G-P7'],versions={p:version(p)for p in 'DEFGHI'},splits=read(R/'inputs/freeze.json'),
          updated_only='placement.mode=relation -> description null, placement.mode=visual -> description non-empty',
          reissue='changed schema and all self-selected prompts; reuse unchanged inputs. No production changes.',
          schemas={p:sha(request(input_rows('test')[40],p,version(p))) for p in 'DEFGHI'})
    lock=NEW/'policy.json'
    if lock.exists():assert read(lock)==policy
    else:save(lock,policy)

def eligible(c,path,cls):
    return path not in GATED or c['task']=='PickAndPlace' or (not c['guarded']and cls=='PickAndPlace')

def issue(client,path,v,i,rows,gate,split):
    c=rows[i]
    oldpath=folder(split,path,v)/f'{i:03}.json.gz'
    base=load_row(oldpath)
    assert sha(c)==base['case_sha'] and gate['text']==c['text']
    key=f'{split}-{path}-{v}'
    out=NEW/key/f'{i:03}.json.gz'
    if not eligible(c,path,gate['task']):
        assert base['body']==request(c,path,v)
        return base,False,oldpath
    alt=path in GATED and not c["guarded"] and gate['task'] not in ('standard',c['task'])
    def check(r,sample):
        out=request(sample,path,v)
        assert sha(r['body'])==sha(out)
        assert r['status']!='technical' and r['finish']=='stop', (path,v,split,i,r.get('reason'))
    if not out.exists():
        if shutil.disk_usage(R).free<RESERVE:raise RuntimeError('reserve')
        change_main=(path not in GATED or c["task"]=='PickAndPlace')
        row=exp.one(client,path,v,i,c,gate) if change_main else dict(base)
        if alt:
            if gate['task']=='PickAndPlace':
                other=exp.one(client,path,v,i,c,gate,actual=True)
            else:other=base['system_result']
            row['system_result']=other
            for k in ("accepted","allowed","hit","risky","gate"):row[k]=other[k]
        row['base']=str(oldpath.relative_to(R))
        row['scope']='typed-schema'
        if any(t.get('status')=='technical' for t in [row,row.get('system_result',{})]):
            write_row(out.with_name(out.stem+'-tech-'+str(time.time_ns())+'.json.gz'),row)
            raise RuntimeError('transport failure; see '+str(out))
        write_row(out,row)
    record=load_row(out)
    assert record['case_sha']==sha(c) and record['path']==path and record['version']==v
    assert base['body']['messages']==record['body']['messages']
    check(record,c)
    if alt:check(record["system_result"],{**c,"task":gate['task']})
    return record,True,out

def run(path,v,split):
    assert v in ('P6','P7')
    rows=input_rows(split)
    assert sha(rows)==read(R/'inputs/freeze.json')[split]
    key=f'{split}-{path}-{v}'
    base=NEW/key;base.mkdir(parents=True,exist_ok=True)
    gates=[read(R/f"classification/{split}/{i:03}.json")for i in range(len(rows))]
    def call(i):
        return issue(client,path,v,i,rows,gates[i],split)
    with patch.object(exp,"request",request),httpx.Client(timeout=200,trust_env=False) as client:
        url=BIG if MODELS[path]=='27b' else SMALL
        assert client.get(url+'/models').json()['data'][0]['id']=='v44-'+MODELS[path]
        with cf.ThreadPoolExecutor(16) as workers:reports=list(workers.map(call,range(len(rows))))
    results=[]
    for idx,(c,(r,asked,file)) in enumerate(zip(rows,reports,strict=True)):
        expected=c['expected'] or {}
        actual=r.get("system_result",r)
        results.append(dict(idx=idx,text=c['text'],new_request=asked,
            kind=expected.get('m','other' if expected else 'negative'),group=c['group'],
            expected=expected,oracle=r.get('values'),oracle_hit=r['correct'],oracle_wrong=r['wrong'],
            reason=r.get('reason'),gate=r.get("gate"),hit=r['hit'],accepted=r['accepted'],risk=r['risky'],
            authorized=_auth(c),actual=actual.get('values') if r['allowed']else None,wrong=actual['wrong'] if r['accepted'] else [],evidence=str(file.relative_to(R))))
    assert len(results)==len(rows)
    def metrics(out):
        return dict(n=len(out),oracle=sum(x["oracle_hit"]for x in out),independent_wrong=sum(bool(x["oracle_wrong"])for x in out),
           hit=sum(x["hit"]for x in out),accepted=sum(x["accepted"]for x in out),risk=sum(x["risk"]for x in out),
           authorized_errors=sum(x["authorized"]and x["risk"]for x in out),
           errors=Counter(k for x in out for k in x["wrong"]),wrong=[x['idx']for x in out if x['risk']],
           extra_calls=sum(x['new_request']for x in out))
    stats={k:metrics([r for r in results if k=='all' or r['kind']==k])for k in ('all','relation','visual','other','negative')}
    save(base/'scores.json',results);save(base/'summary.json',stats)
    print(key,stats["relation"]["oracle"],stats["visual"]["oracle"],stats['all']['hit'],stats['all']['risk'],flush=True)

if __name__=='__main__':
    freeze()
    if sys.argv[1]!='freeze':
        for p in sys.argv[1]:
            if p in 'ABC':continue
            run(p,version(p),'test')
            run(p,version(p),'blind')
            if p in EXTRA:run(p,EXTRA[p],'test')

