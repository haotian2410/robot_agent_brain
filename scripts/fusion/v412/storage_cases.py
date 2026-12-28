"""V4.12 durable concurrency/feedback regression against isolated real SQLite stores.

Pass one evidence directory. All actors are simulated; no robot I/O or network.
"""

from __future__ import annotations

import json
import multiprocessing
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from robot_agent_brain.world.store import WorldError, WorldStore


def event(
    kind, data, *, revision=1, ident="e1", robot="alpha", source="control", **other
):
    return dict(
        event_id=ident,
        source=source,
        robot_id=robot,
        base_revision=revision,
        event_type=kind,
        changes=data,
        **other,
    )


def frame():
    return event(
        "observation",
        {
            "observation_id": "o0",
            "camera_id": 1,
            "image_ref": "rgb-01",
            "region_id": "counter",
            "objects": [
                {
                    "local_id": 7,
                    "kind": "drink",
                    "label": "饮料",
                    "bbox_2d": [10, 60, 150, 320],
                    "location": {"relation": "on", "target_local_id": 3},
                    "mask_ref": "mask-01",
                },
                {
                    "local_id": 3,
                    "kind": "table",
                    "label": "桌面",
                    "bbox_2d": [0, 100, 960, 820],
                },
                {
                    "local_id": 1,
                    "kind": "cabinet",
                    "label": "柜体",
                    "bbox_2d": [650, 0, 1000, 400],
                    "open_state": "closed",
                },
            ],
        },
        revision=0,
        ident="e0",
        source="brain",
    )


def grasp(**kwargs):
    return event("grasp_confirmed", {"entity_id": 1, "arm": "arm1"}, **kwargs)


def worker(path, barrier, sink, world, data):
    store = WorldStore(path)
    barrier.wait(timeout=20)
    try:
        if data == "read":
            snap = store.snapshot(world)
            last = snap["world_revision"]
            robot = snap["robots"]["alpha"]
            assert (last, robot["hands"].get("arm1"), robot["observation_id"]) in {
                (1, None, "o0"),
                (2, 1, None),
            }
            result = "snapshot"
        else:
            result = "duplicate" if store.apply(world, data)["duplicate"] else "written"
    except WorldError as exc:
        result = exc.code
    sink.put(result)


def race(store, pattern, count, processes):
    import queue

    packets = [("A", grasp())]
    expected = ["written"]
    for i in range(1, count):
        world = "A"
        data = grasp()
        if pattern == "same":
            expected.append("duplicate")
        if pattern == "overlap":
            data = event(
                "navigation_confirmed",
                {"region_id": "room"},
                ident="alt-" + str(i),
                robot="beta",
            )
            expected.append("stale_world_revision")
        if pattern == "cross":
            world = "sim-" + str(i)
            store.ensure(world, "sim_vision")
            store.apply(world, frame())
            expected.append("written")
        if pattern == "read":
            expected.append("snapshot")
            data = "read"
        packets.append((world, data))
    if processes:
        ctx = multiprocessing.get_context("spawn")
        barrier = ctx.Barrier(count)
        sink = ctx.Queue()
        jobs = [
            ctx.Process(target=worker, args=(store.path, barrier, sink, w, e))
            for w, e in packets
        ]
        for job in jobs:
            job.start()
        for job in jobs:
            job.join(30)
            assert job.exitcode == 0, job.exitcode
    else:
        barrier = threading.Barrier(count)
        sink = queue.Queue()
        with ThreadPoolExecutor(max_workers=count) as pool:
            jobs = [
                pool.submit(worker, store.path, barrier, sink, w, e) for w, e in packets
            ]
            for future in jobs:
                future.result()
    seen = sorted(sink.get(timeout=3) for _ in packets)
    if processes:
        sink.close()
    assert seen == sorted(expected), seen
    for w, _ in packets:
        assert len(store.events(w)) == 2 and store.snapshot(w)["world_revision"] == 2
    return str(seen)


def rejected(store, data, error):
    snap = store.snapshot("A")
    logs = store.events("A")
    try:
        if callable(data):
            data()
        else:
            store.apply("A", data)
    except WorldError as exc:
        assert exc.code == error, (exc.code, error)
        assert snap == store.snapshot("A") and logs == store.events("A")
        return error + " / 未写入"
    raise AssertionError("unexpected commit")


