"""Test a second utterance after restoring a simulated, confirmed first turn.

Only the preceding pose, grip and conversation are fixtures. The next turn runs
the V3 entry point, router, U, binding, command validation and memory writer.
By default all model responses use MockTransport. --url enables local Qwen.
There is no gateway, simulator, hardware or command dispatch in this tool.
"""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace
import time

import httpx

from robot_agent_brain.adapters.local_scene_platform import LocalScenePlatform
from robot_agent_brain.asset_name_normalization import canonical_name
from robot_agent_brain.context_v3.contracts import TurnFact
from robot_agent_brain.context_v3.journal import capture, finish
from robot_agent_brain.context_v3.projection import hand_state, present
from robot_agent_brain.contracts.asset_catalog import AssetCatalogSnapshot, CatalogAsset
from robot_agent_brain.contracts.scene import parse_scene_document
from robot_agent_brain.models.fusion_roles import VERSION
from robot_agent_brain.models.qwen_http import QwenHTTPProvider
from robot_agent_brain.pipeline import BrainPipeline
from robot_agent_brain.response_language import responding_in
from robot_agent_brain.scene.component_access import SceneIndex
from robot_agent_brain.session.brain_session import BrainSession
from robot_agent_brain.session.conversation_memory import ConversationTurn
from robot_agent_brain.session.execution_checkpoint import bind, verified_grasp
from robot_agent_brain.session.fusion_memory import Confirmed, GoalMemory
from robot_agent_brain.session.store import SessionStore
from robot_agent_brain.web.gateway import durable_json
from robot_agent_brain.web.protocol import StartTask, digest, loopback_url
from robot_agent_brain.web.service import AgentService


@dataclass(frozen=True)
class Case:
    preset: str
    previous: str
    previous_object: int
    current: str
    expected: tuple[int, int]

    @property
    def pour(self):
        return self.preset == "06"


CASES = {
    "C05": Case("03", "把香蕉放进篮子", 8, "苹果也放进去", (7, 12)),
    "C06": Case("06", "拿起杯子", 15, "倒水", (10, 15)),
    "C11": Case("03", "把苹果放进篮子", 7, "改把它放进托盘里", (7, 13)),
    "C06-explicit": Case("06", "拿起杯子", 15, "把瓶子里的水倒进刚才的杯子", (10, 15)),
}
CORE = ("C05", "C06", "C11")
ROOT = Path(__file__).resolve().parents[2]


class PresetCatalog:
    """Read-only names and aliases from the supplied preset, without a live OLS."""
    typed_namespaces = True

    def __init__(self, scene, aliases):
        index = SceneIndex(scene)
        self.by_ref = {}
        items = {}
        for obj in index.semantic_objects():
            oid = obj.object_id_in_scene
            ref = index.metadata_ref(oid)
            if not ref or index.metadata_type(oid) != "model":
                continue
            semantic = index.semantic(oid)
            name = canonical_name(semantic.semantic_name, aliases)
            self.by_ref[ref] = semantic
            items[ref] = CatalogAsset(asset_key="model:" + ref.split("/")[-1], name=name,
                metadata_ref=ref, category=semantic.category,
                aliases=tuple(key for key, value in aliases.items() if value == name))
        self.snapshot = AssetCatalogSnapshot.from_items(list(items.values()), [])

    def resolve(self, ref, kind="model"):
        if kind != "model":
            raise KeyError(ref)
        return self.by_ref[ref]

    def catalog_snapshot(self, **_):
        return self.snapshot


