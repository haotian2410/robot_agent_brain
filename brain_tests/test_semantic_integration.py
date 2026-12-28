"""The production planner crosses the same R1 admission and receipt boundaries as the full planner."""

import ast
import json
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
from test_reliability_r1_store import payload
from test_v4_planner import Fake, plan, rgb, skill

from robot_agent_brain.semantic_context import ACTIVE, VISUAL
from robot_agent_brain.semantic_planning import inheritance, revision
from robot_agent_brain.semantic_planning.edit_fields import Ledger
from robot_agent_brain.semantic_planning.frame import Frame, request_scope
from robot_agent_brain.semantic_planning.geometry import CURRENT, use_ledger
from robot_agent_brain.semantic_planning.lifecycle import _typed_references
from robot_agent_brain.semantic_planning.references import Member
from robot_agent_brain.v4.vision import (
    RealVisionProvider,
    SimulationVisionProvider,
    preview,
)
from robot_agent_brain.web.protocol import digest
from robot_agent_brain.web.replies import render
from robot_agent_brain.web.task_store import TaskStore


def test_production_planning_is_self_contained():
    root = Path(inheritance.__file__).parent
    assert {p.name for p in root.iterdir()} >= {"aliases.json", "terms.tsv"}
    for path in root.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.ImportFrom):
                assert not (node.module or "").startswith(("scripts.", "brain_tests."))
            if isinstance(node, ast.Name):
                assert node.id not in {"LocalLab", "monkeypatch", "pytest"}


@pytest.mark.parametrize("mode", ["sim_truth", "sim_vision", "real"])
def test_frame_cannot_leak_between_requests(mode):
    engine = NS(names=NS())
    record = {"session": "one", "payload": {"command": "One"}}
    with (
        pytest.raises(RuntimeError, match="leave"),
        request_scope(engine, NS(), record, mode) as frame,
    ):
        assert VISUAL.get() is frame
        assert ACTIVE.get() is (frame if mode == "sim_truth" else None)
        assert (CURRENT.get() is not None) == (mode == "sim_truth")
        raise RuntimeError("leave")
    assert ACTIVE.get() is VISUAL.get() is CURRENT.get() is None
    with request_scope(None, NS(), record, mode) as frame:
        assert frame is None


@pytest.mark.parametrize(
    "quote",
    [
        "该操作作废",
        "取消刚才的删除请求。",
        "Forget the previous request.",
        "Withdraw this instruction!",
    ],
)
def test_single_uncommitted_goal_can_be_withdrawn(quote):
    revision.withdraw(quote, 1, "请删除工具。")
    with pytest.raises(ValueError):
        revision.withdraw(quote, 2, "请删除工具。")


@pytest.mark.parametrize(
    "quote",
    [
        "不许取消之前的请求",
        "不要取消",
        "撤回刚才的移动操作",
        "取消并删除物体",
        "取消后还要删除",
        "这个请求作废吗？",
        "Don't cancel",
        "Do not forget the previous request.",
        "别忘了删除",
        "不要作废当前任务",
        "Forget the task and delete another one.",
        "增加一个",
        "这个任务作废再新增",
        "红色的",
    ],
)
def test_cancellation_is_not_an_action_grant(quote):
    with pytest.raises(ValueError):
        revision.withdraw(quote, 1, "删除工具")


@pytest.mark.parametrize(
    "text,valid",
    [
        ("余下那一个要绿色。", True),
        ("剩下的那个要绿色。", True),
        ("另一个是绿色的。", False),
        ("剩下的那个不要绿色", False),
        ("余下的要绿色吗？", False),
        ("余下的要绿色还是白色？", False),
        ("The other one is green.", False),
    ],
)
def test_complement_needs_a_request_and_confirmed_subject(text, valid):
    member = Member("r1", 23, "block", "asset-3", True)
    ctx = NS(
        details={"revisable_field": "color", "scope_set": {"remaining": [23]}},
        roles={"other_member": member},
    )
    with use_ledger(Ledger(text, NS(extract=lambda _: ()), {})):

        def choose():
            return inheritance.choose(
                ctx,
                NS(current=text),
                {"intent": "color_result", "role": "other_member", "color": "绿色"},
            )

        if valid:
            assert choose()["steps"][0]["refs"] == {"exclude": "r1"}
            assert ctx.expected_id == 23
            ctx.details["scope_set"]["remaining"].append(99)
            with pytest.raises(ValueError):
                choose()
        else:
            with pytest.raises(ValueError):
                choose()


