"""Two phases of a real Gateway restart/duplicate probe. No control and no process management.

Run prepare on the isolated, planning-only service. After it is idle, restart
only that service with the same output root. Run resume in the same browser.
Reads and writes exclusively under the given private evidence directory.
"""
import argparse
import json
from pathlib import Path
from uuid import uuid4
from robot_agent_brain.batch_service import ServiceBatchRunner

def dump(path, data):
    with path.open("x",encoding="utf-8") as dest:
        json.dump(data, dest, indent=2,ensure_ascii=False)

def read(path):
    return json.loads(path.read_text(encoding="utf-8"))

def main():
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action",choices=("prepare","resume"))
    cli.add_argument("directory",type=Path)
    cli.add_argument("--scene",type=Path,required=True)
    cli.add_argument("--camera",type=int,default=5)
    cli.add_argument("--agent-port", type=int, default=8501)
    cli.add_argument("--gateway-port", type=int, default=8098)
    args=cli.parse_args()
    root=args.directory
    base=f"http://127.0.0.1:{args.agent_port}"
    runner=ServiceBatchRunner(agent_url=base,gateway_url=f"http://127.0.0.1:{args.gateway_port}",
                              task_timeout=350,output_dir=root)
    health=runner._request("GET",base+"/health").json()
    if health['capabilities']['control']!='unavailable' or health["tasks"]!={"active_task_id":None,"queued":0}:
        raise SystemExit("Use an idle planning-only Brain.")
    browser=runner.browser_id=health['browser_id']
    if not browser or health["browser"]!="bound":
        raise SystemExit("No authenticated isolated browser")
    def send(req):
        response=runner.client.post(base+"/startTask",json=req)
        return dict(status=response.status_code,payload=response.json())
    def run(turn,cmd):
        nonlocal world
        path=runner._turn_root=folder/"turns"/str(turn).zfill(4)
        path.mkdir(parents=True,exist_ok=False)
        dump(path/"before_scene.json",world)
        dump(path/"before_scene_identity.json",runner._identity(world))
        _,started=runner._start_task(sid,browser,cmd,world)
        tid=started["taskID"]
        if turn==1:
            payload=read(path/"start_task.json")
            duplicate=send(payload)
            conflict=send(dict(payload,command="桌上有哪些物体？"))
            busy=send(dict(payload,clientRequestID="probe-"+uuid4().hex,command="桌上有什么？"))
            dump(path/"parallel-probes.json",dict(identical=duplicate,changed=conflict,new_goal=busy))
        state, result=runner._wait_task(tid)
        dump(path/"task_state.json",state)
        dump(path/"task_result.json",result)
        runner._download_artifacts(result,path)
        world=runner._confirmed_world(browser,result)
        dump(path/"scene.json",world)
        dump(path/"scene_identity.json",runner._identity(world))
        shot=runner._capture(browser,world,path/"screenshot.png",args.camera)
        if not (path/"screenshot_metadata.json").exists():
            dump(path/"screenshot_metadata.json",shot)
        print(turn,tid,result.get('outcome'),result.get("recovery_context"),flush=True)
        assert not result.get("executed")
        return result
    folder=root/"sessions"/"restart"
    if args.action=="prepare":
        folder.mkdir(parents=True,exist_ok=False)
        activation=runner._activate(browser,read(args.scene))
        sid=activation['sessionID']
        world=runner._load_preset(args.scene,browser)
        dump(folder/"original_scene.json",world)
        dump(folder/"session.json",{"sessionID":sid,"browserID":browser})
        r=run(1,"在桌子左侧再加一个苹果。")
        assert r.get("outcome")=="scene_updated"
        checks=read(folder/"turns/0001/parallel-probes.json")
        assert str(checks["identical"]["payload"]["taskID"])==str(r['taskID'])
        for name,code in [("changed","idempotency_conflict"),("new_goal","task_busy")]:
            assert checks[name]["status"]==409 and code in str(checks[name]["payload"])
        apples=[(o['object_id_in_scene'], next(c['properties']['position'][0]
                      for c in o["components"] if c["component_type"]=='Transform'))
                for o in world["objects"] if any(c["component_type"]=="Semantic"
                      and c["properties"].get("semantic_name","").casefold()=="apple" for c in o["components"])]
        assert len(apples)==2 and len({x[1] for x in apples})==2
        before=runner._identity(world)
        r=run(2,"把苹果放到篮子里。")
        assert r["outcome"]=="clarification_required" and before==runner._identity(world)
        dump(root/"pending.json",dict(scene=before, left=min(apples,key=lambda a:a[1])[0],tid=r["taskID"]))
    else:
        session=read(folder/"session.json")
        sid=session['sessionID']
        assert browser==session['browserID']
        pending=read(root/"pending.json")
        world=runner._world(browser)
        assert runner._identity(world)==pending["scene"]
        duplicate=send(read(folder/"turns/0002/start_task.json"))
        dump(root/"redelivery-after-restart.json",duplicate)
        assert str(duplicate["payload"]["taskID"])==str(pending["tid"])
        r=run(3,"左边那个。")
        assert r["outcome"]=="plan_ready" and pending["scene"]==runner._identity(world)
        commands=read(folder/"turns/0003/artifacts/commands.json")["commands"]
        transfers=[c["parameters"] for c in commands if c["skill_name"]=="PickAndPlace"]
        assert len(transfers)==1 and transfers[0]["PickUp"]["target"]==pending["left"]
        assert transfers[0]["PlaceOn"]["target"]==12
        dump(root/"success.json",dict(session=sid, verified_left=pending["left"],
             picked_id=transfers[0]["PickUp"]["target"],container_id=12,
             unchanged=runner._identity(world),executed=False))
    runner.client.close()

if __name__=="__main__":
    main()
