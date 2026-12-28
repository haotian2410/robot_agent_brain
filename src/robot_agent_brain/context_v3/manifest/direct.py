"""Speculative planning for one independent V4 task. No session activation or I/O to a controller."""

from __future__ import annotations

from time import perf_counter

from ...contracts.turn import BrainTurn
from ...models.qwen_http import QwenProviderError
from ...scene.component_access import SceneIndex
from ...scene.initial_robot import split_initial_robot
from ...v4.catalog import TaskSkillCatalog
from ...web.protocol import digest
from ..projection import hand_state
from .diff import decode
from .runtime import Run

SUPPORTED = frozenset({"PickUp", "PickAndPlace", "PlaceOn", "Open", "Close"})


def skip_reason(session, request, view):
    if (
        session.sync_state != "synchronized"
        or getattr(session, "execution_reconciliation", None)
        or getattr(session, "session_action", None) in ("pause", "close")
        or session.pending_execution_request
        or getattr(session.platform, "lease_state", None) in ("granted", "unknown")
        or getattr(session.platform, "lease_uncertain", False)
        or session.pending_step_ledger
        or session.pending_conversation_turn_id
        or session.fusion_context.get("forced_fresh")
        or view.blocked
        or view.state.blocked
        or view.state.state == "blocked"
    ):
        return "unverified"
    if session.robot_setup and not session.arm_states:
        return "unknown_hands"
    if session.robot_setup and session.robot_setup.mode == "dual":
        return "legacy_dual"
    if (
        session.holding_object is not None
        or any(x is not None for x in hand_state(session).values())
        or any(x is not None for x in session.holding_by_arm.values())
    ):
        return "occupied_or_unknown"
    memory = session.conversation_memory
    if not request.new_task and (
        view.pending
        or view.state.state in ("waiting_user", "planned_only")
        or view.state.unresolved
        or memory.pending_context
        or memory.unresolved_chain
        or memory.goals.has_proposal
        or memory.goals.queued_goals
        or memory.goals.lifecycle == "waiting"
        or memory.goals.remaining
    ):
        return "pending_goal"
    if split_initial_robot(view.current)[0] is not None:
        return "platform_selection"
    return None


def expected_skill(turn):
    intent = turn.task_intent
    if (
        turn.status != "accepted"
        or turn.turn_kind != "robot_task"
        or not intent
        or intent.requires_dual
        or len(intent.operations) != 1
        or turn.initial_robot_asset
        or turn.robot_asset_switch
        or turn.robot_setup_request
        or turn.role_exclusions
        or turn.held_roles
    ):
        raise ValueError("not_one_robot_operation")
    (op,) = intent.operations
    skill = TaskSkillCatalog.by_operation.get(op.task_type)
    if not skill or skill.name not in SUPPORTED or op.depends_on:
        raise ValueError("unsupported_direct_operation")
    for item in intent.entities:
        if (
            item.count != 1
            or item.quantity_mode != "single"
            or item.all_available
            or item.category_only
            or item.dialogue_ref
            or item.dialogue_ref_set
            or item.select_count_from_candidates
            or item.exclude_scene_object_ids
            or len(item.scene_object_ids) > 1
        ):
            raise ValueError("non_independent_entity")
    return skill.name


def signature(commands, expected):
    if not commands or len(commands.commands) != 1:
        raise ValueError("not_one_compiled_command")
    (command,) = commands.commands
    if (
        getattr(command, "skill_name", None) != expected
        or command.arm not in ("arm1", "arm2")
        or command.depends_on
    ):
        raise ValueError("unexpected_compiled_skill")
    return command.model_dump(mode="json", exclude_none=True)


def _preview(session, scene, turn, skill):
    pipe = session.pipeline
    trace = pipe.skill_planner.last_trace
    lock = session.robot_mode_lock
    try:
        result = pipe.process_turn(
            "route-preview",
            turn.model_copy(deep=True),
            scene,
            locked_robot_mode=lock.mode if lock and lock.locked else None,
            prefer_auto_resolve=False,
        )
    except ValueError as exc:
        # Definite binding / capability errors belong to the normal task error
        # path. With no successful preview no command can pass the final fence.
        if str(exc).split(":")[0] in (
            "grounding_missing",
            "atomic_capability_unsupported",
            "capability_unsupported",
            "robot_capability_unsupported",
        ):
            return None
        raise
    finally:
        pipe.skill_planner.last_trace = trace
    record = signature(result.commands, skill)
    if skill == "PickAndPlace":
        # Even a syntactically single transfer can depend on an access
        # operation. Leave articulated destinations to the full planner.
        target = record["parameters"]["PlaceOn"]["target"]
        driver = SceneIndex(scene).robot_driver(target)
        if driver and driver.role == "passive":
            raise ValueError("articulated_destination")
    return record


