"""Bridge supervised camera requests to a shared graph and publish review-only tasks."""

from pathlib import Path

from ..v4.catalog import TaskSkillCatalog
from ..v4.vision import mark, write
from .perception import inventory, visible
from .placement import attach, attach_layout, current_layout
from .planning import plan
from .policy import fulfilled, initialized, placeable
from .review import compare
from .store import WorldError


def ingest(
    worlds, wid, robot_id, frame, folder, model, request_id, instruction="", memory=()
):
    snapshot = worlds.store.snapshot(wid)
    route, changes = inventory(model, folder, frame, snapshot, robot_id, worlds.media)
    try:
        review = compare(
            model,
            folder,
            frame.image,
            worlds.media,
            snapshot,
            robot_id,
            changes,
            instruction,
            memory,
        )
    except (OSError, ValueError) as exc:
        write(folder / "identity_failure.json", {"reason": type(exc).__name__})
        review = {}
    receipt = worlds.store.apply(
        wid,
        {
            "event_type": "observation",
            "source": "brain",
            "robot_id": robot_id,
            "event_id": "rgb-" + frame.meta["observation_id"],
            "request_id": request_id,
            "base_revision": snapshot["world_revision"],
            "changes": changes,
        },
        review=review,
    )
    snap = worlds.store.snapshot(wid)
    if snap["world_revision"] != receipt["world_revision"]:
        raise WorldError("observation_superseded")
    return route, snap