def contract_cases():
    yield "旧版本事件", grasp(revision=0), "stale_world_revision"
    yield "未来版本事件", grasp(revision=2), "stale_world_revision"
    yield "同事件号但内容冲突", grasp(ident="e0"), "event_conflict"
    yield (
        "重复使用首帧编号",
        dict(frame(), base_revision=1, event_id="e2"),
        "observation_reused",
    )
    yield "非授权事件来源", grasp(source="anonymous"), "invalid_world_event"
    yield (
        "伪造物体",
        event("grasp_confirmed", {"entity_id": 90, "arm": "arm2"}),
        "entity_unavailable",
    )
    yield (
        "禁止 bool 冒充物体 ID",
        event("grasp_confirmed", {"entity_id": True, "arm": "arm1"}),
        "invalid_world_event",
    )
    yield (
        "手臂参数错误",
        event("grasp_confirmed", {"entity_id": 1, "arm": "arm3"}),
        "invalid_world_event",
    )
    yield (
        "双臂重复持有同一物体",
        event("hands_confirmed", {"hands": {"arm1": 1, "arm2": 1}}),
        "duplicate_hold",
    )
    yield (
        "未持有就反馈放下",
        event(
            "placement_confirmed",
            {"arm": "arm1", "entity_id": 1, "target": 2, "relation": "on"},
        ),
        "holding_not_confirmed",
    )
    yield (
        "物体自引用",
        event(
            "entity_corrected",
            {"entity_id": 1, "location": {"relation": "on", "target": 1}},
        ),
        "invalid_location_cycle",
    )
    yield (
        "位置循环依赖",
        event(
            "entity_corrected",
            {"entity_id": 2, "location": {"relation": "inside", "target": 1}},
        ),
        "invalid_location_cycle",
    )
    yield (
        "写入非法绝对路径",
        event(
            "observation",
            dict(frame()["changes"], observation_id="o2", image_ref="/tmp/x"),
        ),
        "invalid_world_event",
    )
    yield (
        "写入原图字段",
        event(
            "observation",
            dict(frame()["changes"], observation_id="o2", image_base64="123"),
        ),
        "invalid_world_event",
    )
    yield (
        "相机切换沿用旧帧",
        event(
            "observation",
            dict(frame()["changes"], observation_id="o2", camera_id=2, reuse=True),
        ),
        "stale_view",
    )
    yield "负序号", grasp(sequence=-1), "invalid_world_event"
    yield (
        "正整数 ID 不接受字符串",
        event("entity_removed", {"entity_id": "1"}),
        "invalid_world_event",
    )
    yield "未知回执种类", event("delete_everything", {}), "invalid_world_event"
    yield (
        "非法机构状态",
        event("mechanism_confirmed", {"entity_id": 3, "open_state": "none"}),
        "invalid_world_event",
    )
    yield (
        "重启后跨模式复用工作区",
        lambda s: s.ensure("A", "sim_vision"),
        "world_mode_conflict",
    )


