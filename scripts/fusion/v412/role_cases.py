"""Replay deterministic planner proposals against actual SQLite graph transitions.

These are state/contract probes only. They do not measure NLP or perception.
"""

import argparse
import json
import tempfile
from pathlib import Path
from time import perf_counter

from robot_agent_brain.world.handoff import validate_handoff
from robot_agent_brain.world.planning import plan
from robot_agent_brain.world.store import WorldStore


def role(name, eid, selection="unique", **kw):
    return dict(name=name, entity_id=eid, selection=selection, **kw)


def skill(action, arm, src, dst=None, **fields):
    op = {"step": 1, "skill": action, "arm": arm, "item": src}
    if dst:
        op["target"] = dst
    return {**op, **fields}


def transfer(arm, src, dst, **extras):
    return skill("PickAndPlace", arm, src, dst, relation="on", **extras)


class Fixture:
    """Model-shaped fixed structured input to the same graph planner."""

    def __init__(self, steps):
        self.steps = steps

    def _call(self, stage, prompt, content, schema, **kwargs):
        assert stage == "task_skills"
        self.inputs = json.loads(content[0]["text"])
        return {"status": "ready", "skills": self.steps}


class Scenario:
    def __init__(self, path, folder, mode, objects):
        self.path = path
        self.db = WorldStore(path)
        self.folder = folder
        self.mode = mode
        self.world = folder.name
        self.db.ensure(self.world, mode)
        self.result = None
        self.description = ""
        self.send(
            "observation",
            observation_id="a",
            camera_id=2,
            region_id="start",
            objects=[
                dict(
                    local_id=101 + i,
                    kind=row["label"],
                    bbox_2d=[i * 130, 0, i * 130 + 100, 100],
                    **row,
                )
                for i, row in enumerate(objects)
            ],
        )

    def send(self, kind, rid="r1", **changes):
        seq = self.db.snapshot(self.world)["world_revision"]
        body = {
            "event_id": "event-" + str(seq),
            "base_revision": seq,
            "robot_id": rid,
            "source": "control",
            "event_type": kind,
            "changes": changes,
        }
        self.db.apply(self.world, body)
        return body

    def check(self, text, steps, arms=1, reason=None, memory=None):
        self.description = text
        snapshot = self.db.snapshot(self.world)
        model = Fixture(steps)
        out = plan(
            model=model,
            folder=self.folder,
            instruction=text,
            snapshot=snapshot,
            robot_id="r1",
            arms=arms,
            memory=memory or [],
            mode=self.mode,
            images=[],
            request_id="check",
        )
        self.result = {
            "proposal": steps,
            "graph": snapshot,
            "input": model.inputs,
            "output": out,
        }
        assert not out["executed"] and not out["dispatchable"]
        assert not any(
            "bbox_2d" in row or row.get("visible") for row in model.inputs["objects"]
        )
        self.db.predict(
            self.world,
            "check",
            {
                "world_revision": snapshot["world_revision"],
                "predicted": out["predicted"],
            },
        )
        assert WorldStore(self.path).snapshot(self.world) == snapshot
        if reason:
            assert out.get("reason") == reason and "handoff" not in out, (
                reason,
                out.get("reason"),
            )
            return []
        validate_handoff(out["handoff"])
        assert out["status"] == "review_required"
        return out["handoff"]["commands"]


def missing(c, variant, src, dst):
    item = role(src, 1)
    target = role(dst, None, "any_matching")
    if variant == 1:
        target["entity_id"] = 2  # Simulate a plausible, but wrong, visible substitute.
    if variant in (2, 3):
        target["selection"] = "specific"
    if variant == 3:
        target["entity_id"] = 2
    if variant == 4:
        item = role("相机", None)
    if variant == 5:
        target["constraint"] = "靠入口一侧"
    if variant == 6:
        c.send("execution_failed", entity_id=1)
    if variant == 7:
        c.send("entity_removed", entity_id=1)
    if variant == 8:
        c.send("grasp_confirmed", "r2", entity_id=1, arm="arm1")
    if variant == 9:
        target = role(dst, 3, "any_matching")
    fail = {
        2: "specific_reference_unresolved",
        3: "specific_reference_unresolved",
        7: "foreign_entity",
        8: "held_elsewhere",
    }.get(variant)
    text = (
        f"把{item['name']}放在"
        + ("刚才的" if variant in (2, 3) else "")
        + dst
        + "上"
        + target.get("constraint", "")
    )
    rows = c.check(text, [transfer("arm1", item, target)], reason=fail)
    if not fail:
        params = rows[0]["parameters"]
        goal = params["PlaceOn"]
        assert goal["entity_id"] is None and goal["needs_localization"]
        assert goal["target_semantics"]["name"] == dst
        if variant == 5:
            assert goal["target_semantics"]["constraint"] == "靠入口一侧"
        assert params["PickUp"]["entity_id"] == (None if variant in (4, 6) else 1)