def graph_bundle(
    worlds,
    wid,
    mode,
    model,
    folder,
    frame,
    arms,
    instruction,
    memory,
    *,
    platform=None,
    hand_reader=None,
):
    """A snapshot revision binds all planning stages, including delayed visual points."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    rid = worlds.robot_id
    request_id = folder.name
    memory = [dict(m) for m in memory if m.get("world_id") == wid][-8:]
    graph_first = worlds.config.graph_first
    snapshot = worlds.store.snapshot(wid)
    route = "graph_only"
    images = []
    supplied = frame
    frame = None

    def observe():
        nonlocal route, snapshot, frame, images
        frame = supplied() if callable(supplied) else supplied
        route, snapshot = ingest(
            worlds, wid, rid, frame, folder, model, request_id, instruction, memory
        )
        if hand_reader:
            evidence = hand_reader(frame.meta)
            if evidence is not None:
                if evidence.get("observation_id") != frame.meta["observation_id"]:
                    raise WorldError("stale_hand_evidence")
                index = {o["local_id"]: o["id"] for o in visible(snapshot, rid)}
                hands = {}
                for arm, local in evidence["hands"].items():
                    if local is not None and (
                        type(local) is not int or local not in index
                    ):
                        raise WorldError("invalid_hand_entity")
                    hands[arm] = None if local is None else index[local]
                receipt = worlds.store.apply(
                    wid,
                    {
                        "event_id": "hands-" + frame.meta["observation_id"],
                        "event_type": "hands_confirmed",
                        "source": "control",
                        "robot_id": rid,
                        "base_revision": snapshot["world_revision"],
                        "changes": {"hands": hands},
                    },
                )
                snapshot = worlds.store.snapshot(wid)
                if receipt["world_revision"] != snapshot["world_revision"]:
                    raise WorldError("observation_superseded")
        images = [frame.image]
        frame.image.save(folder / "rgb.png")
        numbered = visible(snapshot, rid)
        mark(frame.image, numbered).save(folder / "numbered.png")
        write(
            folder / "objects.json",
            dict(
                frame.meta,
                world_id=wid,
                world_revision=snapshot["world_revision"],
                objects=[dict(o, entity_id=o["id"]) for o in numbered],
                pending=snapshot["robots"][rid]["pending"],
            ),
        )

    if supplied is not None and (not graph_first or not initialized(snapshot, rid)):
        observe()
    if snapshot["retired"]:
        raise WorldError("world_retired")
    # A task receipt is immutable. Later milestones supply separate evidence
    # for this conversation only. Do not infer completion from a partial grasp.
    by_id = {m["request_id"]: m for m in memory if m.get("request_id")}
    if graph_first:
        for turn in memory:
            turn.pop(
                "control_feedback", None
            )  # Only persisted receipts are authoritative.
    for event in worlds.store.command_events(wid, list(by_id)):
        if (
            event["robot_id"] != rid
            or event["world_revision"] > snapshot["world_revision"]
        ):
            continue
        turn = by_id[event["request_id"]]
        turn.setdefault("control_feedback", []).append(
            {
                "command_id": event.get("command_id"),
                "event_type": event["event_type"],
                "changes": {
                    k: v
                    for k, v in event["changes"].items()
                    if k
                    in (
                        "entity_id",
                        "target",
                        "arm",
                        "region_id",
                        "hands",
                        "relation",
                        "open_state",
                    )
                },
            }
        )
    for turn in memory:
        if graph_first:
            turn["completed"] = fulfilled(turn)
        if "control_feedback" in turn:
            turn["control_feedback"] = turn["control_feedback"][-12:]
    if memory:
        write(folder / "operation_memory.json", memory)

    layout = None
    if graph_first and frame and not memory:
        from ..v4.layout import layout_candidate

        if layout_candidate(instruction, mode):
            layout = current_layout(
                model, folder, frame, snapshot, rid, instruction, arms
            )

    def build(directory, allow_view):
        return plan(
            model=model,
            folder=directory,
            instruction=instruction,
            snapshot=snapshot,
            robot_id=rid,
            arms=arms,
            memory=memory,
            mode=mode,
            images=images,
            request_id=request_id,
            graph_first=graph_first,
            allow_view=allow_view,
            layout=layout,
        )

    result = build(folder, graph_first and supplied is not None and not images)
    if result["status"] == "needs_view":
        observe()
        result = build(folder / "with_view", False)
    # Existing bindings can be used for point selection only against exactly
    # the active frame. A missing or changed view leaves the description intact.
    if (
        graph_first
        and supplied is not None
        and not images
        and result.get("visual_placement")
        and placeable(snapshot, rid, result["handoff"]["commands"])
    ):
        try:
            candidate = supplied() if callable(supplied) else supplied
        except (OSError, ValueError, RuntimeError) as exc:
            if str(exc) == "gateway_unlock_unconfirmed":
                raise
            candidate = None
        view = snapshot["robots"][rid]
        if (
            candidate
            and candidate.meta["camera_id"] == view["camera_id"]
            and candidate.meta["image_sha256"] == view.get("image_ref")
        ):
            images = [candidate.image]
            candidate.image.save(folder / "rgb.png")
            mark(candidate.image, visible(snapshot, rid)).save(folder / "numbered.png")
            route = "current_view"
            result.update(
                observation_id=view["observation_id"],
                camera_id=view["camera_id"],
                image_sha256=view["image_ref"],
                image_size=view["image_size"],
            )
    result["catalog"] = TaskSkillCatalog.version
    result["perception"] = route
    if frame:
        result.update(frame.meta)
    handoff = result.get("handoff")
    if handoff:
        if platform:
            handoff.update(
                task_key=platform["task_key"],
                observation_revision=platform["observation_revision"],
            )
        if result.get("direct_layout"):
            attach_layout(folder, frame, handoff["commands"], layout[1])
        elif images:
            attach(
                model,
                folder,
                images[0],
                snapshot,
                rid,
                instruction,
                handoff["commands"],
                graph_first=graph_first,
            )
        from .handoff import validate_handoff

        validate_handoff(handoff)
        worlds.store.predict(
            wid,
            request_id,
            {
                "world_id": wid,
                "world_revision": snapshot["world_revision"],
                "robot_id": rid,
                "handoff": handoff,
                "predicted": result["predicted"],
            },
        )
        write(folder / "task.handoff.json", handoff)
        if handoff["status"] == "review_required":
            write(folder / "task.review.json", handoff)
    write(
        folder / "commands.preview.json",
        {**result, "commands": (handoff or {}).get("commands", [])},
    )
    write(folder / "manifest.tmp", result)
    (folder / "manifest.tmp").replace(folder / "manifest.json")
    return result