def sequence(store, case):
    first = grasp(request_id="q", sequence=6)
    store.apply("A", first)
    assert store.snapshot("A")["robots"]["alpha"]["hands"] == {"arm1": 1}
    if case == "跨连接重复握持":
        assert WorldStore(store.path).apply("A", first)["duplicate"]
    elif case == "跨机器人争用同一物体":
        return rejected(
            store, grasp(revision=2, ident="other", robot="beta"), "held_by_other_robot"
        )
    elif case == "占用手臂重复抓取另一物体":
        return rejected(
            store,
            event(
                "grasp_confirmed",
                {"arm": "arm1", "entity_id": 3},
                revision=2,
                ident="later",
            ),
            "gripper_occupied",
        )
    elif case == "移除持有物":
        return rejected(
            store,
            event("entity_removed", {"entity_id": 1}, revision=2, ident="later"),
            "cannot_remove_held_entity",
        )
    elif case == "重复序号":
        return rejected(
            store,
            grasp(revision=2, ident="later", request_id="q", sequence=6),
            "stale_sequence",
        )
    elif case == "倒序回执":
        return rejected(
            store,
            grasp(revision=2, ident="later", request_id="q", sequence=3),
            "stale_sequence",
        )
    elif case == "重复预测并读取":
        store.predict("A", "p", {"world_revision": 2})
        store.predict("A", "p", {"world_revision": 2})
        assert WorldStore(store.path).prediction("A", "p") == {"world_revision": 2}
    elif case == "异内容重复预测":
        store.predict("A", "p", {"world_revision": 2})
        return rejected(
            store,
            lambda: store.predict("A", "p", {"world_revision": 2, "hands": {}}),
            "prediction_conflict",
        )
    elif case == "预测生成期间现场改变":
        return rejected(
            store,
            lambda: store.predict("A", "p", {"world_revision": 1}),
            "stale_prediction",
        )
    elif case == "跨连接历史增量":
        log = WorldStore(store.path).events("A", after=1, limit=1)
        assert (
            len(log) == 1 and log[0]["before"]["entities"][0]["location"]["target"] == 2
        )
    elif case == "旧仿真场景写入拦截":
        store.ensure("B", "sim_vision")
        store.retire("B")
        return rejected(store, lambda: store.apply("B", frame()), "world_retired")
    elif case == "机构事件与手部事件独立":
        store.apply(
            "A",
            event(
                "mechanism_confirmed",
                {"entity_id": 3, "open_state": "open"},
                revision=2,
                ident="second",
            ),
        )
        assert store.snapshot("A")["entities"][2]["open_state"] == "open"
    elif case == "导航不清空持物":
        store.apply(
            "A",
            event(
                "navigation_confirmed",
                {"region_id": "shelf"},
                revision=2,
                ident="arrive",
            ),
        )
        assert store.snapshot("A")["entities"][0]["location"]["region_id"] == "shelf"
    elif case == "失败不回滚成功抓取":
        store.apply(
            "A",
            event(
                "execution_failed", {"reason": "navigation"}, revision=2, ident="fail"
            ),
        )
    else:
        raise AssertionError(case)
    assert store.snapshot("A")["robots"]["alpha"]["hands"] == {"arm1": 1}
    return "核对通过"


def main(folder):
    folder.mkdir(exist_ok=True, parents=True)
    rows = []

    def run(label, call):
        key = f"DB-{len(rows) + 1:02d}"
        with tempfile.TemporaryDirectory() as tmp:
            store = WorldStore(Path(tmp) / "graph.db")
            store.ensure("A")
            store.apply("A", frame())
            start = time.perf_counter()
            try:
                detail = call(store)
                ok = True
            except (WorldError, AssertionError, RuntimeError) as exc:
                detail = repr(exc)
                ok = False
            elapsed = (time.perf_counter() - start) * 1000
            (folder / (key + ".json")).write_text(
                json.dumps(store.events("A"), ensure_ascii=False, indent=2)
            )
            rows.append(
                {
                    "suite": "world_writes",
                    "id": key,
                    "input": label,
                    "passed": ok,
                    "detail": detail,
                    "ms": round(elapsed, 3),
                    "source": "SQLite + simulated events",
                }
            )

    for pattern in ("same", "overlap", "cross", "read"):
        for processes, count in ((False, 2), (False, 4), (False, 8), (True, 3)):
            run(
                f"{pattern} / {count} " + ("进程" if processes else "线程"),
                lambda s, p=pattern, c=count, x=processes: race(s, p, c, x),
            )
    for label, data, error in contract_cases():
        run(
            label,
            lambda s, d=data, e=error: rejected(
                s, (lambda: d(s)) if callable(d) else d, e
            ),
        )
    for case in (
        "跨连接重复握持",
        "跨机器人争用同一物体",
        "占用手臂重复抓取另一物体",
        "移除持有物",
        "重复序号",
        "倒序回执",
        "重复预测并读取",
        "异内容重复预测",
        "预测生成期间现场改变",
        "跨连接历史增量",
        "旧仿真场景写入拦截",
        "机构事件与手部事件独立",
        "导航不清空持物",
        "失败不回滚成功抓取",
    ):
        run(case, lambda s, k=case: sequence(s, k))
    assert len(rows) == 50
    (folder / "cases.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2))
    print(
        len(rows), sum(r["passed"] for r in rows), [r for r in rows if not r["passed"]]
    )
    if not all(r["passed"] for r in rows):
        raise SystemExit(1)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
