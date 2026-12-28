"""Decisions based solely on structured receipts, graph facts and planner slots."""


def initialized(snapshot, rid):
    return bool(
        snapshot["entities"] or snapshot["robots"].get(rid, {}).get("observation_id")
    )


def fulfilled(turn):
    """Only proven final effects close a plan for routing. Retain the turn for reference."""
    feedback = turn.get("control_feedback", [])
    if (
        turn.get("question")
        or not turn.get("steps")
        or any(r["event_type"] == "execution_failed" for r in feedback)
    ):
        return False
    for i, op in enumerate(turn["steps"], 1):
        name = op["skill"]
        effect = {
            "PickUp": "grasp_confirmed",
            "PickAndPlace": "placement_confirmed",
            "PlaceOn": "placement_confirmed",
            "Open": "mechanism_confirmed",
            "Close": "mechanism_confirmed",
        }.get(name)
        if not effect:
            return False
        expected = {"entity_id": op["item"].get("entity_id")}
        if effect == "mechanism_confirmed":
            expected["open_state"] = name.lower() if name == "Open" else "closed"
        else:
            expected["arm"] = op["arm"]
        if effect == "placement_confirmed":
            expected["target"] = op["target"].get("entity_id")
            if op.get("relation") and op["relation"] != "visual_placement":
                expected["relation"] = op["relation"]
        if not any(
            row["command_id"] == str(i)
            and row["event_type"] == effect
            and all(
                row["changes"].get(k) is not None
                and (v is None or row["changes"][k] == v)
                for k, v in expected.items()
            )
            for row in feedback
        ):
            return False
    return True


def stable_placements(commands):
    """Do not precompute pixels for a surface changed earlier in the batch."""
    changed, invalid = set(), set()
    for cmd in commands:
        params = cmd["parameters"]
        goal = params.get("PlaceOn", params)
        if goal.get("placement_mode") == "visual" and (
            goal.get("entity_id") in changed or goal.get("reference_id") in changed
        ):
            invalid.add(goal.get("group_id", cmd["command_id"]))
        item = params.get("PickUp", params.get("source", params))
        if item.get("entity_id"):
            changed.add(item["entity_id"])
    for cmd in commands:
        params = cmd["parameters"]
        goal = params.get("PlaceOn", params)
        if goal.get("group_id", cmd["command_id"]) not in invalid:
            yield cmd


def placeable(snapshot, rid, commands):
    visible = set(snapshot["robots"].get(rid, {}).get("visible_ids", []))
    for cmd in stable_placements(commands):
        params = cmd["parameters"]
        dest = params.get("PlaceOn", params)
        source = params.get("PickUp", dest.get("source", {}))
        if (
            dest.get("placement_mode") == "visual"
            and source.get("entity_id")
            and dest.get("entity_id") in visible
            and dest.get("reference_id", dest.get("entity_id")) in visible
        ):
            return True
    return False


def receipt_history(store, snapshot, rid, history, graph_first=True, *, limit=12):
    wid = snapshot["world_id"]
    memory = [dict(m) for m in history if m.get("world_id") == wid][-8:]
    # A task receipt is immutable. Later milestones supply separate evidence
    # for this conversation only. Do not infer completion from a partial grasp.
    by_id = {m["request_id"]: m for m in memory if m.get("request_id")}
    for turn in memory:
        turn.pop("control_feedback", None)
    for event in store.command_events(wid, list(by_id)):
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
        if limit and "control_feedback" in turn:
            turn["control_feedback"] = turn["control_feedback"][-limit:]
    return memory
