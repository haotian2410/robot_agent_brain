"""Two local preview servers only. The two stills represent simulated navigation."""

import argparse
import base64
import json
from pathlib import Path
from time import monotonic, sleep

import httpx

from robot_agent_brain.v4.vision import write


def demo(out, table, shelf):
    private = out / ".isolated"
    profile = json.loads((private / "private.json").read_text())
    control = json.loads((private / "controller.json").read_text())
    folder = out / "control_examples"
    folder.mkdir(exist_ok=True)
    base = "http://127.0.0.1:18841"
    world = base + "/worlds/" + profile["world_id"]
    rid = control["robot"]

    def photo(file):
        return base64.b64encode(file.read_bytes()).decode()

    def call(url, data=None, key=None, code=200):
        r = httpx.request(
            "GET" if data is None else "POST",
            url,
            json=data,
            headers={"Authorization": "Bearer " + (key or control["token"])},
            timeout=120,
            trust_env=False,
        )
        if r.status_code not in (code if isinstance(code, tuple) else [code]):
            raise RuntimeError((url, r.status_code, r.text[:400]))
        return r.json()

    def brain(url, data=None):
        return call(base + url, data, profile["brain_token"], (200, 202))

    def snapshot(name=None):
        state = call(world)
        if name:
            write(folder / (name + ".json"), state)
        return state

    def event(tag, kind, changes, link=None, image=None):
        filename = folder / (tag + ".request.json")
        body = {
            "event_id": "demo-" + tag,
            "source": "control",
            "robot_id": rid,
            "base_revision": snapshot()["world_revision"],
            "event_type": kind,
            "changes": changes,
        }
        if link:
            body.update(
                request_id=link["request_id"],
                command_id=link["commands"][0]["command_id"],
                sequence=int(tag[:2]),
            )
        if filename.exists():
            body = json.loads(filename.read_text())
        write(filename, body)
        if image:
            body["image_base64"] = photo(image)
        response = call(
            world + ("/observations" if kind == "observation" else "/events"), body
        )
        write(folder / (tag + ".receipt.json"), response)
        print(tag, response)
        return response

    def observe(tag, obs, eid=None, link=None):
        obj = {
            "local_id": 6,
            "kind": "shelf",
            "label": "货架",
            "support": "multiple_surfaces",
            "bbox_2d": [0, 424, 688, 847],
        }
        if eid:
            obj.update(entity_id=eid)
        return event(
            tag,
            "observation",
            {"observation_id": obs, "camera_id": 1, "objects": [obj]},
            link,
            shelf,
        )["bindings"]["6"]

    def turn(number, command, **data):
        start = monotonic()
        payload = dict(
            sessionID=sid,
            browserID=browser,
            command=command,
            clientRequestID="demo-" + str(number),
            language="zh-CN",
            arms=1,
            **data,
        )
        write(
            folder / f"turn{number}.input.json",
            {k: v for k, v in payload.items() if k != "image_base64"},
        )
        task = brain("/startTask", payload)["taskID"]
        while monotonic() - start < 180:
            value = brain("/queryTaskResult?taskID=" + str(task))
            if "state" not in value or value.get("terminal") or "outcome" in value:
                break
            sleep(0.25)
        write(folder / f"turn{number}.result.json", value)
        print(
            "turn",
            number,
            task,
            value.get("reply"),
            value.get("error"),
            round(monotonic() - start, 3),
        )
        assert not value.get("executed")
        if value.get("status") == "clarify" and number == 1:
            assert "易拉罐" in value["question"]
            return turn(
                "1b",
                "对，就是桌上的易拉罐。",
                image_base64=photo(table),
                camera_id=5,
                task_key="offline/" + "a" * 32,
                observation_revision=1,
            )
        job = value.get("handoff") or brain(
            "/tasks/" + str(task) + "/artifacts/handoff"
        )
        write(folder / f"turn{number}.task.json", job)
        print(job["commands"])
        assert (
            len(job["commands"]) == 1
            and job["commands"][0]["skill_name"] == "PickAndPlace"
        )
        for attempt in (1, 2):
            accept = call(
                "http://127.0.0.1:18842/tasks", job, control["receiver_token"], 202
            )
            name = folder / f"turn{number}.mock{attempt}.json"
            if not name.exists():
                write(name, accept)
            assert not accept["executed"] and (attempt == 1 or accept["duplicate"])
        return job

    browser = "v412-roundtrip"
    sidfile = folder / "session.json"
    if not sidfile.exists():
        write(
            sidfile, brain("/sessions", {"browserID": browser, "runtime_mode": "real"})
        )
    sid = json.loads(sidfile.read_text())["sessionID"]
    event("01-store", "navigation_confirmed", {"region_id": "storage"})
    dest = observe("02-shelf", "shelf-before")
    event("03-table", "navigation_confirmed", {"region_id": "table_area"})
    event("04-gripper", "hands_confirmed", {"hands": {"arm1": None}})
    instruction = "把桌子上的饮料放到货架上"
    task = turn(
        1,
        instruction,
        image_base64=photo(table),
        camera_id=5,
        task_key="offline/" + "a" * 32,
        observation_revision=1,
    )
    p = task["commands"][0]["parameters"]
    state = snapshot("before")
    # Ground truth for this fixture only. Resolution of a semantic source is simulated.
    (drink,) = [
        e
        for e in state["entities"]
        if e["kind"] in ("can", "beverage", "drink", "soda", "soda_can")
    ]
    source = drink["entity_id"]
    origin = drink["location"]["target"]
    assert (
        p["PickUp"]["entity_id"] in (None, source) and p["PlaceOn"]["entity_id"] == dest
    )
    event(
        "05-grasp",
        "grasp_confirmed",
        {"entity_id": source, "arm": "arm1", "holding": True},
        task,
    )
    snapshot("held")
    event("06-navigate", "navigation_confirmed", {"region_id": "storage"}, task)
    assert observe("07-arrive", "shelf-after", dest, task) == dest
    view = snapshot("arrived")
    req = {
        "robot_id": rid,
        "observation_id": "shelf-after",
        "base_revision": view["world_revision"],
        "instruction": instruction,
        "members": [{"item_id": source, "support_id": dest}],
    }
    write(folder / "placement.request.json", req)
    points = call(world + "/placement", req)
    print(points)
    write(folder / "placement.result.json", points)
    assert points["placements"] and not points["dispatchable"]
    event(
        "08-place",
        "placement_confirmed",
        {"entity_id": source, "arm": "arm1", "target": dest, "relation": "on"},
        task,
    )
    after = snapshot("placed")
    assert after["robots"][rid]["hands"]["arm1"] is None
    write(folder / "stale.json", call(world + "/placement", req, code=409))
    write(folder / "history.json", call(world + "/events"))
    job = turn(2, "把刚才的饮料放回原来的地方", graph_only=True)
    back = job["commands"][0]["parameters"]
    assert (
        back["PickUp"]["entity_id"] == source and back["PlaceOn"]["entity_id"] == origin
    )
    assert snapshot() == after
    write(
        folder / "complete.json",
        {
            "source": source,
            "origin": origin,
            "destination": dest,
            "returned_to": back["PlaceOn"]["entity_id"],
            "point": points["placements"][0]["point_xy"],
            "executed": False,
        },
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument(
        "--table",
        type=Path,
        default=Path(
            "../robot_agent_real/runs/decomposition_audit/20261216-174720/data/R000_036.jpg"
        ),
    )
    parser.add_argument(
        "--shelf",
        type=Path,
        default=Path(
            "../robot_agent_brain/var/fusion-v411/20261227-233800/photos/shelves/4.jpg"
        ),
    )
    demo(**vars(parser.parse_args()))