def test_handle_repairs_do_not_invent_or_redirect_references():
    step = {
        "id": "n2",
        "quote": "再把它改成绿色",
        "instruction": "把n1生成的物体改成绿色",
        "refs": {"target": "n1.created_set"},
    }
    draft = {"intent": "new_task", "steps": [{"id": "n1", "quote": "加一个方块"}, step]}
    audit = {}
    result = _typed_references(draft, audit)["steps"][1]
    assert result == {k: v for k, v in step.items() if k != "instruction"}
    assert audit["quoted_steps"] == ["n2"]
    for partial in [
        {"refs": {}},
        {"quote": "它"},
        {"instruction": "把n3改成绿色"},
        {"refs": {"target": "p1.focus"}},
    ]:
        example = {**draft, "steps": [draft["steps"][0], {**step, **partial}]}
        assert _typed_references(example, {}) == example


@pytest.mark.parametrize(
    "locale,question",
    [
        ("zh-CN", "当前目录没有这件物品，请换一种物品。"),
        ("en-US", "This object is unavailable. Which one should I add?"),
    ],
)
def test_model_decline_is_not_a_broken_service(locale, question):
    message = {
        "outcome": "failed",
        "turn_kind": "unsupported_task",
        "turn_status": "unsupported_task",
        "clarification_question": question,
        "reply": None,
    }
    response = render(message, locale)
    assert response["error"]["code"] == "unsupported_task"
    assert response["reply"] == question
    assert render(response, locale)["reply"] == question
    assert (
        "ValueError"
        not in render(
            dict(message, clarification_question="ValueError: broken"), locale
        )["reply"]
    )
    assert (
        "ValueError"
        not in render(dict(message, error={"code": "worker_failed"}), locale)["reply"]
    )


def test_optional_receipt_write_failure_does_not_reopen_terminal_task(tmp_path):
    store = TaskStore(tmp_path / "tasks.db")
    try:
        session = store.activate("user")
        submitted = payload(session)
        item, _ = store.submit(submitted)
        task = item["id"]
        store.db.execute(
            "CREATE TRIGGER reject_note BEFORE INSERT ON semantic_receipts "
            "BEGIN SELECT RAISE(ABORT, 'optional metadata unavailable'); END"
        )
        completed = {"outcome": "scene_updated", "executed": False, "reply": "已更新"}
        assert store.update(
            task, "done", completed, terminal=True, semantic_receipt="{}"
        )
        assert not store.update(task, "failed", {"outcome": "failed"})
        existing, fresh = store.submit(submitted)
        assert not fresh and existing["result"] == completed and existing["terminal"]
        assert store.preceding_semantics(session, task + 1) is None
        assert (
            tmp_path / "_diagnostics" / str(task) / "semantic_receipt_write.json"
        ).exists()
    finally:
        store.close()


def test_private_evidence_validated_with_owner_revision_digest_and_outcome(tmp_path):
    store = TaskStore(tmp_path / "tasks.db")
    try:
        session = store.activate("user")
        before = {"scene_id": 0, "objects": []}
        item, _ = store.submit(payload(session, scene=before))
        task = item["id"]
        note = {
            "version": 1,
            "catalog": "one",
            "request": "key",
            "commits": 0,
            "before_digest": digest(before),
            "after_digest": digest(before),
            "outcome": "clarification_required",
        }
        store.update(
            task,
            "done",
            {"outcome": "clarification_required"},
            terminal=True,
            semantic_receipt=json.dumps(note),
        )
        frame = Frame(
            NS(names=NS(revision="one")),
            NS(tasks=store),
            {"id": task + 1, "session": session, "payload": {"scene": before}},
        )
        assert frame.lookup()["request"] == "key"
        assert frame.lookup("unrelated") is None
        assert store.preceding_semantics("other", task + 1) is None
        frame.engine.names.revision = "two"
        assert frame.lookup() is None
        frame.engine.names.revision = "one"
        frame.record["payload"]["scene"] = {**before, "scene_version": 2}
        assert frame.lookup() is None
        frame.record["payload"]["scene"] = before
        for change in [
            {"request": "other"},
            {"outcome": "failed"},
            {"version": 5},
            {"commits": 1},
        ]:
            store.db.execute(
                "UPDATE semantic_receipts SET body=? WHERE task_id=?",
                (json.dumps({**note, **change}), task),
            )
            assert frame.lookup() is None
    finally:
        store.close()


