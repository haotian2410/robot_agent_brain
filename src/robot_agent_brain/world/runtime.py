"""Bridge supervised camera requests to a shared graph and publish review-only tasks."""

from pathlib import Path

from ..v4.catalog import TaskSkillCatalog
from ..v4.vision import mark, write
from .association import compatibility
from .perception import inventory, visible
from .placement import attach, attach_layout, current_layout
from .planning import plan
from .policy import initialized, placeable, receipt_history
from .review import compare
from .store import WorldError


def _bind_continuing_holds(snapshot, rid, changes, evidence):
    """Only a trusted, frame-scoped report can anchor an already occupied arm."""
    if not evidence:
        return
    if evidence["observation_id"] != changes["observation_id"]:
        raise WorldError("stale_hand_evidence")
    previous = snapshot["robots"].get(rid, {}).get("hands", {})
    detections = {row["local_id"]: row for row in changes["objects"]}
    entities = {row["entity_id"]: row for row in snapshot["entities"]}
    seen = set()
    for arm, local in evidence["hands"].items():
        if local is None:
            continue
        if type(local) is not int or local not in detections or local in seen:
            raise WorldError("invalid_hand_entity")
        seen.add(local)
        eid = previous.get(arm)
        if eid is None:
            continue
        old = entities.get(eid, {})
        loc = old.get("location", {})
        row = detections[local]
        if (
            old.get("state") != "confirmed"
            or loc.get("relation") != "held_by"
            or loc.get("robot_id") != rid
            or loc.get("arm") != arm
            or row.get("entity_id", eid) != eid
            or compatibility(row, old) not in ("exact", "alias")
        ):
            raise WorldError("invalid_hand_entity")
        # Reserve before ordinary association and crop review. Both deliberately
        # exclude held entities. Store still checks uniqueness and ownership.
        row["entity_id"] = eid


def ingest(
    worlds,
    wid,
    robot_id,
    frame,
    folder,
    model,
    request_id,
    instruction="",
    memory=(),
    *,
    evidence=None,
):
    snapshot = worlds.store.snapshot(wid)
    route, changes = inventory(model, folder, frame, snapshot, robot_id, worlds.media)
    _bind_continuing_holds(snapshot, robot_id, changes, evidence)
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

    cached = None

    def current_frame():
        nonlocal cached
        if cached is None:
            cached = supplied() if callable(supplied) else supplied
        return cached

    def observe():
        nonlocal route, snapshot, frame, images
        frame = current_frame()
        route, snapshot = ingest(
            worlds,
            wid,
            rid,
            frame,
            folder,
            model,
            request_id,
            instruction,
            memory,
            evidence=evidence,
        )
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

    if snapshot["retired"]:
        raise WorldError("world_retired")
    evidence = None
    refresh = not graph_first or not initialized(snapshot, rid)
    if supplied is not None and hand_reader:
        photo = current_frame()
        evidence = hand_reader(photo.meta)
        if evidence is not None:
            if evidence.get("observation_id") != photo.meta["observation_id"]:
                raise WorldError("stale_hand_evidence")
            # Only an identical active view has a reusable local numbering.
            view = snapshot["robots"].get(rid, {})
            if any(local is not None for local in evidence["hands"].values()):
                refresh |= (
                    view.get("camera_id") != photo.meta["camera_id"]
                    or view.get("image_ref") != photo.meta["image_sha256"]
                )
    if supplied is not None and refresh:
        observe()
    if evidence is not None:
        index = {o["local_id"]: o["id"] for o in visible(snapshot, rid)}
        hands = {}
        for arm, local in evidence["hands"].items():
            if local is not None and (type(local) is not int or local not in index):
                raise WorldError("invalid_hand_entity")
            held = snapshot["robots"][rid]["hands"].get(arm)
            if held is not None and local is not None and index[local] != held:
                raise WorldError("invalid_hand_entity")
            hands[arm] = None if local is None else index[local]
        receipt = worlds.store.apply(
            wid,
            {
                "event_id": "hands-" + photo.meta["observation_id"],
                "event_type": "hands_confirmed",
                "source": "control",
                "robot_id": rid,
                "base_revision": snapshot["world_revision"],
                "changes": {"hands": hands},
            },
            observed_in=snapshot["robots"][rid]["observation_id"]
            if any(hands.values())
            else None,
        )
        snapshot = worlds.store.snapshot(wid)
        if receipt["world_revision"] != snapshot["world_revision"]:
            raise WorldError("observation_superseded")
        # A grasp may invalidate the view used to resolve the hand.
        if frame and not snapshot["robots"][rid].get("observation_id"):
            images = []
    memory = receipt_history(worlds.store, snapshot, rid, memory, graph_first)
    if memory:
        write(folder / "operation_memory.json", memory)

    layout = None
    if graph_first and images and not memory:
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

    result = build(folder, graph_first and supplied is not None and frame is None)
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
            candidate = current_frame()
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
