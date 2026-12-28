"""Read-only operation lane. No dispatch, scene commits or implicit truth fallback."""

import base64
from uuid import uuid4

from ..contracts.camera import CameraRequest
from ..scene.component_access import SceneIndex
from ..web.camera_policy import choose_camera
from .truth import scene_arm_count
from .vision import RealVisionProvider, SimulationVisionProvider, preview


def rgb_frame(platform, scene, *, projections=False):
    camera_id = getattr(platform, "camera_id", None)
    if camera_id is None:
        camera_id, _ = choose_camera(scene)
    if camera_id is None:
        raise ValueError("overhead_camera_missing")
    camera = SceneIndex(scene).properties(camera_id, "Camera")
    if camera is None:
        raise ValueError("camera_binding_invalid")
    w, h = camera.resolution
    platform.camera_id = camera_id
    return platform.capture(
        CameraRequest(camera_id=str(camera_id), width=w, height=h),
        include_projections=projections,
    )


def bundle(
    service,
    sid,
    instruction,
    frame,
    arms,
    mode,
    memory,
    observation=None,
    *,
    plan_override=None,
    confirmed_hands=None,
    world_id=None,
    platform_task=None,
):
    rid = "preview-" + uuid4().hex
    folder = service.output / sid / rid
    if world_id is not None:
        from ..world.runtime import graph_bundle
        from functools import partial
        feedback = getattr(service, "visual_hand_feedback", None)
        reader = partial(feedback, sid) if feedback and not service.worlds.private_api else None
        result = graph_bundle(service.worlds, world_id, mode, service.app.provider,
                              folder, frame, arms, instruction, memory, platform=platform_task,
                              hand_reader=reader)
    else:
        result = preview(
            service.app.provider,
            folder,
            frame,
            instruction,
            arms=arms,
            mode=mode,
            memory=memory,
            observation=observation,
            plan_override=plan_override,
            confirmed_hands=confirmed_hands,
        )
    files = dict(
        preview="commands.preview.json",
        review="task.review.json",
        handoff="task.handoff.json",
        manifest="manifest.json",
        objects="objects.json",
        numbered="numbered.png",
        placements="placements.png",
        order="placement_order.json",
        rgb="rgb.png",
    )
    outcome, reply = {
        "review_required": ("plan_ready", "已保存任务要求，部分目标需要重新定位，尚未执行。"),
        "ready": ("plan_ready", "任务规划已保存，未下发执行。"),
        "clarify": ("clarification_required", "请补充可识别的目标或放置区域。"),
        "cancel": ("answered", "已取消未执行的目标。"),
        "unsupported": ("failed", "当前任务技能不支持该请求。"),
    }[result["status"]]
    result.update(
        outcome=outcome,
        request_id=rid,
        turn_kind="robot_task",
        reply=result.get("question") or reply,
        _artifact_paths={
            k: str(folder / f) for k, f in files.items() if (folder / f).exists()
        },
    )
    if outcome == "failed":
        result["error"] = dict(code="capability_unsupported", message=reply)
    return result


def capture_for_preview(platform, scene, task_id):
    """Acquire a read lease for a single aligned RGB, release before inference.

    The browser refuses collection reads during an agent job without the
    matching token. The snapshot must never overwrite the bound session.
    """
    from ..reliability import advance

    if platform.lease or platform.lease_uncertain:
        raise ValueError("gateway_unlock_unconfirmed")
    before = platform.scene
    platform.scene = scene
    try:
        advance("lease", effect="lease")
        platform.acquire_lease(task_id, scene)
        advance("vision")
        return SimulationVisionProvider.from_frame(rgb_frame(platform, scene))
    finally:
        platform.scene = before
        if platform.lease:
            try:
                platform.release_lease()
            except Exception as exc:
                platform.lease_uncertain = True
                raise ValueError("gateway_unlock_unconfirmed") from exc
        if not platform.lease_uncertain:
            advance("vision", effect="released")