def holding(c, variant, src, dst, arms, arm):
    other = "arm2" if arm == "arm1" else "arm1"
    item = role(src, 1, "held")
    target = role(dst, 2)
    c.send("hands_confirmed", hands={f"arm{i + 1}": None for i in range(arms)})
    c.send("grasp_confirmed", arm=arm, entity_id=1)
    goal = [{"goal": f"拿起{src}", "executed": False}]

    def verify(text, *steps, reason=None):
        return c.check(text, list(steps), arms, reason=reason, memory=goal)

    if variant == 0:
        rows = verify(f"改为放到{dst}上", transfer(arm, item, target))
        assert rows[0]["skill_name"] == "PlaceOn" and rows[0]["arm"] == arm
    elif variant == 1:
        rows = verify(f"往{dst}倒水", skill("Pour", arm, item, target))
        assert [r["skill_name"] for r in rows] == ["Pour"]
        assert c.result["output"]["predicted"]["hands"][arm] == 1
    elif variant == 2:
        verify(
            f"还是用同一只手拿{dst}",
            skill("PickUp", arm, target),
            reason="hand_occupied",
        )
    elif variant == 3:
        c.send("execution_failed", arm=arm, entity_id=1, reason="feedback missing")
        verify(
            f"把手里的{src}放下",
            skill("PlaceOn", arm, item, target, relation="on"),
            reason="holding_unconfirmed",
        )
    elif variant == 4:
        c.send("execution_failed", reason="navigation failed")
        rows = verify("再试一次放上去", transfer(arm, item, target))
        assert rows[0]["skill_name"] == "PlaceOn"
    elif variant == 5:
        rows = verify(
            f"先放下再拿{dst}",
            skill("PlaceOn", arm, item, role("操作台", 3), relation="on"),
            skill("PickUp", arm, target, step=2),
        )
        assert (
            rows[1]["depends_on"] == ["1"]
            and c.result["output"]["predicted"]["hands"][arm] == 2
        )
    elif variant == 6:
        c.send("navigation_confirmed", region_id="room2")
        rows = verify(f"到了就把{src}放下", transfer(arm, role(src, 1), target))
        assert rows[0]["skill_name"] == "PlaceOn" and not rows[0]["parameters"][
            "source"
        ].get("needs_localization")
    elif variant == 7 and arms == 2:
        rows = verify(f"另一只手拿{dst}", skill("PickUp", other, target))
        assert rows[0]["arm"] == other and c.result["output"]["predicted"]["hands"] == {
            arm: 1,
            other: 2,
        }
    elif variant == 8 and arms == 2:
        rows = verify(f"双手协作倒进{dst}", skill("PourWater", arm, item, target))
        assert rows[0]["skill_name"] == "PourWater" and c.result["output"]["predicted"][
            "hands"
        ] == {arm: 1, other: 2}
    elif variant == 9 and arms == 2:
        rows = verify(
            f"把{src}交给另一只手再放到{dst}上",
            skill("HandOver", arm, item, role("操作台", 3)),
            transfer(other, item, target, step=2),
        )
        assert [r["skill_name"] for r in rows] == ["HandOver", "PlaceOn"]
    elif variant == 7:
        c.send("placement_confirmed", arm=arm, entity_id=1, target=2, relation="on")
        rows = verify("改为放在操作台", transfer(arm, role(src, 1), role("操作台", 3)))
        assert rows[0]["skill_name"] == "PickAndPlace"
    elif variant == 8:
        c.send("hands_confirmed", hands={arm: None})
        verify(
            f"放下{src}",
            skill("PlaceOn", arm, role(src, 1), target, relation="on"),
            reason="empty_hand",
        )
    else:
        verify(
            "换目标，直接打开机构", skill("Open", arm, target), reason="hand_occupied"
        )