@pytest.mark.parametrize(
    "mode,provider",
    [("real", RealVisionProvider), ("sim_vision", SimulationVisionProvider)],
)
@pytest.mark.parametrize(
    "state", ["clear", "unlocated", "ambiguous", "unknown", "busy", "stale", "memory"]
)
def test_camera_receipts_are_observation_scoped(mode, provider, state, tmp_path):
    source = provider(rgb(), 3)
    token = source.meta["observation_id"]
    calls = []

    class InputOnly:
        def parse(self, text, trace, *, visual):
            calls.append(text)
            assert visual
            return {"operation": "PickUp"}, ["token"]

        def ground(self, task, text, tokens, obs, arms, trace, *, visual):
            assert visual and set(obs) == set(source.meta) | {"objects"}
            absent = {
                "unlocated": "not_observed",
                "ambiguous": "ambiguous_instance",
            }.get(state)
            trace["robot_slots"] = {
                "missing": {"s": absent} if absent else {},
                "operands": {"s": {"name": "甲"}},
            }
            return {"s": None if absent else 1, "arm": "arm1"}

    model = Fake(plan(skill("PickUp")))
    hands = (
        None
        if state == "unknown"
        else {
            "observation_id": "old" if state == "stale" else token,
            "hands": {"arm1": 1 if state == "busy" else None},
        }
    )
    memory = [] if state != "memory" else [{"goal": "previous", "executed": False}]
    if memory:
        model.task = {"user_turn": "抓起甲", "decision": plan(skill("PickUp"))}
    folder = tmp_path / "case"
    scope = VISUAL.set(NS(engine=InputOnly()))
    try:

        def run():
            return preview(
                model,
                folder,
                source,
                "抓起甲",
                mode=mode,
                memory=memory,
                confirmed_hands=hands,
            )

        if state == "stale":
            with pytest.raises(ValueError, match="stale_hand_evidence"):
                run()
            assert not calls and not (folder / "manifest.json").exists()
            return
        response = run()
        assert bool(calls) == (state in {"clear", "unlocated", "ambiguous"})
        assert not response["executed"] and not response["dispatchable"]
        assert not (folder / "commands.json").exists()
        assert ("task_skills" in model.calls) == (state not in ("clear", "unlocated"))
        if state == "unlocated":
            assert (
                response["predicted"] == {} and response["status"] == "review_required"
            )
            review = json.loads((folder / "task.review.json").read_text())
            target = review["commands"][0]["parameters"]
            assert target["target"] is None and target["needs_localization"]
            assert target["target_semantics"] == {"name": "甲"}
            assert review["observation"]["observation_id"] == token
    finally:
        VISUAL.reset(scope)


@pytest.mark.parametrize(
    "text",
    [
        "取消刚才那条指令。",
        "放弃之前的这次任务",
        "撤回当前的那项计划",
        "取消上一笔操作！",
    ],
)
def test_pending_goal_can_have_time_and_demonstrative(text):
    revision.withdraw(text, 1, "调整物品颜色")
    with pytest.raises(ValueError):
        revision.withdraw(text, 2, "调整物品颜色")


@pytest.mark.parametrize(
    "text",
    [
        "放弃之前的那条移动指令",
        "不要撤回当前的那项任务",
        "取消刚才那个请求再移动",
        "取消那项操作吗？",
    ],
)
def test_withdrawal_never_authorizes_unrelated_action_or_negative(text):
    with pytest.raises(ValueError):
        revision.withdraw(text, 1, "把一个物体改色")


@pytest.mark.parametrize(
    "size,shape",
    [
        ((640, 480), (1280, 960)),
        ((600, 900), (853, 1280)),
        ((1920, 1080), (1920, 1080)),
    ],
)
def test_small_rgb_evidence_uses_whole_frame_without_altering_export(size, shape):
    from PIL import Image

    from robot_agent_brain.v4.vision import _observation_view

    image = Image.new("RGB", size)
    scene_hash = image.tobytes()
    exposed = _observation_view(image)
    assert exposed.size == shape
    assert image.size == size and image.tobytes() == scene_hash
    if max(size) >= 1280:
        assert exposed is image


@pytest.mark.parametrize(
    "code",
    [
        "quick_command_unsupported",
        "quick_platform_unsupported",
        "quick_scene_changed",
        "quick_gripper_occupied",
    ],
)
@pytest.mark.parametrize(
    "locale,check", [("zh-CN", "未下发"), ("en-US", "Nothing was sent")]
)
def test_rejected_presets_suggest_a_nonexecuting_recovery(code, locale, check):
    packet = {
        "outcome": "failed",
        "error": {"code": code, "message": "ValueError: file name"},
    }
    answer = render(packet, locale)["reply"]
    assert check in answer
    assert code not in answer and "ValueError" not in answer
    assert check not in render(packet, locale, blocked=True)["reply"]
    assert check not in render(dict(packet, execution={"ok": False}), locale)["reply"]