def visual_task(service, record, mode):
    from ..web import recovery, replies
    from ..reliability import advance
    from ..web.gateway import digest
    from ..web.protocol import validate_web_scene

    sid, tid, data = record["session"], record["id"], record["payload"]
    service.tasks.update(tid, "进行中")
    platform = None
    try:
        advance("vision")
        memory = (
            [] if data.get("new_task") else service.tasks.operation_memory(sid, tid)
        )
        with service.app.provider.web_task(tid):
            worlds = getattr(service, "worlds", None)
            scene = None
            lazy = worlds and worlds.config.graph_first and not data.get("graph_only")
            if lazy and mode == "real":
                arms = data["arms"]

                def provider():
                    return RealVisionProvider(base64.b64decode(data["image_base64"], validate=True), data["camera_id"])
            elif lazy:
                platform = service._bind(sid).platform
                scene = validate_web_scene(data["scene"])
                arms = scene_arm_count(scene)

                def provider():
                    return capture_for_preview(platform, scene, tid)
            elif mode == "real":
                provider = None if worlds and data.get("graph_only") else RealVisionProvider(
                    base64.b64decode(data["image_base64"], validate=True),
                    data["camera_id"],
                )
                arms = data["arms"]
            else:
                platform = service._bind(sid).platform
                scene = validate_web_scene(data["scene"])
                provider = (None if worlds and data.get("graph_only") else
                            capture_for_preview(platform, scene, tid))
                arms = scene_arm_count(scene)
            # A camera frame does not certify an empty gripper. Only the trusted
            # device adapter may attest frame-local hand IDs, never the language model.
            feedback = getattr(service, "visual_hand_feedback", None)
            hands = feedback(sid, provider.meta) if feedback and not worlds else None
            world_id = worlds.bind(mode, sid, scene, data.get("scene_generation")) if worlds else None
            result = bundle(
                service,
                sid,
                data["command"],
                provider,
                arms,
                mode,
                memory,
                confirmed_hands=hands,
                world_id=world_id,
                platform_task=data if data.get("task_key") else None,
            )
            if mode == "sim_vision":
                result["sceneDigest"] = digest(scene)
    except Exception as e:
        replies.diagnose(service.output, tid, "vision", e)
        from binascii import Error as InvalidImage
        from PIL import UnidentifiedImageError
        code = ("image_invalid" if isinstance(e, (InvalidImage, UnidentifiedImageError)) else
                getattr(e, "code", None) or replies.machine_code(str(e), "visual_planning_failed"))
        result = dict(
            outcome="failed",
            executed=False,
            dispatchable=False,
            runtime_mode=mode,
            error=dict(
                code=code, message=str(e)[:400]
            ),
        )
    uncertain = bool(platform and (platform.lease_uncertain or platform.lease))
    if uncertain:
        result["error"] = {"code": "gateway_unlock_unconfirmed"}
    state = {"failed": "任务失败", "clarification_required": "等待澄清"}.get(
        result["outcome"], "规划完成"
    )
    if record["response_language"] == "en-US" and result["outcome"] in {"plan_ready", "answered"}:
        result["reply"] = ("The pending plan was cancelled." if result.get("status") == "cancel"
                           else "The plan is ready. No robot motion was executed.")
    if result.get("status") == "review_required" and record["response_language"] == "en-US":
        result["reply"] = "The task was saved for review. Some objects still need localization. No robot motion was executed."
    if result.get("status") == "unsupported" and not result.get("error"):
        result["error"] = {"code": "task_skill_unsupported"}
    result = recovery.prepare_result(service.tasks, record, result)
    if not uncertain:
        service.tasks.stage_result(tid, result)
    service.tasks.update(tid, state, result, terminal=True, uncertain=uncertain)
    return []


def projected_frame(session):
    frame = rgb_frame(session.platform, session.scene, projections=True)
    if any(
        getattr(frame, k, None) != getattr(session.scene, k)
        for k in ("scene_id", "scene_version", "scene_sub_version")
    ):
        raise ValueError("stale_projection")
    provider = SimulationVisionProvider.from_frame(frame)
    if provider.image.size != (frame.width, frame.height):
        raise ValueError("projection_size_mismatch")
    idx = SceneIndex(session.scene)
    objects = []
    for box in frame.instance_boxes:
        oid = box.scene_object_id
        if idx.metadata_type(oid) != "model":
            continue
        sem = idx.semantic(oid)
        y, x, b, r = box.bbox
        objects.append(
            dict(
                id=oid,
                label=idx.object(oid).object_name_in_scene,
                kind=getattr(sem, "semantic_name", None),
                bbox_2d=[x, y, r, b],
            )
        )
    if not objects:
        raise ValueError("truth_layout_projection_missing")
    return provider, objects


