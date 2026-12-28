"""The speculative branch never owns a lease or a second attempt at execution."""

from types import SimpleNamespace as NS

import pytest
from test_context_v3_safety_audit import grasp, session

from robot_agent_brain.context_v3.manifest import direct, entry
from robot_agent_brain.context_v3.manifest.view import build
from robot_agent_brain.contracts.commands_atomic import ControlTaskCommand
from robot_agent_brain.models.qwen_http import QwenProviderError
from robot_agent_brain.web.protocol import digest


def command(target=7, arm="arm1", deps=()):
    return ControlTaskCommand(
        command_id="1",
        arm=arm,
        skill_name="PickUp",
        parameters={"target": target},
        depends_on=list(deps),
    )


@pytest.fixture
def case(monkeypatch):
    s = session()
    s.sync_state = "synchronized"
    s.pending_execution_request = s.pending_conversation_turn_id = None
    s.robot_setup = s.robot_mode_lock = None
    s.platform = NS(lease_state="released")
    s.pending_step_ledger = []
    s.mode_context = dict
    req = NS(
        command="拿起苹果",
        sessionID="A",
        clientRequestID="r1",
        scene=s.scene,
        sceneDigest=digest(s.scene),
        new_task=False,
    )
    calls = []

    def probe(text):
        calls.append(("probe", text))
        return True

    def understand(text, **kwargs):
        assert kwargs["resolved_roles"] == {} and kwargs["step_kind"] == "robot_task"
        calls.append(("U", text))
        return grasp()

    def read(provider, view):
        calls.append(("CD", view.current))
        return direct.decode(
            {"intent": "new_task", "steps": [{"id": "n1", "quote": view.current}]}, view
        )

    def routes(clauses):
        calls.append(("JEV", clauses[0]))
        return ["robot_task"]

    p = NS(fusion_router=NS(direct=True), probe_direct=probe, decide_routes=routes)
    s.pipeline.v4_variant = "B"
    s.pipeline.understand_turn = understand
    s.pipeline.skill_planner = NS(last_trace=None)
    s.pipeline.process_turn = lambda *a, **kw: NS(commands=NS(commands=[command()]))
    svc = NS(
        config=NS(
            conversation_recovery_enabled=True,
            conversation_recovery_max_failed_user_turns=5,
            direct_router_weights="direct.npz",
        ),
        app=NS(provider=p),
        validate_scene=lambda scene, _: scene,
    )
    monkeypatch.setattr(entry, "read", read)
    monkeypatch.setattr(direct.SceneIndex, "arm_root_ids", lambda _: {2})
    return svc, s, req, calls


def test_speculation_has_no_activation_and_still_requires_lease(case):
    svc, s, req, calls = case
    before = s.conversation_memory.model_dump()
    assert entry.prepare(svc, s, req) == req.command
    assert calls == [("probe", req.command), ("U", req.command)]
    assert s.conversation_memory.model_dump() == before
    ctx = s.fusion_context
    assert ctx["direct_turn"] == grasp()
    with pytest.raises(ValueError, match="lease_not_verified"):
        ctx["cd"].start(s, 1)
    s.holding_object = 10
    with pytest.raises(ValueError, match="snapshot_changed"):
        ctx["cd"].verify(s, s.scene)
    direct.verify_result(ctx, NS(commands=NS(commands=[command()])))
    with pytest.raises(ValueError, match="direct_plan_changed"):
        direct.verify_result(ctx, NS(commands=NS(commands=[command(8)])))


@pytest.mark.parametrize(
    "fault",
    [
        "multiple",
        "dependencies",
        "ambiguous",
        "unresolved",
        "category",
        "truncated",
        "target_missing",
        "mechanism",
    ],
)
def test_at_most_one_fallback(case, fault, monkeypatch):
    svc, s, req, calls = case

    def dry(*a, **kw):
        if fault in ("ambiguous", "target_missing"):
            raise ValueError(
                "grounding_missing: item"
                if fault == "target_missing"
                else "grounding_ambiguous"
            )
        if fault == "mechanism":
            raise ValueError("access_precondition")
        cmds = [command(), command(8)] if fault == "multiple" else [command(deps=["0"])]
        return NS(commands=NS(commands=cmds))

    s.pipeline.process_turn = dry
    if fault in ("unresolved", "category", "truncated"):
        original = s.pipeline.understand_turn

        def bad(text, **kwargs):
            turn = original(text, **kwargs)
            if fault == "truncated":
                raise QwenProviderError("length", code="model_output_truncated")
            setattr(
                turn.task_intent.entities[0],
                "category_only" if fault == "category" else "dialogue_ref",
                True,
            )
            return turn

        s.pipeline.understand_turn = bad
    before = s.conversation_memory.model_dump()
    assert entry.prepare(svc, s, req) == req.command
    assert s.conversation_memory.model_dump() == before
    if fault == "target_missing":
        assert [x for x, _ in calls] == ["probe", "U"]
        with pytest.raises(ValueError, match="direct_plan_changed"):
            direct.verify_result(
                s.fusion_context, NS(commands=NS(commands=[command()]))
            )
        return
    assert [x for x, _ in calls] == ["probe", "U", "CD", "JEV"]
    assert "direct_turn" not in s.fusion_context
    assert s.fusion_context["direct_router"]["outcome"] == "fallback"