def test_initial_read_only_failure_requires_proof_before_reporting_a_world():
    from robot_agent_brain.contracts.scene import SceneConfig
    from robot_agent_brain.web.service import _read_only_identity

    world = SceneConfig(
        scene_schema_version=1,
        scene_id=2,
        scene_version=7,
        scene_name="Desk",
        scene_sub_version=1,
        objects=[],
    )
    calls = []

    def read_live(**kwargs):
        calls.append(kwargs)
        return world

    session = NS(
        scene=None,
        sync_state="synchronized",
        platform=NS(
            browser_id="one", session_id="active", read_live=read_live, lease=None
        ),
    )
    request = NS(browserID="one", sessionID="active", sceneDigest=digest(world))
    assert _read_only_identity(session, request, verify_initial=True) == {
        "scene_id": 2,
        "scene_version": 7,
        "scene_sub_version": 1,
        "sceneDigest": request.sceneDigest,
        "commitReceipts": [],
    }
    assert calls == [{"lease_snapshot": False, "remember_allocator": False}]
    assert session.scene is None and session.platform.lease is None
    request.sceneDigest = "changed"
    assert _read_only_identity(session, request, verify_initial=True) == {}
    request.browserID = "different"
    assert _read_only_identity(session, request, verify_initial=True) == {}
    assert len(calls) == 2


@pytest.mark.parametrize("language", ["zh-CN", "en-US"])
@pytest.mark.parametrize(
    "code", ["unconfirmed_position", "unconfirmed_color", "unconfirmed_exclusion"]
)
def test_unpublished_semantic_veto_is_a_local_clarification(language, code):
    from robot_agent_brain.errors import SceneCommitRejected
    from robot_agent_brain.semantic_planning.constraints import ISSUES, UnverifiedEdit

    def reject(*_):
        raise ValueError(code)

    frame = NS(record={"response_language": language}, check_effect=reject)
    with pytest.raises(UnverifiedEdit) as exc:
        Frame.precommit(frame, {}, {}, "scene_edit")
    assert isinstance(exc.value, SceneCommitRejected)
    issue = exc.value.issue
    assert issue.clarification_question == ISSUES[code][language == "en-US"]
    assert issue.code == code and not issue.retryable


def test_no_relabel_of_unrelated_or_transport_failures():
    from robot_agent_brain.errors import SceneCommitRejected
    from robot_agent_brain.semantic_planning.constraints import UnverifiedEdit

    def unknown(*_):
        raise ValueError("invariant_failed")

    def timeout(*_):
        raise TimeoutError("unconfirmed_target")

    with pytest.raises(SceneCommitRejected) as exc:
        Frame.precommit(NS(check_effect=unknown), {}, {}, "scene_edit")
    assert not isinstance(exc.value, UnverifiedEdit)
    with pytest.raises(TimeoutError):
        Frame.precommit(NS(check_effect=timeout), {}, {}, "scene_edit")


def test_multiple_siblings_produce_no_concrete_target_until_answered():
    state = Member("r1", 91, "block", "asset-3")
    other = Member("r1", None, "block", "asset-3", True, (46, 55))
    ctx = NS(
        engine=NS(names=NS(revision="one")),
        roles={"same_subject": state, "other_member": other},
        details={"revisable_field": "color", "scope_set": {"remaining": [46, 55]}},
    )
    text = "另一件请涂蓝。"
    with use_ledger(Ledger(text, NS(extract=lambda _: ()), {})):
        result = inheritance.choose(
            ctx,
            NS(current=text),
            {"intent": "color_result", "color": "蓝", "role": "other_member"},
        )
        assert result["steps"][0]["refs"] == {"exclude": "r1"}
        plan = inheritance.materialize(ctx, NS(instruction=text), ctx.edit49)
    assert ctx.expected_id is None
    (operand,) = plan.scene_edit.entities
    assert operand.exclude_scene_object_ids == [91]
    assert (
        not operand.scene_object_ids
        and not operand.all_available
        and operand.count == 1
    )