def truth_layout(service, session, request, instruction):
    provider, objects = projected_frame(session)
    count = scene_arm_count(session.scene)
    override = session.fusion_context.get("visual_plan")
    if override:
        op = override["skills"][0]
        visible = {row["id"]: row for row in objects}
        if not {op["item"], op["target"]} <= visible.keys():
            raise ValueError("visual_target_not_visible")
        visible[op["target"]]["support"] = "region_required"
    return bundle(
        service,
        request.sessionID,
        instruction,
        provider,
        count,
        "sim_truth",
        None,
        dict(provider.meta, objects=objects),
        plan_override=override,
    )


def visual_segment(app, session, turn, request_id):
    """Compile a whole mixed robot segment to a non-executable RGB bundle."""
    import json
    from pathlib import Path

    from ..context_v3.manifest.members import check_cardinality
    from ..planning.atomic_plan_validator import AtomicPlanValidator
    from ..semantics.robot_language_binding import bind_confirmed_hands
    from .catalog import TaskSkillCatalog
    from .truth import verify_views

    scene = session.scene
    if session.sync_state != "synchronized" or session.pending_execution_request:
        raise ValueError("robot_runtime_state_unknown")
    pipe = app.pipeline
    arms = scene_arm_count(scene)
    intent = bind_confirmed_hands(
        turn.task_intent,
        scene,
        arm_states=session.arm_states,
        held=session.holding_object,
        by_arm=session.holding_by_arm,
        assets=pipe.assets,
        aliases=pipe.aliases,
        held_roles=turn.held_roles,
        allow_pinned_hands=True,
    )
    grounded = pipe.grounder.ground(
        intent,
        scene,
        session.fusion_context.get("ordered_bindings", {}),
        prefer_auto_resolve=False,
        logical_task_id=request_id,
    )
    check_cardinality(turn, grounded)
    verify_views(scene, intent, grounded)
    expanded = pipe.expander.expand(grounded, scene)
    ids = {e.entity_id: e.scene_object_id for e in expanded.entities}
    frame, objects = projected_frame(session)
    visible = {e["id"]: e for e in objects}
    steps = []
    for i, op in enumerate(expanded.operations, 1):
        skill = TaskSkillCatalog.by_operation.get(op.task_type)
        if not skill or (arms == 2 and op.arm not in ("left", "right")):
            raise ValueError("unsupported_preview_role")
        if arms == 1 and op.task_type == "pour_water":
            skill = TaskSkillCatalog.by_name["Pour"]
        row = dict(
            step=i,
            arm="arm2" if op.arm == "right" else "arm1",
            skill=skill.name,
            item=ids[op.source or op.target],
        )
        if "target" in skill.roles:
            row["target"] = ids[op.destination_entity]
        if op.distance_m:
            row["distance_m"] = op.distance_m
        if op.mechanism_layer:
            row["layer"] = op.mechanism_layer
        if skill.name in {"PlaceOn", "PickAndPlace"}:
            site = op.placement_target
            if site and site.offset:
                raise ValueError("unsupported_preview_offset")
            if op.visual_target:
                if row["target"] not in visible:
                    raise ValueError("visual_target_not_visible")
                visible[row["target"]]["support"] = "region_required"
                row.update(
                    relation="visual_placement",
                    **op.visual_target.model_dump(exclude_none=True),
                )
            else:
                row.update(
                    relation=AtomicPlanValidator._placement_direction(site)
                    or (
                        "inside" if site and site.kind == "container_interior" else "on"
                    )
                )
        steps.append(row)
    if not any(s.get("relation") == "visual_placement" for s in steps):
        raise ValueError("visual_operation_lost")
    folder = Path(app.config.output_dir) / "placement" / request_id
    from ..context_v3.projection import hand_state

    state = hand_state(session)
    if "unknown" in state.values():
        raise ValueError("unknown_hand_state")
    hands = {
        {"single": "arm1", "left": "arm1", "right": "arm2"}.get(side, side): oid
        for side, oid in state.items()
    }
    preview(
        app.provider,
        folder,
        frame,
        turn.instruction,
        mode="sim_truth",
        arms=arms,
        observation=dict(frame.meta, objects=objects),
        plan_override=dict(status="ready", skills=steps),
        confirmed_hands=dict(observation_id=frame.meta["observation_id"], hands=hands),
    )
    return dict(
        json.loads((folder / "commands.preview.json").read_text()),
        request_id=request_id,
    )
