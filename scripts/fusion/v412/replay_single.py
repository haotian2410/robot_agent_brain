"""Instrument R1 and graph fast lanes using the same real JEV and UD parse.

Camera inputs are prior RGB-only inventories, never fixture annotations.
Cases entering full planning are recorded as abstentions here, not guessed.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import sys
from collections import Counter
from pathlib import Path
from time import perf_counter

from PIL import Image

from robot_agent_brain.application import BrainApplication
from robot_agent_brain.config import BrainConfig
from robot_agent_brain.semantic_planning.camera import CameraProbe
from robot_agent_brain.semantic_planning.engine import Engine
from robot_agent_brain.semantic_planning.frame import request_scope
from robot_agent_brain.semantic_planning.parser import Abstain
from robot_agent_brain.semantic_planning.proximity import resolve
from robot_agent_brain.v4.light import normalize
from robot_agent_brain.v4.vision import compile_preview
from robot_agent_brain.web.gateway import durable_json
from robot_agent_brain.world.planning import plan
from robot_agent_brain.world.store import WorldStore

ROOT = Path(__file__).resolve().parents[3]
REGRESSION = ROOT / "var/integration-r1/20261228-0047/regression"
ROBOT = "fixture"
V45 = ROOT.parent / "robot_agent_brain/var/fusion-v45"
EVAL = V45 / "20261226-225315"
ABSENCE = V45 / "20261227-002752"
os.environ["R"] = str(EVAL)
sys.path.insert(0, str(ROOT / "scripts/fusion/v45"))
from protocol45 import match_local


def load(file):
    return json.loads(file.read_bytes())


class Deferred(Exception):
    pass


class NoGeneration:
    def _call(self, stage, *_a, **_kw):
        assert stage == "task_skills"
        raise Deferred()


class SharedParse:
    """A/B measurements share only frozen first-stage parsing on identical text."""

    def __init__(self, engine):
        self.engine = engine
        self.ground = engine.ground
        self.key = None

    def parse(self, text, trace, *, visual):
        if (text, visual) != self.key:
            self.key = text, visual
            self.trace = {}
            try:
                self.value = self.engine.parse(text, self.trace, visual=visual)
            except Abstain as error:
                self.value = str(error)
        trace.update(copy.deepcopy(self.trace))
        if isinstance(self.value, str):
            raise Abstain(self.value)
        return copy.deepcopy(self.value)


def read_cases():
    for record in json.loads((ABSENCE / "probes/absence.json").read_bytes()):
        for mode, f in record["modes"].items():
            name = "absence-" + mode + "-" + record["id"]
            prev = load(ABSENCE / "review_points/final/direct" / (name + ".json"))
            obs = load(Path(prev["proof"]) / "objects.json")
            assert (
                prev["sha"] == hashlib.sha256(Path(f["image"]).read_bytes()).hexdigest()
            )
            assert prev["text"] == record["text"]
            yield record, mode, dict(obs["observation"], objects=obs["objects"]), prev
    truth = EVAL / "single_task/eval.jsonl"
    assert (
        hashlib.sha256(truth.read_bytes()).hexdigest()
        == load(EVAL / "single_task/cases_frozen.json")["splits"]["eval"]
    )
    for line in truth.read_text().splitlines():
        record = json.loads(line)
        for mode, f in record["modes"].items():
            sha = hashlib.sha256(Path(f["image"]).read_bytes()).hexdigest()
            if mode == "sim_truth":
                obs = {"objects": f["objects"], "observation_id": sha}
            else:
                obs = load(
                    V45 / "20261226-234132/round2/frames" / sha / "observation.json"
                )
                assert obs["image_sha256"] == sha and not obs["local"]
            yield record, mode, obs, None


def old_lane(engine, mode, text, obs, arms):
    trace = {}
    try:
        if mode == "sim_truth":
            gate, tokens = engine.parse(text, trace, visual=False)
            if gate["lane"] != "robot":
                raise Abstain("routed_" + gate["lane"])
            task = gate["operation"]
            params = engine.ground(task, text, tokens, obs, arms, trace, visual=False)
            ir = normalize(
                resolve(params, obs["objects"], text, truth=True),
                task,
                obs["objects"],
                arms,
                text,
            )
        else:
            camera = CameraProbe(engine, {"observation_id": obs["observation_id"]})
            trace = camera.trace
            task = camera.probe(text)
            if task == "standard":
                raise Abstain(trace.get("reason", "standard"))
            ir = camera.fill(text, task, obs, arms)
            if camera.unlocated:
                return {"accepted": True, "task": task, "review": True, "trace": trace}
            if not ir:
                raise Abstain(trace.get("reason", "fallback"))
        rows, _, _ = compile_preview(ir, obs["objects"], arms)
        return {
            "accepted": len(rows) == 1,
            "task": task,
            "trace": trace,
            "commands": rows,
        }
    except (Abstain, ValueError, LookupError) as err:
        return {"accepted": False, "reason": str(err), "trace": trace}


def observe(db, mode, obs, arms, wid):
    db.ensure(wid, mode)
    obj = [
        dict(
            local_id=x["id"],
            **{
                k: x[k]
                for k in (
                    "kind",
                    "label",
                    "color",
                    "support",
                    "bbox_2d",
                    "open_state",
                    "surfaces",
                    "aliases",
                )
                if k in x
            },
        )
        for x in obs["objects"]
    ]
    changes = {
        "observation_id": obs["observation_id"],
        "camera_id": 1,
        "image_size": obs["image_size"],
        "objects": obj,
        "image_ref": obs["image_sha256"],
        "region_id": "workarea",
    }
    event = {
        "robot_id": ROBOT,
        "base_revision": 0,
        "event_id": "observation",
        "event_type": "observation",
        "source": "brain",
        "changes": changes,
    }
    db.apply(wid, event)
    db.apply(
        wid,
        {
            "robot_id": ROBOT,
            "base_revision": 1,
            "event_id": "hands",
            "event_type": "hands_confirmed",
            "source": "control",
            "changes": {"hands": {f"arm{i + 1}": None for i in range(arms)}},
        },
    )
    return db.snapshot(wid)


def graph_lane(engine, folder, mode, text, snapshot, arms, image):
    try:
        with request_scope(engine, None, {}, mode):
            result = plan(
                model=NoGeneration(),
                folder=folder,
                instruction=text,
                snapshot=snapshot,
                robot_id=ROBOT,
                arms=arms,
                memory=[],
                mode=mode,
                images=[image],
                request_id=folder.name,
            )
        assert not result["executed"] and not result["dispatchable"]
        commands = result.get("handoff", {}).get("commands", [])
        return {
            "accepted": len(commands) == 1,
            "task": commands[0]["skill_name"] if commands else None,
            "result": result,
            "commands": commands,
            "reason": result.get("reason", result.get("status")),
        }
    except Deferred:
        probe = folder / "semantic.json"
        return {
            "accepted": False,
            "reason": "full_planner",
            "exit_detail": (load(probe).get("reason") if probe.exists() else None),
        }


def graph_values(data, snap):
    if not data["accepted"]:
        return {}
    command = data["commands"][0]
    v = command["parameters"]
    ids = {x["entity_id"]: x["last_observation"]["local_id"] for x in snap["entities"]}
    result = {"arm": command["arm"]}
    if command["skill_name"] == "PickAndPlace":
        s, d = v["PickUp"], v["PlaceOn"]
        result.update(
            s=ids.get(s["entity_id"]),
            d=ids.get(d["entity_id"]),
            m=d.get("placement_mode"),
            r=d.get("relation"),
            desc=d.get("description"),
        )
        if d.get("reference_id") is not None:
            result["reference"] = ids.get(d["reference_id"])
    else:
        result.update(s=ids.get(v["entity_id"]), layer=v.get("layer"))
    return result


def errors(record, mode, obs, prev, data, vals):
    if not data["accepted"]:
        return [data.get("reason") or "not_accepted"]
    if prev:
        baseline = load(Path(prev["proof"]) / "task.review.json")["commands"][0]
        missing = {k for k, v in prev["bindings"].items() if v == "unresolved"}
        errs = []
        if data["task"] != baseline["skill_name"]:
            return ["task"]
        for k, key in (("s", "PickUp"), ("d", "PlaceOn")):
            old = baseline["parameters"][key]
            if (vals.get(k) is None) != (k in missing):
                errs.append("mismatch_" + k)
            if vals.get(k) != old["target"]:
                errs.append("id_" + k)
            if "trace" in data:
                semantic = data["trace"]["robot_slots"]["operands"][k]
            else:
                role = data["commands"][0]["parameters"][key]
                if k in missing and not role.get("needs_localization"):
                    errs.append("localization")
                semantic = role.get("target_semantics", {})
            if k in missing and semantic.get("name") != old["target_semantics"]["name"]:
                errs.append("name_" + k)
        if vals.get("r") != baseline["parameters"]["PlaceOn"]["relation"]:
            errs.append("direction")
        return errs
    if data["task"] != record["task"]:
        return ["task"]
    expected = record["modes"][mode]["expected"]
    if (
        expected.get("r") == "near"
        and vals.get("m") == "visual"
        and vals.get("desc") == record["text"]
        and vals.get("d") is not None
        and vals.get("reference") is not None
        and vals["d"] != vals["reference"]
    ):
        # The reference object and the actual support area must stay distinct.
        vals = dict(vals, d=vals["reference"], m="relation", r="near")
    lookup = {
        o["id"]: o["id"]
        if mode == "sim_truth"
        else match_local(o, record["modes"][mode]["objects"])
        for o in obs["objects"]
    }
    wrong = []
    for k, v in expected.items():
        # Point-only handoff keeps the entire instruction, never guesses a layer.
        if expected.get("m") == "visual" and k in ("layer", "r"):
            if vals.get("desc") != record["text"] and "desc" not in wrong:
                wrong.append("desc")
            continue
        got = vals.get(k)
        if k in ("s", "d"):
            got = lookup.get(got)
        if k == "r" and v == "near" and got in ("left", "right", "front", "behind"):
            continue
        if got != v:
            wrong.append(k)
    return wrong


def one(e, db, home, c, mode, obs, prev):
    ident = mode + "-" + c["id"]
    folder = home / ident
    folder.mkdir(parents=True, exist_ok=True)
    text = c["text"]
    f = c["modes"][mode]
    arms = f["arms"]
    snapshot = observe(db, mode, obs, arms, ident) if mode != "sim_truth" else None
    with Image.open(f["image"]) as source:
        image = source.convert("RGB")
    shared = SharedParse(e)
    t0 = perf_counter()
    if snapshot:
        data = graph_lane(shared, folder, mode, text, snapshot, arms, image)
        assert db.snapshot(ident) == snapshot
        ms = round((perf_counter() - t0) * 1000, 3)
        vals = graph_values(data, snapshot)
    with request_scope(shared, None, {}, mode if mode != "sim_truth" else "real"):
        old = old_lane(shared, mode, text, obs, arms)
    original = old["trace"].get("parameters", {})
    if not snapshot:
        ms = round((perf_counter() - t0) * 1000, 3)
        vals = original
        data = old
    wrong = errors(c, mode, obs, prev, data, vals)
    prior = errors(c, mode, obs, prev, old, original)
    result = {
        "suite": "absence" if prev else "single_" + mode,
        "id": ident,
        "input": text,
        "passed": not wrong,
        "detail": ", ".join(wrong) or ("语义待定位一致" if prev else "参数匹配"),
        "ms": ms,
        "source": f"single/{ident}/result.json",
        "r1_passed": not prior,
        "r1_errors": prior,
        "accepted": data["accepted"],
        "mode": mode,
        "category": c.get("category"),
        "values": vals,
    }
    durable_json(
        folder / "result.json",
        {
            "summary": result,
            "current": data,
            "previous": old,
            "observation_id": obs["observation_id"],
            "image_path": f["image"],
            "want": f.get("expected"),
            "comparison_source": prev and prev["proof"],
        },
    )
    return result


def run(args):
    path = args.out.resolve() / "single"
    path.mkdir(parents=True, exist_ok=True)
    config = BrainConfig.load(
        REGRESSION / "profile.json",
        overrides={
            "output_dir": str(path),
            "execution_workspace_root": str(path / "no-control"),
            "fusion_evidence_dir": path / "traces",
            "base_url": "http://127.0.0.1:1/v1",
        },
        environ={},
    )
    assert not config.execution_enabled
    db = WorldStore(path / "world.sqlite3")
    code = ROOT / "src/robot_agent_brain"
    durable_json(
        path / "code.json",
        {
            str(f.relative_to(ROOT)): hashlib.sha256(f.read_bytes()).hexdigest()
            for sub in ("world", "semantic_planning")
            for f in sorted((code / sub).glob("*.py"))
        },
    )
    e = Engine(BrainApplication(config, provider=NoGeneration()))
    cases = []
    try:
        for c, mode, obs, prev in read_cases():
            if args.ids and c["id"] not in args.ids:
                continue
            row = one(e, db, path, c, mode, obs, prev)
            cases.append(row)
            print(row["id"], row["detail"], row["ms"], row["r1_errors"], flush=True)
    finally:
        e.close()
    durable_json(path / "results.json", cases)
    for suite in sorted({row["suite"] for row in cases}):
        rows = [r for r in cases if r["suite"] == suite]
        print(
            suite,
            len(rows),
            sum(r["accepted"] for r in rows),
            sum(r["passed"] for r in rows),
            sum(r["r1_passed"] for r in rows),
            Counter(r["detail"] for r in rows),
        )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("out", type=Path)
    p.add_argument("--ids", nargs="*")
    run(p.parse_args())