@pytest.mark.parametrize(
    "answer,accept",
    [
        ("最左边的。", True),
        ("这两件中最左边那件。", True),
        ("剩下两件中最右边的。", True),
        ("最左边的两件", False),
        ("剩下三件中最右边的", False),
        ("左边两个都要。", False),
        ("不要最右边的", False),
        ("最左边的还是最右边的？", False),
        ("the rightmost two", False),
        ("the leftmost one", True),
    ],
)
def test_candidate_pool_extent_cannot_expand_an_action(answer, accept):
    from robot_agent_brain.semantic_planning.candidates import _restriction

    if accept:
        assert _restriction(answer, pool_size=2)["selection"] in (
            "rightmost",
            "leftmost",
        )
    else:
        with pytest.raises(ValueError):
            _restriction(answer, pool_size=2)


@pytest.mark.parametrize(
    "answer,expected",
    [
        ("编号 72。", 72),
        ("#72", 72),
        ("ID 72", 72),
        ("object #98", 98),
        ("98号", 98),
        ("#71", "clarify"),
        ("实例编号 201", "clarify"),
        ("#71 和 #72", None),
        ("不要 #72", None),
        ("把 #72 改白", None),
        ("72", None),
        ("换成 #72 吗？", None),
        ("not #72", None),
        ("move #72", None),
        ("72 cm", None),
    ],
)
def test_displayed_id_is_scoped_to_the_same_pending_role(monkeypatch, answer, expected):
    from robot_agent_brain.context_v3.contracts import Pointer, Snapshot
    from robot_agent_brain.semantic_planning import candidates

    ptr = Pointer((72, 98), ("box", "box"), 8, "sceneA", (("v72",), ("v98",)))
    select = NS(ids={"c1": 72, "c2": 98}, pool=("r1", ptr, "update_properties"))
    frame = Frame(None, None, {"response_language": "en-US"})
    view = Snapshot(answer, '{"references":{}}', "abc", {"r1": ptr})
    monkeypatch.setattr(candidates, "offer", lambda *_: None)
    assert candidates.explicit_choice(view, None, frame) is view
    assert frame.display_choice is None
    monkeypatch.setattr(candidates, "offer", lambda *_: select)
    result = candidates.explicit_choice(view, None, frame)
    if expected is None:
        assert result is view and frame.display_choice is None
    elif expected == "clarify":
        assert result is view and frame.display_choice["intent"] == "clarify"
        assert frame.expected_id is None
    else:
        assert view.pointers == {"r1": ptr} and result.pointers["r1"] == ptr
        new = result.pointers["r2"]
        assert new.ids == (expected,) and new.identity == ((f"v{expected}",),)
        assert frame.expected_id == expected
        assert frame.display_choice == {
            "intent": "update",
            "steps": [{"id": "p1", "quote": answer, "edit": {"target": {"ref": "r2"}}}],
        }


def test_external_landmark_cannot_alias_a_same_payload_action():
    from robot_agent_brain.models.edit_roles import _scope_placement_reference

    anchor = {
        "anyOf": [
            {"type": "object", "properties": {"use": {"type": "integer"}}},
            {"$ref": "#/$defs/TaskEntityWire"},
        ]
    }
    rule = {"properties": {"rf": anchor}}
    definitions = {
        "TaskEntityWire": {"properties": {"n": {"type": "string"}}},
        "PlacementGoal": {"anyOf": [rule]},
    }
    for roles in [{}, {"target": {"shape": 1}}, {"reference": {"box": 2}}]:
        _scope_placement_reference(definitions, roles)
        assert rule["properties"]["rf"] is anchor
    _scope_placement_reference(definitions, {"reference": {"box": 1}})
    assert rule["properties"]["rf"]["anyOf"] == [{"$ref": "#/$defs/BoundLandmark"}]
    assert definitions["BoundLandmark"]["properties"]["n"]["enum"] == ["box"]
    assert len(anchor["anyOf"]) == 2
    assert "enum" not in definitions["TaskEntityWire"]["properties"]["n"]


@pytest.mark.parametrize(
    "quote",
    [
        "算了，取消。",
        "取消，不要了！",
        "Forget it. Cancel that!",
        "Never mind, cancel the plan.",
    ],
)
def test_repeated_complete_session_control_can_drop_pending_steps(quote):
    from robot_agent_brain.context_v3.manifest_safety import check_cancel
    from robot_agent_brain.web.recovery import control

    assert control(quote) == "cancel"
    check_cancel(quote=quote, pending=3)


@pytest.mark.parametrize(
    "quote",
    [
        "取消第二个，其他继续",
        "不要取消，等等。",
        "取消，改成红色。",
        "算了，取消吗？",
        "Cancel the first step.",
        "Don't cancel it.",
        "Cancel, move the box.",
        "Never mind?",
        "。！",
        "",
    ],
)
def test_other_input_is_not_a_complete_cancel_command(quote):
    from robot_agent_brain.web.recovery import control

    assert control(quote) != "cancel"


