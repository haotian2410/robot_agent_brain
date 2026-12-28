"""Human labels on archived pre-turn scenes. The sample key refers to the input, not to a model response."""
import json
import random
import re
from common import ROOT, R, save, read, sha, input_rows
from history import row
from robot_agent_brain.v4.light_truth import object_table
from robot_agent_brain.web.protocol import validate_web_scene

# Physical object IDs only. Local IDs are randomized after annotation.
PICK={"W2002":7,"P313":9,"P310":11,"P316":7,"E1":10,"E2":7,"E3":10,"E4":7,
      "E13":7,"E17":9,"E18":10,"E21":8,"E24":8}
PLACE={"W2009":(7,9,"front"),"W1998":(8,13),"W1995":(7,12),"W1982":(7,13),"W1960":(11,13),
       "W1959":(9,12),"W1958":(10,12),"W1957":(11,12),"W1956":(11,12,"left"),
       "W1954":(7,13),"W1953":(8,13),"W1946":(32,35),"W123":(7,12),"W87":(49,50),
       "W22":(8,7,"right"),"P429":(7,12),"E15":(7,13,"right"),"E23":(9,12),
       "E26":(11,12),"E53":(9,117)}
NEG={
    "multiple":"W1999 W1996 W1993 W1988 W1987 W1979 W1963 W1962 W613 W307 W88 W80 P311 P268 P257 P236 E8 E10 E11 E12 E14 E29 E30 E31 E32 E49",
    "context":"P483 P431 P430 P422 P419 P412 E0 E7 E9 E19 E20 E22 E38 E39 E40 E41 E44 E55 E56",
    "unresolved":"W1967 W1931 W1924 W1925 W623 W332 W19 W7 P433 E5 E16 E33 E34 E36 E42 E43 E45 E46 E47 E48 E50 E51 E52",
    "other":"P274 P267 W23 W1928 W1889 W1856 W1848 W1921 P490 P449 P432 P446 W1831 W1914 W1866 W629 W175 W1927 P414 P413 P407 W697 W683 W625 W260 B147 B143 B142 B139 B136 B131 B107 B105 B102 B92 B89 B87 E27 E28 E35 E54"
}
def canon(x):
    return re.sub(r'[\s!?,，。？！.]','',x).casefold()

def freeze():
    rng=random.Random(112641)
    train={canon(s) for p in (ROOT/'examples/fusion_v2').glob('*train*.txt') for l in p.read_text().splitlines() for s in l.split('|')}
    banned=train | {canon(c['text']) for split in ('dev','test') for c in input_rows(split)}
    positives={**dict.fromkeys(PICK,'pick'),**dict.fromkeys(PLACE,'place'),'P450':'open'}
    groups=[list(zip(keys.split(),[category]*len(keys.split()))) for category,keys in NEG.items()]
    for group in groups:rng.shuffle(group)
    keys=list(positives.items())+[group[i] for i in range(max(map(len,groups))) for group in groups if i<len(group)]
    records=[]
    skipped=[]
    for key,label in keys:
        if len(records)==100:break
        db,id_,text,scene=row(key)
        if canon(text) in banned:
            skipped.append((key,"overlap"));continue
        try:objs,mapping,arms=object_table(validate_web_scene(scene))
        except (ValueError,KeyError):skipped.append((key,"scene"));continue
        if arms not in (1,2) or len(objs)<2:skipped.append((key,"platform"));continue
        ids=rng.sample(range(1,max(30,len(objs)*2)),len(objs))
        local={mapping[o['id']]:i for i,o in zip(ids,objs)}
        for o,i in zip(objs,ids):o["id"]=i
        rng.shuffle(objs)
        task="PickUp"
        exp=None
        if key in PICK:
            exp={"s":local[PICK[key]]}
            if key in {"P310","P316"}:exp["arm"]="arm2" if key=="P310" else "arm1"
        elif key in PLACE:
            s,d,*rel=PLACE[key]
            task="PickAndPlace"
            exp=dict(s=local[s],d=local[d],r=rel[0] if rel else "inside",m="relation")
        elif key=="P450":
            task="Open";exp=dict(s=local[8])
        # This archive frame contains two different instance IDs with case-variant
        # names ("Apple"/"apple"). Nothing in the instruction distinguishes them.
        if key == "P429":
            label,exp='unresolved',None
        records.append(dict(group=label,text=text,task=task,expected=exp,objects=objs,arms=arms,guarded=False,
                            history_key=key,source_db=db,task_id=id_,scene_hash=sha(scene),local_ids=local))
        banned.add(canon(text))
    print("skipped",skipped)
    assert len(records)==100,len(records)
    rng.shuffle(records)
    dest=R/'inputs/blind.json'
    if dest.exists() and read(dest)!=json.loads(json.dumps(records)):raise ValueError("frozen blind set")
    if not dest.exists():save(dest,records)
    hashes=read(R/'inputs/freeze.json')
    if 'blind' in hashes:assert hashes['blind']==sha(read(dest))
    else:
        hashes['blind']=sha(read(dest))
        save(R/'inputs/freeze.json',hashes)
    print([(r['history_key'],r['text']) for r in records if r['group']=="other"])
    from collections import Counter
    print(Counter(r['group'] for r in records),sum(x["text"].isascii() for x in records))
if __name__=="__main__":freeze()
