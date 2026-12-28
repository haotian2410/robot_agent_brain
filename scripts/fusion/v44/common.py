"""V4.4 isolated runner. All inputs/outputs except scripts stay below $R."""
import hashlib
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace as NS

from robot_agent_brain.v4.light import LightPlanner
from robot_agent_brain.models.route_readout import RouteReadout

R = Path(os.environ["R"]).resolve()
ROOT = Path(__file__).resolve().parents[3]
V = ROOT/"var/fusion-v4/20261222-194805"
H = ROOT/"var/fusion-v3-refactor/20261221-1706"
Q = ROOT/"var/fusion-v43/20261224-165902"
T = ROOT/"var/fusion-v42/20261224-154043"
EMB = "http://127.0.0.1:18100/v1"
BIG = "http://127.0.0.1:18127/v1"
SMALL = "http://127.0.0.1:18112/v1"
MODELS = dict.fromkeys("ABCDE", "27b")
MODELS.update(F="Qwen3.5-4B",G="Qwen3.5-9B",H="gemma-4-E4B-it",I="gemma-4-E4B-it")
GATED = "DFGI"


def read(p):
    return json.loads(Path(p).read_text())


def save(p, data):
    p = Path(p)
    p.parent.mkdir(exist_ok=True, parents=True)
    tmp = p.with_name(p.name+f".{os.getpid()}.pending")
    tmp.write_text(json.dumps(data, ensure_ascii=False, default=str, indent=2))
    tmp.replace(p)


def sha(data):
    return hashlib.sha256(json.dumps(data, ensure_ascii=False,sort_keys=True).encode()).hexdigest()


def input_rows(split):
    return read(R/f"inputs/{split}.json")


def classifier():
    cfg = NS(light_url=BIG,light_weights=R/"backup/truth.npz",
             light_visual_weights=R/"backup/vision.npz", light_margin=.20,
             direct_router_domain_margin=.30)
    return LightPlanner(cfg,NS(name="Qwen3-0.6B",url=EMB,readout=RouteReadout(R/"backup/06.npz","Qwen3-0.6B")))


def gates(split):
    head = classifier()
    seen = {}
    out = R/"classification"/split
    out.mkdir(exist_ok=True,parents=True)
    for i, row in enumerate(input_rows(split)):
        key = row["text"]
        p = out/f"{i:03}.json"
        if p.exists() and read(p).get("text")==key:
            seen[key] = read(p)
        elif key not in seen:
            task,event = head.probe(key,False)
            if not event or event[0].get("error") in ("ConnectError", "HTTPStatusError", "ReadTimeout"):
                raise RuntimeError(event)
            seen[key] = dict(idx=i,text=key,task=task,log=event[0],request=event[1])
            save(p,seen[key])
        else:
            save(p,{**seen[key],"idx":i,"reuse":seen[key]['idx']})
        if i%50==0:
            print(split,i,len(seen),flush=True)
    print("complete",split,len(seen),flush=True)


if __name__=="__main__":
    import sys
    for split in sys.argv[1:]:
        gates(split)
