"""Repeat reads and dry-run proposals after restarting the two private services."""

import json
import sys
import time
from pathlib import Path

import httpx
from capture import idle

from robot_agent_brain.v4.vision import write


def check(out):
    home = out / "control_examples"

    def read(name):
        return json.loads((home / name).read_text())

    def client(config, field, port):
        token = json.loads((out / ".isolated" / config).read_text())[field]
        return httpx.Client(
            base_url=f"http://127.0.0.1:{port}",
            trust_env=False,
            timeout=60,
            headers={"Authorization": "Bearer " + token},
        )

    with (
        client("private.json", "brain_token", 18841) as brain,
        client("controller.json", "receiver_token", 18842) as mock,
    ):
        world = "/worlds/" + read("turn2.task.json")["world_id"]
        state = brain.get(world).raise_for_status().json()
        assert state == read("placed.json")
        for t in ("1b", "2"):
            job = read(f"turn{t}.task.json")
            num = read(f"turn{t}.result.json")["taskID"]
            assert (
                brain.get(f"/tasks/{num}/artifacts/handoff").raise_for_status().json()
                == job
            )
            repeat = mock.post("/tasks", json=job).raise_for_status().json()
            assert repeat == read(f"turn{t}.mock2.json")
            assert (
                mock.post("/tasks", json=dict(job, world_revision=99999)).status_code
                == 409
            )
        refused = mock.post(
            "/tasks", json=dict(read("turn1b.task.json"), request_id="stale-new")
        )
        assert refused.status_code == 409
        write(
            home / "restart.json",
            {
                "world_revision": state["world_revision"],
                "identical_state": True,
                "duplicate_task_ids": 2,
                "stale_task_http": refused.status_code,
                "conflicting_body_http": 409,
            },
        )
        # Separate session, no current image. Preserve an absent target for the controller.
        idle("http://127.0.0.1:18667")
        browser = "v412-locate"
        session = (
            brain.post("/sessions", json={"browserID": browser, "runtime_mode": "real"})
            .raise_for_status()
            .json()
        )
        data = {
            "browserID": browser,
            "sessionID": session["sessionID"],
            "command": "请把易拉罐放到展示柜第二层的空位。",
            "language": "zh-CN",
            "clientRequestID": "missing-1",
            "graph_only": True,
        }
        write(home / "missing.input.json", data)
        tid = brain.post("/startTask", json=data).raise_for_status().json()["taskID"]
        for _ in range(400):
            result = brain.get(
                "/queryTaskResult", params={"taskID": tid}
            ).raise_for_status()
            if result.status_code == 200:
                break
            time.sleep(0.25)
        output = result.json()
        write(home / "missing.result.json", output)
        print(output.get("reply"), output.get("handoff"))
        if output.get("handoff"):
            task = output["handoff"]
            write(home / "missing.task.json", task)
            receipt = mock.post("/tasks", json=task).raise_for_status().json()
            write(home / "missing.mock.json", receipt)
        assert brain.get(world).raise_for_status().json() == state


if __name__ == "__main__":
    check(Path(sys.argv[1]))