def test_disabled_has_no_probe(case):
    svc, s, req, calls = case
    svc.config.direct_router_weights = None
    entry.prepare(svc, s, req)
    assert [x for x, _ in calls] == ["CD", "JEV"]


@pytest.mark.parametrize(
    "flag",
    [
        "held",
        "dual_held",
        "unknown",
        "lease",
        "unknown_sync",
        "interrupted",
        "robot_setup",
        "scene_change",
    ],
)
def test_new_task_cannot_override_fences(case, flag):
    svc, s, req, calls = case
    req.new_task = True
    if flag == "held":
        s.holding_object = 7
    elif flag == "dual_held":
        s.holding_by_arm = {"left": 9, "right": None}
    elif flag == "unknown":
        s.arm_states = NS(arms={"left": NS(state_known=False)})
    elif flag == "unknown_sync":
        s.sync_state = "unknown"
    elif flag == "lease":
        s.platform.lease_state = "unknown"
    elif flag == "interrupted":
        s.fusion_context["forced_fresh"] = True
    elif flag == "robot_setup":
        req.command = "使用 UR10，拿起苹果"
    else:
        req.sceneDigest = "0" * 64
    view = build(s, "A", req.command, "r1", fresh=True)
    assert direct.attempt(svc, s, req, view) is None and not calls


@pytest.mark.parametrize(
    "state", ["empty", "completed", "cancelled", "waiting_user", "planned_only"]
)
def test_goal_lifecycle_gate(case, state):
    _, s, req, _ = case
    view = build(s, "A", req.command, "r1")
    view.state.state = state
    assert bool(direct.skip_reason(s, req, view)) == (
        state in {"waiting_user", "planned_only"}
    )
    req.new_task = True
    assert not direct.skip_reason(s, req, view)


def test_restart_waiting_and_explicit_override(tmp_path, monkeypatch):
    from test_context_v3_checkpoints import LocalWorker

    worker = LocalWorker(tmp_path, monkeypatch)
    worker.restart()
    s = worker.session
    s.fusion_context = {}
    req = NS(new_task=False)
    view = build(s, "A", "拿起苹果", "r2")
    assert direct.skip_reason(s, req, view) == "pending_goal"
    req.new_task = True
    assert not direct.skip_reason(s, req, view)
    assert s.conversation_memory.pending_context


def test_each_independent_arm_is_eligible():
    for arm in ("arm1", "arm2"):
        assert direct.signature(NS(commands=[command(arm=arm)]), "PickUp")["arm"] == arm


def test_single_transfer_to_passive_destination_still_needs_full_route(
    case, monkeypatch
):
    _, s, _, _ = case
    transfer = ControlTaskCommand(
        command_id="1",
        arm="arm1",
        skill_name="PickAndPlace",
        parameters={"PickUp": {"target": 7}, "PlaceOn": {"target": 8}},
    )
    s.pipeline.process_turn = lambda *a, **kw: NS(commands=NS(commands=[transfer]))
    monkeypatch.setattr(
        direct.SceneIndex,
        "robot_driver",
        lambda _, oid: NS(role="passive") if oid == 8 else None,
    )
    with pytest.raises(ValueError, match="articulated_destination"):
        direct._preview(s, s.scene, grasp(), "PickAndPlace")


def test_confirmed_change_fails_before_export(case):
    from robot_agent_brain.session.brain_session import BrainSession

    svc, s, req, _ = case
    entry.prepare(svc, s, req)
    s.active_task_owner = 42
    s.session_action = None
    s.exported_commands = {}
    with pytest.raises(ValueError, match="direct_plan_changed"):
        BrainSession._accept_result(
            s, "request", NS(status="accepted", commands=NS(commands=[command(8)]))
        )
    assert not s.exported_commands


def test_provider_unavailability_is_not_silent_replanning(case):
    svc, s, req, calls = case

    def fail(*a, **kw):
        raise QwenProviderError("timeout", code="provider_timeout")

    s.pipeline.understand_turn = fail
    with pytest.raises(QwenProviderError, match="timeout"):
        entry.prepare(svc, s, req)
    assert calls == [("probe", req.command)]
    assert s.fusion_context["direct_router"]["outcome"] == "provider_error"


def test_failed_without_unfinished_goal_can_route(case):
    _, s, req, _ = case
    s.conversation_memory.goals.lifecycle = "failed"
    assert direct.skip_reason(s, req, build(s, "A", req.command, "r1")) is None
