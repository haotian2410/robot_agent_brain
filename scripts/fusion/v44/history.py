"""Project a frozen historical input from a read-only local database; no replies or PII."""
import sqlite3,json
from pathlib import Path
from common import ROOT,H,R,V,read
from functools import lru_cache

@lru_cache
def db(p):
    return sqlite3.connect(f'file:{p}?mode=ro&immutable=1',uri=True)

def row(key):
    kind,n=key[0],int(key[1:])
    if kind=="E":
        path,n=read(R/"inputs/english-index.json")[n]
        p=ROOT/path
    else:
        p=dict(W=ROOT/"var/webeditor/tasks/agent_tasks.sqlite3",B=ROOT/"var/bilingual-runs/ols-20261206-night/brain-tasks/agent_tasks.sqlite3",P=H/"browser/p5p-20261222-1019/runtime/tasks/agent_tasks.sqlite3",V=V/"runtime/tasks/agent_tasks.sqlite3")[kind]
    item=json.loads(db(p).execute("select payload from tasks where id=?",(n,)).fetchone()[0])
    return str(p.relative_to(ROOT)),n,item['command'],item.get('scene') or {}

def inspect(keys):
    for key in keys:
        path,n,text,scene=row(key)
        print(key,text,' '.join(str(o.get("object_id_in_scene"))+o.get("object_name_in_scene","")[:18] for o in scene.get('objects',[]) if not any(t in o.get("object_name_in_scene","").lower() for t in ('camera','light','pedestal','gripper','ur5','robot','table','ur10','d435','ground','plane','base')))[:130])
if __name__=='__main__':
    import sys
    inspect(sys.argv[1:])