def fixture(case, presets, owner):
    """Materialize only the first turn. No plan is converted to a confirmation."""
    raw = json.loads((presets / (case.preset + ".json")).read_text())
    original = digest(parse_scene_document(raw).view)
    objects = {o["object_id_in_scene"]: {c["component_type"]: c["properties"] for c in o["components"]}
               for o in raw["objects"]}
    obj = objects[case.previous_object]
    if case.pour:
        obj["Transform"]["position"][2] += .18
        obj["Semantic"].pop("support", None)
    else:
        obj["Transform"]["position"] = objects[12]["Transform"]["position"][:]
        obj["Transform"]["position"][2] += .02
        obj["Semantic"]["support"] = 12
    raw["scene_version"] += 1
    scene = parse_scene_document(raw).view
    aliases = json.loads((ROOT / "config/webeditor_aliases.json").read_text())
    catalog = PresetCatalog(scene, aliases)
    pipeline = BrainPipeline(None, catalog, aliases=aliases, context_mode="v3")
    session = BrainSession(scene, pipeline, LocalScenePlatform())
    expected = {10: "bottle", 15: "mug"} if case.pour else {7: "apple", 8: "banana", 12: "basket", 13: "tray"}
    if any(present(session, owner, [oid]).kinds != (name,) for oid, name in expected.items()):
        raise ValueError("unexpected_preset_identity")
    token = "fixture-" + owner
    if case.pour:
        session.holding_by_arm = {"arm1": None, "arm2": 15}
        grip = dict(schema_version=1, source_request_id=token, source_scene_id=scene.scene_id,
                    robot_object_id=3, gripper_object_id=13, held_object_id=15,
                    confirmation={"source": "fixture_only", "confirmed": True})
        snapshot = dict(schema_version=2, source_request_id=token, arms={"arm1": None, "arm2": grip})
        session.execution_checkpoint = bind(snapshot, scene, token, None, session.holding_by_arm)
    focus = present(session, owner, [case.previous_object])
    roles = (dict(focus=focus, target=focus) if case.pour else
             dict(focus=focus, source=focus, destination=present(session, owner, [12])))
    fact = TurnFact(instruction=case.previous, outcome="simulation_completed",
                    operations=["grasp" if case.pour else "pick_and_place"], roles=roles)
    session.dialogue.last_entity_ids = list(focus.ids)
    session.dialogue.accepted_utterances = [case.previous]
    session.conversation_memory.upsert_turn(ConversationTurn(
        turn_id=token, session_id=owner, sequence=1, raw_user_text=case.previous,
        effective_instruction=case.previous, final_outcome=fact.outcome, executed=True,
        final_stage="fixture_only", context_facts=[fact]))
    session.conversation_memory.goals = GoalMemory(goal_id=token, original_goal=case.previous,
        current_goal=case.previous, completed_domain="robot_task", lifecycle="completed",
        confirmed=Confirmed(source_turn=token, scene_id=scene.scene_id, version=scene.scene_version,
            sub_version=scene.scene_sub_version, digest=digest(scene), focus=list(focus.ids),
            hands=hand_state(session), transaction_ids=[], completed_steps=[case.previous]))
    return session, dict(source="injected_fixture_only", preset=case.preset, preset_digest=original,
                         instruction=case.previous, changed_object=case.previous_object,
                         position=obj["Transform"]["position"], support=obj["Semantic"].get("support"),
                         hands=hand_state(session), scene_digest=digest(scene), catalog=catalog.snapshot.revision)


def mock_transport(case):
    """Canned HTTP replies only. No service calls or bypass of the model parsers."""
    source, dest = case.expected
    if case.pour:
        text, refs = "把瓶子里的水倒进杯子", {"confirmed.held_arm2": "destination"}
        nouns = [("bottle", "瓶子"), ("mug", "杯子")]
    elif dest == 12:
        text, refs = "把苹果放进篮子", {"previous.destination": "destination"}
        nouns = [("apple", "苹果"), ("basket", "篮子")]
    else:
        text, refs = "把苹果放进托盘", {"previous.source": "source"}
        nouns = [("apple", "苹果"), ("tray", "托盘")]
    op = {"op": "pour_water" if case.pour else "pick_and_place", "sr": "s", "ds": "d", "dp": []}
    if not case.pour:
        op["pt"] = {"ki": "container_interior", "rl": "inside"}
    atoms = [("approach", source), ("pick", source), ("lift_up", None), ("retreat", source),
             ("approach", dest), ("put", dest), ("retreat", dest)]
    replies = {
        "context_decomposition": {"intent": "follow_up", "steps": [
            {"source_text": case.current, "instruction": text, "references": refs}]},
        "routes": {"r": "1R"},
        "task_understanding": {"v": VERSION, "s": "accepted", "k": "robot_task", "o": [op],
            "e": [dict(id=role, n=name, c="object", al=[word], ct=1)
                  for role, (name, word) in zip(("s", "d"), nouns)]},
        "skill_planning": {"commands": [dict(command_id=str(i), skill_name=skill,
            parameters={} if oid is None else {"target": oid}) for i, (skill, oid) in enumerate(atoms, 1)]},
    }
    def answer(request):
        stage = json.loads(request.content)["response_format"]["json_schema"]["name"]
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
            "message": {"content": json.dumps(replies[stage], ensure_ascii=False)}}]})
    return httpx.MockTransport(answer)


