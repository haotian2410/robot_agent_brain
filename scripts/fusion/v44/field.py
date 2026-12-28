"""Complement the bilingual archive with a separate Web-only view.

This script reuses 27 frozen Web requests from the first archive. The other 73
are the newest eligible independent, previously unused requests. The seen set
is frozen before running any inference on the complement. No reply, username,
user ID, model answer or login detail is used to label a turn.
"""
import concurrent.futures as cf
import httpx,sys,random,json,shutil
from uuid import UUID
from collections import Counter
from common import *
from history import db,row
from blind import canon
from full import version,object_table,validate_web_scene
from experiment import one,folder,load_row,write_row
from metrics44 import _auth,ratio
from storage import RESERVE
GROUPS={
   "multiple":{1988,1979,88},
   "context":{1973,1970,1969,1968},
   "unresolved":{1941,1940,1925,1924,75},
   "motion_unsupported":{1980},
   # Human annotation of this frozen corpus, never a runtime rule.
   "other":{1945,1944,1943,1942,1934,1930,1928,1927,1926,1923,1922,1920,1402,1395,1394,1393,1392,
       93,92,91,90,89,86,85,84,83,82,81,79,77,74,73,72,71,70,69,68,67,66,65,64,63,62,61,60,
       59,58,57,56,55,54,53,52,50,49,48,46,45,44,43}}
def inputs():
    connection=db(ROOT/"var/webeditor/tasks/agent_tasks.sqlite3")
    def plain(r):
        v=r.get("clientRequestID") or ""
        try:return str(UUID(v))==v
        except ValueError:return False
    frozen=input_rows('blind')
    reused=[]
    for n,entry in enumerate(frozen):
        if not entry["history_key"].startswith("W"):continue
        r=json.loads(connection.execute("select payload from tasks where id=?",(entry['task_id'],)).fetchone()[0])
        if plain(r):
            assert entry['text']==r['command'] and entry['scene_hash']==sha(r['scene'])
            reused.append(n)
    assert len(reused)==27
    seen={canon(s) for p in (ROOT/'examples/fusion_v2').glob('*train*.txt') for l in p.read_text().splitlines() for s in l.split('|')}
    seen.update(canon(c['text']) for key in ('dev','test','blind','full') for c in input_rows(key))
    rng=random.Random(20261226)
    samples=[]
    # 2009 was the latest Web request at freeze time.
    for i,r in connection.execute("select id,payload from tasks where id<=2009 order by id desc"):
        r=json.loads(r)
        if not plain(r) or not r.get('scene') or not r.get('command'):continue
        key="W"+str(i)
        source,ident,text,doc=row(key)
        if canon(text) in seen:continue
        try:objects,mapping,arms=object_table(validate_web_scene(doc))
        except (ValueError,KeyError):continue
        if arms not in (1,2) or len(objects)<2:continue
        tags=[k for k,v in GROUPS.items() if i in v]
        assert len(tags)==1,(i,text)
        ids=rng.sample(range(1,max(len(objects)*2,30)),len(objects))
        locals_={mapping[o["id"]]:j for o,j in zip(objects,ids)}
        for o,j in zip(objects,ids):o['id']=j
        rng.shuffle(objects)
        samples.append(dict(group=tags[0],history_key=key,source_db=source,task_id=ident,text=text,task='standard',
            expected=None,guarded=False,objects=objects,arms=arms,scene_hash=sha(doc),local_ids=locals_))
        seen.add(canon(text))
        if len(samples)==73:break
    assert len(samples)==sum(map(len,GROUPS.values()))==73
    assert len({canon(s['text']) for s in samples+[frozen[i] for i in reused]})==100
    return samples,reused