def attempt(service, session, request, view):
    from .entry import compile_run

    provider = service.app.provider
    from ...v4.light import record
    from ...v4.light_truth import (
        as_turn,
        object_table,
        verify_compiled,
        verify_mentions,
    )

    light = getattr(provider, "light", None)
    if light and not light.cfg.light_weights:
        light = None
    if (
        not light
        and getattr(getattr(provider, "fusion_router", None), "direct", None) is None
    ) or getattr(session.pipeline, "v4_variant", None) != "B":
        return None
    ctx = session.fusion_context
    stats = ctx["direct_router"] = {"outcome": "skipped"}
    reason = skip_reason(session, request, view)
    if reason:
        stats["reason"] = reason
        return None
    scene = service.validate_scene(request.scene, session)
    if (
        not scene.objects
        or digest(scene) != request.sceneDigest
        or session.scene is not None
        and digest(session.scene) != request.sceneDigest
    ):
        stats["reason"] = "scene_unavailable"
        return None
    if len(SceneIndex(scene).arm_root_ids()) not in (1, 2):
        stats["reason"] = "unsupported_platform"
        return None
    if light:
        if getattr(light.cfg, "light_route", "jev") == "joint":
            task = None
        else:
            task, event = light.probe(view.current, False)
            record(provider, event)
        stats.update(head="v4.2", candidate=task)
        if task == "standard":
            stats.update(outcome="standard")
            return None
    elif not provider.probe_direct(view.current):
        stats.update(outcome="standard")
        return None

    started = perf_counter()
    stats.update(outcome="candidate", extra_u=0)
    try:
        decision = decode(
            {"intent": "new_task", "steps": [{"id": "n1", "quote": view.current}]}, view
        )
        trial = Run(view, submitted_digest=request.sceneDigest, decision=decision)
        compile_run(session, trial, provider, direct=True)
        (part,) = trial.program.actions
        stats["extra_u"] = 1
        if light:
            objects, ids, arms = object_table(scene)
            plan, event = light.fill(view.current, task, objects, arms)
            record(provider, event)
            if plan is None:
                raise ValueError(event[0].get("reason", "light_fill_failed"))
            if task is None:
                from ...models.fusion_router import protect_actions
                from ...contracts.decomposition import SubtaskKind
                protect_actions([view.current], [SubtaskKind.ROBOT_TASK])
            turn, bound = as_turn(view.current, plan, objects, ids, arms)
            verify_mentions(session.pipeline, scene, view.current, bound)
        else:
            turn = session.pipeline.understand_turn(
                view.current,
                scene=scene,
                resolved_roles={},
                step_kind="robot_task",
                mode_context=session.mode_context(),
            )
        turn = BrainTurn.model_validate(turn.model_dump(mode="json"))
        skill = expected_skill(turn)
        trial.audit(part, turn)
        if light and bound["skills"][0].get("relation") == "visual_placement":
            # Only a frame-bound preview. No relation-only command may be
            # substituted if capture, projection or validation subsequently fails.
            ctx.update(visual_plan=bound, cd_requested=False)
            stats.update(outcome="direct_preview", skill=skill, extra_u=0)
            return trial
        preview = _preview(session, scene, turn, skill)
        if light:
            verify_compiled(preview, bound)
            if service.config.execution_enabled:
                # Shadow gate until independent action-quality acceptance.
                raise ValueError("light_dispatch_not_qualified")
    except QwenProviderError as exc:
        if exc.code not in {
            "semantic_protocol_error",
            "provider_output_schema_invalid",
            "model_output_truncated",
        }:
            stats.update(outcome="provider_error", reason=exc.code)
            raise
        stats.update(outcome="fallback", reason=exc.code)
        return None
    except ValueError as exc:
        reason = str(exc).split(":")[0]
        stats.update(
            outcome="fallback",
            reason=reason if reason.isidentifier() else "invalid_direct_plan",
        )
        return None
    finally:
        stats["preflight_s"] = perf_counter() - started
    stats.update(outcome="direct", skill=skill, extra_u=0)
    ctx.update(direct_turn=turn, direct_signature=preview, cd_requested=False)
    return trial


def verify_result(ctx, result):
    """Compare IDs, arms, parameters and dependencies after lease-bound binding."""
    if "direct_turn" in ctx and result.commands is not None:
        actual = signature(result.commands, ctx["direct_router"]["skill"])
        if actual != ctx["direct_signature"]:
            raise ValueError("direct_plan_changed")
