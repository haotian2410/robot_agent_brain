"""Audit private dispatch artifacts against WebEditor's actual decoder.

No controller import, control call or deployment writes. Run evidence.py first.
"""
import argparse
from collections import Counter
import json
import math
from pathlib import Path
import subprocess

from robot_agent_brain.contracts.scene import ordered_joint_names

def load(p):
    return json.loads(p.read_text()) if p and p.is_file() else {}


def components(scene):
    return {o["object_id_in_scene"]:{c["component_type"]:c["properties"]
            for c in o["components"]} for o in scene.get("objects",[])}


def delta(point, track, fields, end):
    if not fields or not point:
        return {"unavailable":"track or object absent"}
    if not all(v is not None and math.isfinite(v) for v in point):
        return {"error":"nonfinite"}
    if track["kind"] == 1:
        transform=fields["Transform"]
        q=transform["quaternion_xyzw"]
        if len(point)!=7 or len(q)!=4:
            return {"error":"bad rigid pose"}
        # q and -q denote the same rotation.
        den=math.hypot(*point[3:])*math.hypot(*q)
        cos=abs(sum(a*b for a,b in zip(point[3:],q,strict=True)))/den if den else 0
        return {"translation_m":math.dist(point[:3],transform["position"]),
                "angle_rad":2*math.acos(min(1,cos))}
    driver=fields.get("RobotDriver")
    if not driver:
        return {"unavailable":"no RobotDriver"}
    values=driver.get("now_joint_positions_rad")
    if not end and not values:
        values=driver.get("initial_joint_positions_rad")
    names=ordered_joint_names(driver.get("joint_sequence"))
    if not values or not names or not isinstance(values,dict) or set(names)-set(values):
        return {"unavailable":"no full joint vector"}
    if len(names)!=len(point):
        return {"unavailable":"joint dimensions"}
    return {"max_joint_delta":max(abs(values[name]-v) for name,v in zip(names,point,strict=True))}


def run(root,runs,decoder,node):
    for key in runs:
        data=load(root/"audit"/(key+"_evidence.json"))
        records=[]
        paths=[]
        for task in data:
            for c in task["control"]:
                rx=root/c["folder"]
                packet=load(rx/"commands.json")
                scene_file=(rx/packet["scene_file"]).resolve() if packet.get("scene_file") else None
                if scene_file and rx.resolve() not in scene_file.parents:
                    raise ValueError("Non-local Scene in request")
                before=load(scene_file)
                final=load(root/c['final_scene'] if c["final_scene"] else None)
                path=root/c["trajectory"] if c["trajectory"] else None
                if path and path.is_file():
                    paths.append(str(path))
                ctx=packet.get("runtime_context",{})
                ids=task["sync"].get("before") or {}
                row=dict(task=task["task"],case=task["row"],turn=task["turn"],session=task["session"],
                         request=c["request"],status=c["status"],error=c["reported_error"],
                         input_scene=packet.get("scene_file"),scene_edited=ctx.get("scene_edited"),
                         input_digest=packet.get("scene_digest"), pre_turn_digest=ids.get("sceneDigest"),
                         pre_turn_matches=(packet.get("scene_digest")==ids.get("sceneDigest")),
                         matching_files=bool(c["matched"] and ctx.get("session_id")==task["session"]
                           and packet.get("scene_id")==before.get("scene_id")
                           and packet.get("scene_version")==before.get("scene_version")),
                         status_truth=c["sim_success"],writeback=c["state_writeback"],
                         source=(ctx.get("execution_checkpoint") or {}).get("source_request_id"),
                         summary_frames=c["frames"],sync=task["sync"]["ok"],file=str(path))
                records.append((row,components(before),components(final),
                                components(load(root/task["folder"]/"scene.json"))))
        out=[]
        if paths:
            decoder_process=subprocess.run([node, str(Path(__file__).with_name("playback_endpoints.cjs")),
                     str(decoder)],input=json.dumps(paths),capture_output=True,text=True,check=True)
            decoded={v["file"]:v for v in map(json.loads,decoder_process.stdout.splitlines())}
        else:
            decoded={}
        for row,initial,final,observed in records:
            info=decoded.get(row.pop("file"),{"error":"missing trajectory"})
            info.pop("file",None)
            # A failed simulation never authorizes publishing its terminal pose.
            # The visible scene can have changed due to another *committed* step.
            for obj in info.get("tracks",[]):
                idx=obj["id"]
                obj["from_input"]=delta(obj["first"],obj,initial.get(idx),False)
                obj["to_feedback"]=delta(obj["last"],obj,final.get(idx),True)
                if row["status_truth"]:
                    obj["to_browser"]=delta(obj["last"],obj,observed.get(idx),True)
            row["decoded"]=info
            out.append(row)
        dest=root/"audit"/(key+"_playback.json")
        dest.write_text(json.dumps(out,ensure_ascii=False,indent=1,allow_nan=False))
        print(key,len(out),"decoded",sum(bool(j["decoded"].get("frames")) for j in out),
              "matching requests",sum(j["matching_files"] for j in out),
              "success",sum(j["status_truth"] for j in out))
        for field in ("from_input","to_feedback","to_browser"):
            deltas=[(r["task"],obj["id"],obj[field]) for r in out if r["status_truth"]
                    for obj in r["decoded"].get("tracks",[]) if field in obj]
            print(field, len(deltas),Counter(i.get("unavailable") or i.get("error") or "compared"
                                             for _,_,i in deltas))
            print("peaks",[(k,max([(d[k],t,obj) for t,obj,d in deltas if k in d],default=None))
                  for k in ("translation_m","angle_rad","max_joint_delta")])

if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory",type=Path)
    parser.add_argument("suites",nargs="+")
    parser.add_argument("--node",default="node")
    args=parser.parse_args()
    run(args.directory.resolve(),args.suites,args.directory/"tools"/"web-decoder.cjs",args.node)