@pytest.mark.parametrize("locale,key", [("zh-CN", "未取消"), ("en-US", "unchanged")])
def test_uncertain_cancellation_reports_what_is_still_pending(locale, key):
    result = render(
        {"outcome": "failed", "error": {"code": "context_cancel_scope_invalid"}}, locale
    )
    assert key in result["reply"]


@pytest.mark.parametrize("order", [(44, 8, 53), (8, 44, 53), (53, 8, 44)])
@pytest.mark.parametrize("table", [True, False])
def test_bind_verified_color_in_presence_of_unlabelled_siblings(table, order):
    from robot_agent_brain.semantic_planning.edits import MoveBinder
    from robot_agent_brain.semantic_planning.parser import Abstain

    colored = {8: "#0000FF", 53: "#FFFF00"}
    asset = NS(metadata_ref="model:orb", is_table=False, tags=(), color_tags=())
    editor = NS(
        assets=NS(resolve=lambda *args: asset),
        table_metadata_ref="model:desk",
        _default_surface_id=lambda *_: 1,
    )
    # Colour publication policy needs an OLS index. This unit test uses
    # the edit binder's selection interface only.
    binder = MoveBinder.__new__(MoveBinder)
    binder.editor = editor
    binder.assets = editor.assets
    binder.defaults = None
    binder.names = NS(options=lambda _: [asset])
    idx = NS(
        metadata_type=lambda n: "model",
        metadata_ref=lambda n: "model:orb",
        semantic_objects=lambda: [NS(object_id_in_scene=i) for i in order],
        semantic=lambda n: NS(support=1),
        component=lambda n, _: (
            NS(properties={"forceOverrideColor": colored[n]}) if n in colored else None
        ),
    )
    role = NS(name="orb", selection=None, color="#0000FF", table=table)
    assert binder.bind(None, idx, role) == (8, asset)
    colored[44] = "#0000FF"
    with pytest.raises(Abstain, match="grounding_ambiguous"):
        binder.bind(None, idx, role)
    colored.clear()
    with pytest.raises(Abstain, match="unknown_color_evidence"):
        binder.bind(None, idx, role)
    colored.update(dict.fromkeys(order, "#FFFF00"))
    with pytest.raises(Abstain, match="grounding_missing"):
        binder.bind(None, idx, role)


@pytest.mark.parametrize("kind,available", [("table", False), ("tool", True)])
def test_reference_menu_distinguishes_a_peer_from_the_workspace(kind, available):
    view = NS(
        memory={
            "recent": [{"steps": [{"roles": {"created_set": "r1", "reference": "r2"}}]}]
        },
        fresh=False,
        pending=(),
        blocked=None,
        candidates=set(),
        pointers={
            "r1": NS(ids=(21,), kinds=("cylinder",)),
            "r2": NS(ids=(99,), kinds=(kind,)),
        },
    )
    roles = revision.compact_roles(view)
    assert bool(roles) == available
    if available:
        assert roles == {"original_reference": "r2", "newly_created": "r1"}


@pytest.mark.parametrize(
    ("text", "members", "subtraction"),
    [
        ("在它左侧增加一件工具", False, False),
        ("Add a tool behind it.", False, False),
        ("在它们前方添加一件工具", True, False),
        ("Add a tool to the right of the other object.", False, True),
        ("在它左侧加个杯子，再移走除了它之外的物体", False, True),
    ],
)
@pytest.mark.parametrize("created", [True, False])
@pytest.mark.parametrize("support_history", [True, False])
def test_relative_creation_uses_structural_roles_without_changing_prior_receipts(
    text, members, subtraction, support_history, created
):
    from robot_agent_brain.context_v3.manifest import protocol
    from robot_agent_brain.semantic_planning import projection

    pointers = {"r1": NS(ids=(7, 8) if members else (7,))}
    if support_history:
        pointers["r2"] = NS(ids=(95,))
    view = NS(
        current=text,
        pointers=pointers,
        candidates=set(),
        fresh=False,
        by_alias={},
        pending=(),
        confirmable=None,
        state=NS(blocked=False),
        blocked=False,
        memory={
            "last_created_set": "r1",
            "previous_focus": "r1",
            "goal_state": "completed",
        },
    )
    if not created:
        view.memory.pop("last_created_set")
    baseline = protocol.wire(view)
    token = ACTIVE.set(NS(enabled=True, details={}))
    try:
        with use_ledger(Ledger(text, NS(extract=lambda _: ()), {})):
            _, data, updated = projection.enrich(
                lambda v, *_: ("", {"memory": v.memory}, protocol.wire(v)), view, None
            )
    finally:
        ACTIVE.reset(token)
    assert data["memory"] == view.memory
    assert baseline == protocol.wire(view)

    def step(role):
        return {"id": "n1", "refs": {role: "r1"}, "quote": text}

    def check(role):
        raw = {"intent": "follow_up", "steps": [step(role)]}
        protocol.validate(raw, baseline)
        protocol.validate(raw, updated)

    check("reference")
    for role, allowed in (("members", members), ("exclude", subtraction)):
        if allowed:
            check(role)
        else:
            with pytest.raises(ValueError, match="context_schema"):
                check(role)
    # The second step can still refer to a set created by the first.
    protocol.validate(
        {
            "intent": "follow_up",
            "steps": [
                step("reference"),
                {
                    "id": "n2",
                    "quote": "move them",
                    "refs": {"members": "n1.created_set"},
                },
            ],
        },
        updated,
    )