def run_turn(case, owner, store, session, provider):
    """Use real session checks, with a local metadata platform and no execution port."""
    def save(key):
        store.save(key, session, revision=2)
    app = SimpleNamespace(provider=provider, store=store, get_session=lambda _: session, _save_session=save)
    config = SimpleNamespace(context_mode="v3", conversation_recovery_enabled=True,
                             conversation_recovery_max_failed_user_turns=5, execution_enabled=False)
    service = SimpleNamespace(app=app, config=config, progress={})
    req = StartTask(command=case.current, language="zh-CN", sessionID=owner, browserID="fixture",
                    clientRequestID=owner + "-followup", scene=session.scene, sceneDigest=digest(session.scene))
    session.fusion_context = {"predictions": []}
    detail = {}
    with responding_in(req.language):
        effective = AgentService._maybe_recover(service, session, req)
        run = session.fusion_context["cd"]
        if isinstance(effective, str):
            req.command = effective
            run.verify(session, session.scene)
            steps = AgentService.decomposition(service, req, session)
            if len(steps) != 1 or steps[0].kind != "robot_task" or run.prefix:
                raise ValueError("expected_one_new_robot_segment")
            if run.start(session, 1) is not None:
                raise ValueError("unexpected_reuse_of_completed_turn")
            turn = run.current.turn = session.pipeline.understand_turn(
                effective, scene=session.scene, dialogue=session.dialogue, step_kind="robot_task",
                resolved_roles=run.current.refs)
            detail.update(grants={key: list(p.ids) for key, p in run.current.refs.items()},
                          turn=turn.model_dump(mode="json", exclude_none=True))
            if turn.status == "accepted":
                result = session.process_turn(req.clientRequestID, turn)
                capture(session, result)
                detail.update(planner=result.planner_used,
                              grounded=result.grounded_task.model_dump(mode="json", exclude_none=True))
                plan = result.commands.model_dump(mode="json", exclude_none=True)
                session.fusion_context["predictions"].append(dict(
                    request_id=req.clientRequestID, goal=effective, route="robot_task",
                    planned_commands=plan["commands"], outcome_before_dispatch="plan_ready"))
                response = dict(outcome="plan_ready", executed=False, plan=plan)
            else:
                response = dict(outcome=turn.status.value, executed=False,
                                clarification_question=turn.clarification_question)
            finish(session, response)
        else:
            response = effective
        meta = AgentService._record_conversation_turn(service, req, 2, response, req.sceneDigest, False,
                                                       raw_user_command=case.current)
        if not meta:
            raise RuntimeError(str(service.progress))
    return dict(**detail, response=response, conversation=meta, cd=run.trace(),
                before=run.snapshot.memory, pages=provider.last_decomposition_pages)


def check_plan(case, detail):
    """Check the actual grounded identities and final commands independently."""
    source, dest = case.expected
    issues = []
    plan = detail["response"].get("plan") or {}
    commands = plan.get("commands", [])
    kinds = [c["skill_name"] for c in commands]
    grounded = detail.get("grounded", {})
    bindings = {e["entity_id"]: e["scene_object_id"] for e in grounded.get("entities", [])}
    ops = grounded.get("operations", [])
    expected_op = "pour_water" if case.pour else "pick_and_place"
    if [(op["task_type"], bindings.get(op.get("source")), bindings.get(op.get("destination")))
            for op in ops] != [(expected_op, source, dest)]:
        issues.append("wrong_grounding_or_replay")
    # The C+D source may be encoded as target for a one-action transfer.
    # The decisive check is the exact pin on the corresponding U entity.
    role = "source" if case.previous_object == source else "destination"
    expected_ids = [source if role == "source" else dest]
    pins = {ent["entity_id"]: ent.get("scene_object_ids", [])
            for ent in detail["turn"]["task_intent"]["entities"]}
    if (expected_ids not in detail.get("grants", {}).values()
            or len(ops) != 1 or pins.get(ops[0].get(role)) != expected_ids):
        issues.append("missing_or_wrong_instance_grant")
    if case.pour:
        if kinds != ["PickUp", "Pour", "PlaceOn"]:
            issues.append("unexpected_pour_sequence")
        else:
            pick, pour, put = commands
            if (pick["arm"] != "arm1" or pick["parameters"]["target"] != source
                    or pour["pouring_arm"] != "arm1" or pour["receiving_arm"] != "arm2"
                    or (pour["parameters"]["source"], pour["parameters"]["target"]) != case.expected
                    or pour["depends_on"] != [pick["command_id"]] or put["arm"] != "arm1"
                    or put["parameters"]["target"] != source or put["depends_on"] != [pour["command_id"]]
                    or put["parameters"].get("return_to_pickup") != pick["command_id"]):
                issues.append("wrong_held_arm_or_pour")
    elif kinds == ["PickAndPlace"]:
        params = commands[0]["parameters"]
        if (params["PickUp"]["target"], params["PlaceOn"]["target"]) != case.expected:
            issues.append("wrong_transfer_or_replay")
    elif kinds in (["approach", "pick", "lift_up", "retreat", "approach", "put", "retreat"],
                   ["approach", "pick", "lift_up", "approach", "put", "retreat"]):
        # A custom approach or retreat keeps the validated atomic sequence.
        if (commands[1]["parameters"]["target"], commands[-2]["parameters"]["target"]) != case.expected:
            issues.append("wrong_transfer_or_replay")
    else:
        issues.append("unexpected_transfer_sequence")
    return issues


