"""A transport-only guard for running long comparisons on the two isolated ports."""

import runpy
import sys
import time
import httpx
from pathlib import Path
from paths46 import ROOT, save, read, digest
from service46 import Lab

PARENT = ROOT / "technical" / "interrupted"


def incomplete(r):
    attempts = r["result"].get("metrics", {}).get("model_call_details", [])
    failed = any(
        z.get("stage") != "decision_router"
        and z.get("status") == "failed"
        and z.get("http_status") is None
        and z.get("finish_reason") is None
        for z in attempts
    )
    return failed and not r["commits"] and r["before"] == r["after"]


def retain():
    incidents = {x["initial"] for x in read(ROOT / "technical/incidents.json")}
    victims = []
    for group in ["primary/negative", "controls/A", "controls/B"]:
        for path in sorted((ROOT / group / "records").glob("*.json")):
            obj = read(path)
            r = obj["record"]
            if not incomplete(r):
                continue
            if str(path.relative_to(ROOT)) in incidents:
                continue
            if digest(r) != obj["sha"]:
                raise RuntimeError(path)
            dst = PARENT / path.relative_to(ROOT)
            dst.parent.mkdir(parents=True, exist_ok=True)
            assert not dst.exists()
            victims.append(
                dict(
                    id=path.stem,
                    group=group,
                    sha=obj["sha"],
                    path=str(dst.relative_to(ROOT)),
                    retry=str(path.relative_to(ROOT)),
                    cause=(r["result"].get("error") or {}).get("code"),
                )
            )
            path.rename(dst)
    if victims:
        assert not (PARENT / "manifest.json").exists()
        save(PARENT / "manifest.json", victims)
    print(len(victims), [r["id"] for r in victims], flush=True)


def main():
    if sys.argv[1] == "archive":
        retain()
        return
    name = sys.argv.pop(1)
    if name not in (
        "baselines46",
        "bench46",
        "technical46",
        "continuity46",
        "pending46",
        "walkthrough46",
        "clarify46",
        "examples46",
        "serial46",
        "recheck46",
        "prefix46",
        "check_transaction46",
        "preview46",
    ):
        raise ValueError(name)
    script = Path(__file__).with_name(name + ".py")
    sys.argv[0] = str(script)
    original = Lab.turn
    with httpx.Client(trust_env=False, timeout=5) as c:

        def health():
            for port in (8167, 8160):
                r = c.get(f"http://127.0.0.1:{port}/health").raise_for_status().json()
                if r.get("status") != "ok":
                    raise RuntimeError(r)

        def guarded(self, *args, **kwargs):
            health()
            r = original(self, *args, **kwargs)
            if incomplete(r):
                try:
                    health()
                except Exception:
                    save(PARENT / f"lost-{time.time_ns()}.json", r)
                    raise
            return r

        Lab.turn = guarded
        try:
            runpy.run_path(str(script), run_name="__main__")
        finally:
            Lab.turn = original


if __name__ == "__main__":
    main()