def test_later_subject_does_not_inherit_earlier_creation_capabilities():
    from robot_agent_brain.semantic_planning import projection

    source = "Add a tool on its left"
    view = NS(
        current=source,
        pending=(),
        pointers={"r1": NS(ids=(12,)), "r2": NS(ids=(34,))},
        blocked=False,
        state=NS(blocked=False),
    )
    payload = {
        "memory": {
            "goal_state": "completed",
            "last_created_set": "r1",
            "previous_focus": "r2",
        }
    }
    token = ACTIVE.set(NS(enabled=True, details={}))
    try:
        with use_ledger(Ledger(source, NS(extract=lambda _: ()), {})):
            assert projection.enrich(lambda *_: ("base", payload, {}), view, None) == (
                "base",
                payload,
                {},
            )
    finally:
        ACTIVE.reset(token)


@pytest.mark.parametrize(
    ("text", "name", "op", "paint"),
    [
        ("Change the orb to blue.", "orb", "update_properties", "#0000FF"),
        ("把圆球涂成紫色。", "圆球", "update_properties", "#800080"),
        ("Delete the orb.", "orb", "remove", None),
        ("删除圆球。", "圆球", "remove", None),
    ],
)
@pytest.mark.parametrize("order", [(30, 9), (9, 30)])
def test_named_selection_keeps_the_edit_but_never_selects_a_candidate(
    text, name, op, paint, order
):
    from robot_agent_brain.semantic_planning.binding import MultipleMatches
    from robot_agent_brain.semantic_planning.edit_fields import Fields
    from robot_agent_brain.semantic_planning.edits import MoveBinder
    from robot_agent_brain.semantic_planning.words import Role

    class Tied(MoveBinder):
        def compile(self, slots, text, scene, trace):
            raise MultipleMatches(
                {n: NS(metadata_ref="model:orb", name="orb") for n in order}
            )

        def preview(self, *args, **kwargs):
            pytest.fail("an unbound selector must not preview an effect")

    binder = Tied.__new__(Tied)
    binder.names = NS(revision="catalog")
    trace = {"semantic_ms": 0.0}
    ledger = NS(
        source=text,
        gaps=text.replace(name, " "),
        slots=lambda operation, _: Fields(operation, Role(name), paint),
    )
    with use_ledger(ledger):
        proposal, fence, draft = binder.edit(text, op, (), None, trace)
    assert not draft and trace["choice_required"] == [9, 30]
    assert proposal.instruction == text
    (target,) = proposal.scene_edit.entities
    (action,) = proposal.scene_edit.operations
    assert not target.scene_object_ids and not target.all_available
    assert target.semantic_name == "orb" and target.count == 1
    assert action.operation == op and action.target == target.entity_id
    if paint:
        assert action.properties == {"color": paint}
    with pytest.raises(ValueError, match="unconfirmed_target"):
        fence({}, {})
    assert not fence.verified