def evaluate(case, row, restored, folder):
    """A clarification with no commands is reported separately from a correct plan."""
    issues = []
    fixture_state = row["fixture"]
    calls = row["calls"]
    counts = Counter(c["stage"] for c in calls)
    for call in calls:
        stage = call["stage"]
        path = folder / "diagnostics" / stage / (call["request_id"] + ".json")
        if not path.is_file() or call.get("evidence_error"):
            issues.append("missing_call_evidence")
            continue
        if stage in {"context_decomposition", "task_understanding"}:
            request = json.loads(path.read_text())["request"]
            payload = json.loads(request["messages"][-1]["content"])
            if stage == "task_understanding" and set(payload) != {"instruction", "step_references"}:
                issues.append("unexpected_robot_input")
            if stage == "context_decomposition" and (
                    payload.get("current_input") != case.current or payload["memory"] != row["before"]):
                issues.append("unexpected_cd_input")
    if counts["context_decomposition"] == 0 or set(counts) - {
            "context_decomposition", "decision_router", "task_understanding", "skill_planning"}:
        issues.append("unexpected_model_stages")
    if (row["before"]["completed_steps"] != [case.previous] or row["before"]["remaining_steps"]
            or row["before"]["task_status"] != "completed"):
        issues.append("lost_completed_step")
    if digest(restored.scene) != fixture_state["scene_digest"] or hand_state(restored) != fixture_state["hands"]:
        issues.append("planning_changed_confirmed_facts")
    if case.pour and not verified_grasp(restored):
        issues.append("lost_grip")
    if restored.dispatched_requests or restored.pending_execution_request or row["response"].get("executed"):
        issues.append("unexpected_dispatch")
    outcome = row["response"]["outcome"]
    if outcome == "plan_ready":
        if counts["decision_router"] != 1 or not counts["task_understanding"]:
            issues.append("missing_router_or_understanding")
        if (case.pour and counts["skill_planning"]) or (not case.pour and not counts["skill_planning"]):
            issues.append("unexpected_planner_path")
        if row["response"]["plan"]["scene_digest"] != fixture_state["scene_digest"]:
            issues.append("wrong_plan_snapshot")
        if (restored.conversation_memory.goals.lifecycle != "planned"
                or len(restored.conversation_memory.pending_context) != 1):
            issues.append("proposal_not_retained")
        issues.extend(check_plan(case, row))
    elif outcome == "clarification_required" and not row["response"].get("plan"):
        if restored.exported_commands or counts["skill_planning"]:
            issues.append("commands_despite_clarification")
        elif not issues:
            return "safe_clarification", []
    else:
        issues.append("unexpected_outcome")
    return ("failed" if issues else "passed"), issues