def returning(c, variant, src, relation):
    c.send("grasp_confirmed", arm="arm1", entity_id=1)
    c.send("navigation_confirmed", region_id="second")
    if variant != 1:
        event = c.send(
            "placement_confirmed", arm="arm1", entity_id=1, target=3, relation="on"
        )
        if variant == 2:
            assert c.db.apply(c.world, event)["duplicate"]
    if variant == 3:
        c.send("entity_removed", entity_id=2)
    if variant == 4:
        c.send("execution_failed", entity_id=2)
    if variant == 5:
        c.send("entity_corrected", entity_id=2, label="起点", reason="label correction")
    if variant == 6:
        c.send("grasp_confirmed", arm="arm1", entity_id=1)
        c.send(
            "placement_confirmed", arm="arm1", entity_id=1, target=4, relation="inside"
        )
    if variant == 7:
        c.send("navigation_confirmed", region_id="third")
    if variant == 8:
        c.send("execution_failed", reason="post-action error")
    if variant == 9:
        c.db.predict(c.world, "stale", {"locations": {"1": ["inside", 4]}})
    c.db = WorldStore(c.path)
    assert len(c.db.events(c.world)) == c.db.snapshot(c.world)["world_revision"]
    rows = c.check(
        f"把刚才的{src}放回原来的地方",
        [transfer("arm1", role(src, 1), role("原处", 4, "previous_location"))],
        reason="previous_location_unconfirmed" if variant in (3, 4) else None,
    )
    if rows:
        (row,) = rows
        assert row["skill_name"] == ("PlaceOn" if variant == 1 else "PickAndPlace")
        goal = row["parameters"] if variant == 1 else row["parameters"]["PlaceOn"]
        assert (goal["entity_id"], goal["relation"]) == (
            (3, "on") if variant == 6 else (2, relation)
        )
        assert goal["needs_localization"]


def groups():
    for i, (src, dst) in enumerate(
        [("胶带", "托盘"), ("饮料", "货架"), ("杯子", "置物架"), ("扳手", "工具箱")]
    ):
        for variant in range(10):
            rows = [{"label": src}, {"label": "工作台"}]
            if variant == 9:
                rows.extend([{"label": dst}, {"label": dst}])
            yield "unknown", i, variant, rows, missing, (src, dst)
    for i, (src, dst, arms, arm) in enumerate(
        [
            ("水杯", "杯子", 1, "arm1"),
            ("水瓶", "碗", 2, "arm1"),
            ("茶壶", "杯子", 2, "arm2"),
        ]
    ):
        for variant in range(10):
            yield (
                "holding",
                i,
                variant,
                [{"label": n} for n in (src, dst, "操作台")],
                holding,
                (src, dst, arms, arm),
            )
    for i, (src, relation) in enumerate(
        [("文具", "inside"), ("样品", "on"), ("螺母", "left"), ("小球", "behind")]
    ):
        for variant in range(10):
            rows = [
                {
                    "label": src,
                    "location": {"relation": relation, "target_local_id": 102},
                }
            ]
            rows.extend({"label": n} for n in ("起始参照", "中间站", "终点"))
            yield "restore", i, variant, rows, returning, (src, relation)


def main(out):
    root = out / "state_history" / "roles"
    root.mkdir(parents=True, exist_ok=True)
    cases = []
    with tempfile.TemporaryDirectory(dir=root) as temp:
        for suite, index, variant, objects, call, args in groups():
            ident = f"{suite}-{index}-{variant}"
            folder = root / ident
            mode = "real" if index % 2 == 0 else "sim_vision"
            c = Scenario(Path(temp) / "world.sqlite", folder, mode, objects)
            start = perf_counter()
            try:
                call(c, variant, *args)
                passed = True
                detail = "结构化提案与图状态校验一致，未下发"
            except (AssertionError, ValueError, KeyError, RuntimeError) as exc:
                passed = False
                detail = f"{type(exc).__name__} {exc}"
            ms = round((perf_counter() - start) * 1000, 3)
            folder.mkdir(exist_ok=True)
            proof = folder / "trace.json"
            proof.write_text(
                json.dumps(
                    {
                        "type": "synthetic contract probe",
                        "mode": mode,
                        "events": c.db.events(c.world),
                        "run": c.result,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            cases.append(
                {
                    "suite": suite,
                    "id": ident,
                    "input": c.description,
                    "passed": passed,
                    "detail": detail,
                    "ms": ms,
                    "source": str(proof.relative_to(out)),
                }
            )
    (root / "cases.json").write_text(json.dumps(cases, ensure_ascii=False, indent=2))
    print(f"{sum(r['passed'] for r in cases)}/{len(cases)} structured probes")
    for r in cases:
        if not r["passed"]:
            print(r)


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("out", type=Path)
    main(cli.parse_args().out)