def freeze():
    samples,reused=inputs()
    file=R/'inputs/web_extra.json'
    if file.exists():assert read(file)==read_only(samples)
    else:save(file,samples)
    lock=R/'inputs/web_extra.freeze.json'
    policy=dict(n=100,added=len(samples),hash=sha(samples),archive=sha(input_rows("blind")),reuse=reused,groups=dict(Counter(s['group'] for s in samples)))
    if lock.exists():assert read(lock)==policy
    else:save(lock,policy)
    print(policy)
def read_only(x):return json.loads(json.dumps(x,ensure_ascii=False))
def original_digest(data):
    # The original freeze hashed the scene-to-local map before JSON converted
    # integer map keys to strings. Recover the numeric sort, not a new label.
    return sha([{**c,"local_ids":{int(k):v for k,v in c['local_ids'].items()}} for c in data])
def run(p):
    lock=read(R/'inputs/web_extra.freeze.json');cases=input_rows("web_extra")
    assert original_digest(cases)==lock['hash'] and sha(input_rows('blind'))==lock['archive']
    keys=lock['reuse'];v=version(p)
    dest=R/f"blind_test/web_only/{p}-{v}"
    dest.mkdir(parents=True,exist_ok=True)
    old=read(folder('blind',p,v)/'scored.json')
    rows=[dict(history_key=old[i]['semantic_key'],text=old[i]['text'],group=input_rows('blind')[i]['group'],
        expected=input_rows('blind')[i]['expected'],actual=old[i]['params'],hit=old[i]['hit'],risky=old[i]['risky'],
        authorized=old[i]['passed_auth'],accepted=old[i]['accepted'],gate=old[i]['gate'],reused=True,evidence=old[i]['evidence']) for i in keys]
    with httpx.Client(timeout=150,trust_env=False) as client:
        def process(pair):
            i,c=pair;f=dest/f'{i:03}.json.gz'
            g=read(R/f"classification/web_extra/{i:03}.json")
            assert c["text"]==g['text']
            if f.exists():
                data=load_row(f)
                assert data['case_sha']==sha(c) and data['version']==v and data['path']==p
            else:
                if shutil.disk_usage(R).free<RESERVE:raise RuntimeError('disk reserve')
                if p in GATED and g['task']=='standard':
                    data=dict(status="routed_to_full",gate='standard',accepted=False,hit=False,risky=False,path=p,version=v,case_sha=sha(c))
                else:
                    sent={**c,'task':g['task']} if p in GATED else c
                    data=one(client,p,v,i,sent,g)
                    data['inference_case_sha']=data['case_sha']
                    data['case_sha']=sha(c)
                    assert data['accepted']==bool(data.get('values'))
                    assert data['status']!='technical',data.get("reason")
                    assert not data["hit"]
                write_row(f,data)
            return dict(history_key=c['history_key'],text=c['text'],group=c['group'],expected=None,actual=data.get('values'),
                hit=data['hit'],risky=data['risky'],authorized=_auth(c),accepted=data['accepted'],gate=data['gate'],
                reused=False,evidence=str(f.relative_to(R)))
        with cf.ThreadPoolExecutor(max_workers=8 if p=='C' else 16) as e:rows.extend(e.map(process,enumerate(cases)))
    assert len(rows)==100
    stat=dict(n=100,subset=27,added=73,positive=sum(bool(x['expected']) for x in rows),
              accepted=sum(x['accepted'] for x in rows),hits=sum(x['hit'] for x in rows),wrong=sum(x['risky'] for x in rows),
              extra_risk=sum(x['risky'] for x in rows if not x['reused']),
              extra_risk_passed_auth=sum(x['risky'] and x['authorized'] for x in rows if not x['reused']),
              post_auth_hits=sum(x['hit'] and x['authorized'] for x in rows),
              post_auth_wrong=sum(x['risky'] and x['authorized'] for x in rows))
    save(dest/'scores.json',rows);save(dest/'report.json',stat);print(p,stat)
if __name__=='__main__':
    if sys.argv[1]=='freeze':freeze()
    elif sys.argv[1]=='gate':gates('web_extra')
    else:
        for path in sys.argv[1]:run(path)