def exercise(case, owner, presets, out, provider):
    session, prior = fixture(case, presets, owner)
    store = SessionStore(out / "sessions")
    with store.lock(owner):
        store.save(owner, session, revision=1)
        durable_json(out / "initial_state.json", store.load(owner).model_dump(mode="json"))
        pipeline = BrainPipeline(provider, session.pipeline.assets, aliases=session.pipeline.aliases,
                                 planner_mode="qwen", skill_planning_provider=provider, context_mode="v3")
        session = store.restore(store.load(owner), BrainSession(None, pipeline, LocalScenePlatform()))
        if digest(session.scene) != prior["scene_digest"] or hand_state(session) != prior["hands"]:
            raise ValueError("fixture_restore_mismatch")
        if case.pour and not verified_grasp(session):
            raise ValueError("fixture_grip_unconfirmed")
        row = dict(fixture=prior, current=case.current, expected_pair=list(case.expected))
        row.update(run_turn(case, owner, store, session, provider), calls=provider.calls)
        restored = store.restore(store.load(owner), BrainSession(None, pipeline, LocalScenePlatform()))
        row["verdict"], row["issues"] = evaluate(case, row, restored, out)
        return row


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--presets", required=True, type=Path, help="Directory with 03.json and 06.json")
    parser.add_argument("--out", required=True, type=Path, help="New directory for private checkpoints and evidence")
    parser.add_argument("--case", action="append", choices=tuple(CASES), help="Default C05, C06, C11")
    parser.add_argument("--repeat", type=int, default=1)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--url", type=loopback_url, help="Use a local Qwen endpoint, including /v1")
    mode.add_argument("--stub", action="store_true", help="No network. Stub only the HTTP responses (default)")
    parser.add_argument("--model", help="Qwen model ID. Default reads /models on --url")
    parser.add_argument("--router-url", type=loopback_url)
    parser.add_argument("--router-model", default="Qwen3-0.6B")
    parser.add_argument("--router-weights", type=Path)
    args = parser.parse_args(argv)
    if args.repeat < 1 or args.case and len(set(args.case)) != len(args.case):
        parser.error("Use a positive repeat count and distinct cases.")
    if bool(args.url) != bool(args.router_url) or args.router_weights and not args.url:
        parser.error("Supply --url and --router-url together for local inference.")
    mode = "local_qwen" if args.url else "stub"
    model = "stub"
    if args.url:
        model = args.model
        if not model:
            with httpx.Client(trust_env=False, timeout=15) as client:
                response = client.get(args.url + "/models")
                response.raise_for_status()
                model = response.json()["data"][0]["id"]
    args.out.mkdir(parents=True, exist_ok=False)
    runs = []
    for repetition in range(1, args.repeat + 1):
        for key in args.case or CORE:
            case = CASES[key]
            owner = f"{key}-{repetition:02}"
            folder = args.out / owner
            folder.mkdir()
            start = time.perf_counter()
            transport = None if args.url else mock_transport(case)
            with httpx.Client(transport=transport, trust_env=False, timeout=180) as client:
                provider = QwenHTTPProvider(args.url or "http://127.0.0.1:8080/v1", model, client=client,
                    timeout=180, planner_max_completion_tokens=4096, fusion_evidence_dir=folder / "diagnostics",
                    fusion_router_url=args.router_url or "http://127.0.0.1:8100/v1",
                    fusion_router_model=args.router_model, fusion_router_weights=args.router_weights)
                provider.fusion_router.client = client
                with provider.web_task(owner + "-followup"):
                    try:
                        row = exercise(case, owner, args.presets, folder, provider)
                    except Exception as exc:
                        row = dict(verdict="failed", issues=[getattr(exc, "code", type(exc).__name__)],
                                   error=str(exc), current=case.current, calls=provider.calls,
                                   pages=provider.last_decomposition_pages)
            row.update(case=key, repetition=repetition, mode=mode, model=model, seconds=time.perf_counter()-start)
            durable_json(folder / "result.json", row)
            report = dict(run=owner, verdict=row["verdict"], issues=row["issues"],
                          outcome=row.get("response", {}).get("outcome"), seconds=row["seconds"],
                          stages=dict(Counter(c["stage"] for c in row["calls"])))
            print(json.dumps(report, ensure_ascii=False), flush=True)
            runs.append(report)
    totals = dict(Counter(item["verdict"] for item in runs))
    durable_json(args.out / "summary.json", {
        "mode": mode, "model": model, "first_turn": "fixture_only", "second_turn": "plan_only",
        "script_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
        "catalog": "preset_metadata_and_webeditor_aliases", "atomic_prompt": "bundled",
        "router_model": args.router_model if args.url else "stub",
        "router_weights_sha256": sha256(args.router_weights.read_bytes()).hexdigest() if args.router_weights else None,
        "totals": totals, "runs": runs})
    return int(totals.get("passed", 0) != len(runs))


if __name__ == "__main__":
    raise SystemExit(main())