@pytest.mark.parametrize(
    "detail",
    ["reference", "table", "color", "rank", "new_en", "new_zh", "mixed", "move", "add"],
)
def test_named_selection_cannot_drop_constraints(detail):
    from robot_agent_brain.semantic_planning.edit_fields import Fields
    from robot_agent_brain.semantic_planning.edits import MoveBinder
    from robot_agent_brain.semantic_planning.words import Role

    matches = {
        1: NS(metadata_ref="model:k", name="orb"),
        2: NS(metadata_ref="model:m" if detail == "mixed" else "model:k", name="orb"),
    }
    slots = Fields(
        detail if detail in {"move", "add"} else "remove",
        Role(
            "orb",
            table=detail == "table",
            color="#00FF00" if detail == "color" else None,
            selection="leftmost" if detail == "rank" else None,
        ),
        reference=Role("box") if detail == "reference" else None,
    )
    text = {"new_en": "delete the new    ", "new_zh": "删除新的  "}.get(
        detail, "delete the   "
    )
    assert MoveBinder.selection_turn(None, slots, NS(gaps=text), matches) is None


def _proposal_fixture(text, count=2, ud=True):
    """Two instances of the same catalogue entry, no resolver order guarantee."""
    from robot_agent_brain.semantic_planning.edits import MoveBinder
    from robot_agent_brain.semantic_planning.parser import Span, Token

    word = "orb" if text.isascii() else "圆球"
    first = text.lower().index(word)
    noun = Span(first, first + len(word), word)
    names = NS(revision="catalog", extract=lambda _: [noun], titles={word})
    models = [NS(metadata_ref="orb-asset", name="orb") for _ in range(count)]

    class Local(MoveBinder):
        def candidates(self, scene, index, target):
            assert target.name == word
            return {17 - n: model for n, model in enumerate(models)}

    binder = Local.__new__(Local)
    binder.names = names
    ctx = NS(
        roles={"newly_created": Member("r1", 17, "orb", "orb-asset")},
        session=NS(scene=NS(objects=[])),
        engine=NS(binder=binder),
        details={},
    )
    trace = {}
    if ud:
        token = Token(noun.start, noun.end, noun.key, 2, "NOUN", "obj", 1, word)
        trace["ud"] = {"tokens": [vars(token)]}
    return ctx, Ledger(text, names, trace)


@pytest.mark.parametrize(
    "text",
    ["Delete the orb.", "删除圆球。", "把圆球涂成紫色。", "Change the orb to blue."],
)
@pytest.mark.parametrize("wire", ["result", "follow_up"])
def test_history_role_cannot_choose_a_plain_ambiguous_name(text, wire):
    ctx, ledger = _proposal_fixture(text)
    remove = text.startswith(("Delete", "删除"))
    raw = {
        "intent": "remove_result" if remove else "color_result",
        "role": "newly_created",
    }
    if wire == "follow_up":
        raw = {
            "intent": "follow_up",
            "steps": [{"quote": text, "refs": {"target": "newly_created"}}],
        }
    trace = json.dumps(ledger.trace)
    with use_ledger(ledger):
        choice = inheritance.unresolved_name(ctx, NS(current=text), raw)
    assert choice == {"intent": "new_task", "steps": [{"id": "n1", "quote": text}]}
    assert json.dumps(ledger.trace) == trace
    assert ctx.details == {"choice_required": [16, 17]}
    (entity,) = ctx.edit49.question.scene_edit.entities
    (action,) = ctx.edit49.question.scene_edit.operations
    assert not entity.scene_object_ids and not entity.exclude_scene_object_ids
    assert action.operation == ("remove" if remove else "update_properties")
    assert bool(action.properties) == (not remove)
    with pytest.raises(ValueError, match="unconfirmed_target"):
        ctx.fence({}, {})


@pytest.mark.parametrize(
    "text,count",
    [
        ("Delete the new orb.", 2),
        ("删除新圆球。", 2),
        ("Delete the other orb.", 2),
        ("删除圆球。", 1),
        ("Change the orb to blue.", 1),
        ("把原来的圆球改成蓝色。", 2),
    ],
)
def test_name_guard_does_not_erase_a_reference_or_modify_unique_operands(text, count):
    ctx, ledger = _proposal_fixture(text, count)
    raw = {
        "intent": "color_result" if ledger.colors else "remove_result",
        "role": "newly_created",
    }
    with use_ledger(ledger):
        assert inheritance.unresolved_name(ctx, NS(current=text), raw) is None
    assert not ctx.details and not hasattr(ctx, "edit49")


def test_parse_unavailable_does_not_allow_a_tie_break_by_recency():
    text = "Delete the orb."
    ctx, ledger = _proposal_fixture(text, ud=False)
    with (
        use_ledger(ledger),
        pytest.raises(ValueError, match="context_reference_conflict"),
    ):
        inheritance.unresolved_name(
            ctx, NS(current=text), {"intent": "remove_result", "role": "newly_created"}
        )
    assert not hasattr(ctx, "edit49")
