"""Exercise only the planning-only real API, without attaching any device."""

import argparse
import base64
import hashlib
import time
from pathlib import Path
from uuid import uuid4

import httpx

from robot_agent_brain.web.gateway import durable_json


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("photo", type=Path)
    ap.add_argument("goal")
    ap.add_argument("out", type=Path)
    ap.add_argument("--language", choices=["zh-CN", "en-US"], default="zh-CN")
    ap.add_argument("--port", type=int, default=18651)
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    rgb = args.photo.read_bytes()
    with httpx.Client(
        base_url=f"http://127.0.0.1:{args.port}", timeout=60, trust_env=False
    ) as client:
        setup = {"browserID": "qa-" + uuid4().hex, "runtime_mode": "real"}
        sid = (
            client.post("/sessions", json=setup).raise_for_status().json()["sessionID"]
        )
        req = dict(
            setup,
            sessionID=sid,
            command=args.goal,
            clientRequestID=uuid4().hex,
            language=args.language,
            camera_id=5,
            arms=1,
            image_base64=base64.b64encode(rgb).decode(),
        )
        durable_json(
            args.out / "input.json",
            dict(
                {k: v for k, v in req.items() if k != "image_base64"},
                photo=str(args.photo),
                sha256=hashlib.sha256(rgb).hexdigest(),
            ),
        )
        answer = client.post("/startTask", json=req)
        print(answer.status_code, answer.text[:150], flush=True)
        tid = answer.raise_for_status().json()["taskID"]
        assert client.post("/startTask", json=req).json()["taskID"] == tid
        started = time.monotonic()
        while time.monotonic() - started < 235:
            poll = client.get("/queryTaskResult", params={"taskID": tid})
            if poll.status_code == 200:
                data = poll.json()
                durable_json(args.out / "public.json", data)
                print(data.get("outcome"), data.get("reply"), data.get("task_skills"))
                assert data["runtime_mode"] == "real" and data["executed"] is False
                assert (
                    data["dispatchable"] is False
                    and data["reply"].strip()
                    and data["outcome"] == "plan_ready"
                )
                return
            assert poll.status_code == 202, poll.text[:120]
            time.sleep(0.45)
        raise TimeoutError("photo task")


if __name__ == "__main__":
    main()
