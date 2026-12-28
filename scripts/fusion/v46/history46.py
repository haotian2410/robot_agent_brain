"""Replay recorded prestates offline. No historical write or model response is used as a feature."""

from paths46 import ROOT, HISTORY, lines, ms, read, digest
from service46 import Lab
from runtime46 import Engine, Abstain, reason
from bench46 import store, existing, warm
from robot_agent_brain.web.protocol import validate_web_scene
from protocol45 import mock_clear
from seal46 import check
import time


def prepare(row, prev):
    source = HISTORY / row["source"]
    for name, sha in row["files"].items():
        if digest((source / name).read_bytes()) != sha:
            raise ValueError("stale history")
    path = source / "before_scene.json"
    if not path.exists():
        status = read(source / "task_result.json")
        if status["status"] != "skipped" or prev is None:
            raise ValueError("missing historical evidence")
        path = HISTORY / prev["source"] / "scene.json"
        if digest(read(path)) != digest(read(source / "scene.json")):
            raise ValueError("skip not unchanged")
    return path


def run(root=ROOT / "primary/history", engine_type=Engine):
    check()
    lab = Lab(root / "scratch")
    engine = engine_type(lab.svc.app)
    warm(engine, lab, root)
    prior = {}
    for j, row in enumerate(lines(ROOT / "inputs/history.jsonl"), 1):
        case = tuple(row["case"])
        prev = prior.get(case)
        path = prepare(row, prev)
        target = root / "records" / (row["id"] + ".json")
        before = read(path)
        key = digest([row["text"], before, row["turn"]])
        prior[case] = row
        if existing(target, key):
            continue
        trace = {"lane": "full"}
        text = row["text"]
        start = time.perf_counter()
        candidate = before
        try:
            # A skipped turn did not have a new authorized site. Keep it blocked, and
            # log text-only classifier information for independent diagnostics.
            if "before_scene.json" not in row["files"]:
                trace["shadow_gate"] = engine.heads(text)
                raise Abstain("blocked_prior_step")
            if prev and prev["outcome"] in ("failed", "clarification_required", ""):
                raise Abstain("pending_goal_or_unconfirmed_result")
            sc = validate_web_scene(before)
            gate, tokens = engine.parse(text, trace)
            if gate["lane"] == "edit":
                turn, _, candidate = engine.edit(text, gate["operation"], tokens, sc, trace)
                trace.update(lane="edit", operation=gate["operation"])
            elif gate["lane"] == "robot":
                if not sc.objects:
                    raise Abstain("platform_required")
                obs, ids, arms = engine.scene_table(sc)
                trace.update(local_to_scene=ids)
                if arms not in (1, 2):
                    raise Abstain("unsupported_robot_count")
                if prev and "robot_task" in prev["route"]:
                    raise Abstain("missing_hand_receipt")
                # Module-only diagnostic. Historic controller calls are never replayed.
                engine.robot(
                    text, gate["operation"], tokens, obs, arms, trace, mock_clear(obs, arms), geometry=True
                )
                trace.update(lane="robot", operation=gate["operation"])
            else:
                raise Abstain(gate.get("reason") or "not_fast")
        except (Abstain, ValueError, LookupError) as e:
            trace.update(reason=reason(e), detail=str(e)[:250])
            if reason(e) == "capability_recolor_unsupported":
                trace["lane"] = "diagnostic"
        rec = dict(
            id=row["id"],
            text=text,
            route=trace,
            ms=ms(start),
            before_path=str(path),
            before_sha=digest(before),
            after=candidate if candidate != before else None,
            commits=0,
            private_preview=True,
        )
        store(target, key, rec)
        if j % 50 == 0:
            print("historical", j, flush=True)
    engine.close()
    lab.close()


if __name__ == "__main__":
    run()
