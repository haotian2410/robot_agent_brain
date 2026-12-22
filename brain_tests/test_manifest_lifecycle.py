"""Web checkpoints, privilege boundaries and command/receipt ownership for the manifest."""

from types import SimpleNamespace as Obj

import pytest
from test_context_v3_checkpoints import MOVE, NEXT, LocalWorker
from test_context_v3_safety_audit import session
from test_manifest_diff import old
from test_recolored_selection import item, scene_

from robot_agent_brain.context_v3.manifest import entry
from robot_agent_brain.context_v3.manifest.diff import decode
from robot_agent_brain.context_v3.manifest.edits import _change_name
from robot_agent_brain.context_v3.manifest.effects import finalize, finish
from robot_agent_brain.context_v3.manifest.entry import compile_run
from robot_agent_brain.context_v3.manifest.runtime import Run
from robot_agent_brain.context_v3.manifest.view import build
from robot_agent_brain.context_v3.manifest_safety import check_operation
from robot_agent_brain.context_v3.selection_evidence import selection_attested
from robot_agent_brain.contracts.turn import BrainTurn


def fresh(view, *texts):
    return decode(
        dict(
            intent="new_task",
            steps=[dict(id=f"n{i}", quote=t) for i, t in enumerate(texts, 1)],
        ),
        view,
    )


@pytest.fixture
def worker(tmp_path, monkeypatch):
    w = LocalWorker(tmp_path, monkeypatch)
    w.agent.config.context_mode = w.pipeline.context_mode = "v3.1"

    def read(_, view):
        w.calls.append(view.current)
        return fresh(view, view.current)

    monkeypatch.setattr(entry, "read", read)
    return w


def test_migrate_v3_checkpoint_commit_restart_then_independent(worker):
    assert worker.session.conversation_memory.manifest is None
    result = worker.turn(2)
    assert result["outcome"] == "scene_updated", result
    worker.restart()
    memory = worker.session.conversation_memory
    assert worker.x() == pytest.approx(0.455)
    assert memory.manifest.owner == "A"
    assert memory.manifest.revisions[-1].superseded == list(
        memory.manifest.legacy_map.values()
    )
    assert (
        memory.manifest.revisions[-1].completed == memory.manifest.revisions[-1].order
    )
    assert not worker.session.pending_conversation_turn_id
    assert not build(worker.session, "A", NEXT, "3").pending
    assert worker.turn(3, NEXT)["outcome"] == "scene_updated"
    worker.restart()
    assert worker.edits == worker.calls == [MOVE, NEXT]
    assert len(worker.session.conversation_memory.manifest.revisions) >= 2


@pytest.mark.parametrize("output", ["created_set", "reference"])
def test_missing_typed_result_rejected_before_scenewrite(worker, monkeypatch, output):
    from robot_agent_brain.web.protocol import digest

    def read(_, view):
        return decode(
            dict(
                intent="new_task",
                steps=[
                    dict(id="n1", quote=MOVE),
                    dict(id="n2", quote="删掉它", refs={"target": f"n1.{output}"}),
                ],
            ),
            view,
        )

    monkeypatch.setattr(entry, "read", read)
    before = digest(worker.session.scene)
    result = worker.turn(2, f"{MOVE}，删掉它")
    assert "context_result_role_invalid" in str(result), result
    assert worker.edits == [MOVE]  # first typed turn checked, no following U
    assert digest(worker.session.scene) == before
    worker.restart()
    assert digest(worker.session.scene) == before
    assert not worker.session.conversation_memory.manifest.revisions[-1].completed


def test_preparation_failure_keeps_the_already_committed_prefix(worker, monkeypatch):
    from robot_agent_brain.context_v3.manifest.runtime import Segment
    from robot_agent_brain.web.protocol import digest

    def read(_, view):
        return fresh(view, MOVE, NEXT, "把香蕉改成蓝色")

    begin = Segment.begin

    def fail_after_commit(self, session):
        result = begin(self, session)
        if self.index == 2:
            raise ValueError("context_step_result_unavailable")
        return result

    platform = worker.session.platform
    platform.lease_uncertain = False

    def committed(*a, **kw):
        _, result, trajs = worker.run_step(*a, **kw)
        platform.receipts.append(
            {
                "status": "committed",
                "transaction_id": "t1",
                "sceneDigest": digest(worker.session.scene),
            }
        )
        return Obj(request_id="local-1"), result, trajs

    monkeypatch.setattr(entry, "read", read)
    monkeypatch.setattr(Segment, "begin", fail_after_commit)
    worker.agent._run_step = committed
    report = worker.turn(2, "，".join([MOVE, NEXT, "把香蕉改成蓝色"]))
    assert (
        report["outcome"] == "failed"
        and report["error"]["code"] == "context_step_result_unavailable"
    ), report.get("error")
    assert worker.edits == [MOVE]
    assert (
        report["commitReceipts"] == platform.receipts
        and report["scene_commit_status"] == "committed"
    )
    assert report["sceneDigest"] == digest(worker.session.scene)
    rows = report["metrics"]["steps"]
    assert [(i["state"], i["attempts"]) for i in rows] == [
        ("completed", 1),
        ("stopped", 0),
        ("not_run", 0),
    ]
    assert rows[1]["request_id"] is None
    worker.restart()
    assert worker.x() == pytest.approx(0.455)
    assert MOVE not in [
        p.instruction for p in worker.session.conversation_memory.pending_context
    ]


def test_stale_client_cannot_retire_previous_plan(worker):
    before = worker.session.conversation_memory.pending_context
    result = worker.turn(2, NEXT, stale=True)
    assert result["outcome"] != "scene_updated"
    worker.restart()
    assert worker.session.conversation_memory.pending_context == before
    assert worker.x() == pytest.approx(0.445) and not worker.edits


@pytest.mark.parametrize(
    ("text", "key", "matches"),
    [
        ("the one on the right, from that table", "rightmost", True),
        ("桌上左边的工具", "leftmost", True),
        ("桌面上左边的勺子", "leftmost", True),
        ("桌面上前面的工具", "backmost", False),
        ("桌面右半边", "rightmost", False),
        ("left side of the table", "leftmost", False),
    ],
)
def test_comparing_pair_keeps_support_not_a_region(text, key, matches):
    assert selection_attested(text, key, supported_pair=True) is matches
    if "桌上" not in text:
        assert not selection_attested(text, key)


def test_changed_action_cannot_silently_keep_a_transfer():
    turn = BrainTurn.model_validate(old("p", "book", "box", 45).canonical)
    with pytest.raises(ValueError, match="motion_not_authorized"):
        check_operation(
            quote="改拿最左边的书",
            instruction=turn.instruction,
            turn=turn,
            changes={"source": {"selection": "leftmost"}},
            previous=turn,
        )


def test_replacing_two_families_with_empty_lexical_roots(monkeypatch):
    from robot_agent_brain.context_v3.manifest import edits

    monkeypatch.setattr(
        edits,
        "_entity_by_quote",
        lambda *_: dict(semantic_name="", aliases=["tall jar", "blue jar"], tags=[]),
    )
    table = [Obj(name=t, category="container") for t in ("tall jar", "blue jar")]
    entity = Obj(
        semantic_name="",
        aliases=["red pot", "white pot"],
        category_only=False,
        tags=["obsolete"],
    )
    _change_name(
        Obj(pipeline=Obj(asset_catalog=Obj(models=table))),
        entity,
        "destination",
        {"name": "jar"},
        {},
    )
    assert (
        entity.aliases == ["tall jar", "blue jar"]
        and entity.category == "container"
        and not entity.tags
    )


def staged():
    s = session(scene_(item(7, 0), item(8, 0.2, name="banana", ref="banana")))
    s.fusion_context = {}
    texts = ("pick up the apple", "put it in the basket")
    v = build(s, "owner", ", ".join(texts), "txn-1")
    run = Run(v, decision=fresh(v, *texts))
    compile_run(s, run, Obj(decide_routes=lambda items: ["robot_task"] * len(items)))
    run.verify(s, s.scene)
    return s, run


def test_change_in_checkpoint_after_lease_verification():
    s, run = staged()
    s.conversation_memory.goals.current_goal = "different"
    with pytest.raises(ValueError, match="context_(snapshot|revision)_changed"):
        run.activate(s)
    assert not run.activated


def feedback(result):
    s, run = staged()
    run.activate(s)
    run.start(s, 1)
    seg = run.current
    a, b = seg.parts
    seg.observed = {
        "request_id": "req1",
        "operations": {"e1": a.key, "e2": b.key},
        "commands": {"1": "e1", "2": "e1", "3": "e2"},
    }
    finish(run, s, result, request_id="req1", receipts=[])
    # A composite summary need not repeat the execution payload of each child.
    finalize(run, s, {"outcome": result.get("outcome")}, False)
    return run, s.conversation_memory


def test_status_proposal_not_execution():
    r, m = feedback(dict(outcome="plan_ready", executed=False))
    assert len(m.pending_context) == 2
    assert all(f.record.proposed and not f.record.confirmed for f in r.facts)
    assert all(set(f.record.command_status.values()) == {"planned"} for f in r.facts)
    assert m.manifest.state == "planned_only" and not m.manifest.blocked
    assert "尚未执行" in read_status(m)
    assert "No robot motion was executed" in read_status(m, en=True)


def read_status(memory, en=False):
    """Check the same read-only projection used by the status branch, after restore."""
    restored = type(memory).model_validate_json(memory.model_dump_json())
    before = restored.model_dump_json()
    state = restored.manifest
    reply = entry._snapshot_status(
        restored, Obj(state=state, blocked=state.blocked), en
    )
    assert not reply["executed"] and reply["outcome"] == "answered"
    assert restored.model_dump_json() == before
    return reply["reply"]


@pytest.mark.parametrize("en", [True, False])
@pytest.mark.parametrize("had_plan", [True, False])
def test_waiting_for_information_is_not_plan_ready(had_plan, en):
    from robot_agent_brain.context_v3.manifest.state import ManifestState, Unresolved
    from robot_agent_brain.session.conversation_memory import ConversationMemory

    if had_plan:
        _, m = feedback(dict(outcome="plan_ready", executed=False))
    else:
        m = ConversationMemory(manifest=ManifestState(owner="A"))
    m.manifest.state = "waiting_user"
    m.manifest.unresolved = Unresolved(turn="t", text="?", reason="missing")
    m.goals.lifecycle = "waiting"
    m.goals.pending_questions = [{"utterance": "?", "question": "which?"}]
    assert m.goals.has_proposal  # Legacy compatibility flag can also denote a question.
    reply = read_status(m, en=en)
    assert ("incomplete" if en else "尚未完成") in reply
    assert "计划" not in reply and "plan" not in reply.lower()


def test_status_cannot_restore_a_cancelled_proposal():
    _, m = feedback(dict(outcome="plan_ready", executed=False))
    m.manifest.cancel("cancel", "cancel", m.pending_context)
    m.pending_context = []
    m.goals.lifecycle = "planned"
    assert "已取消" in read_status(m)
    assert "cancelled" in read_status(m, en=True)


def test_status_waiting_user_after_real_service_clarification(worker, monkeypatch):
    def read(_, snapshot):
        if snapshot.current == "完成了吗":
            return decode({"intent": "status"}, snapshot)
        return decode({"intent": "clarify", "question": "请说明目标。"}, snapshot)

    monkeypatch.setattr(entry, "read", read)
    out = worker.turn(2, "那个")
    assert out["outcome"] == "clarification_required"
    worker.restart()
    m = worker.session.conversation_memory
    old = m.manifest.model_dump()
    response = worker.turn(3, "完成了吗")
    assert response["outcome"] == "answered" and not response["executed"]
    assert "尚未完成" in response["reply"]
    assert worker.session.conversation_memory.manifest.model_dump() == old
    assert not worker.edits


@pytest.mark.parametrize(
    ("effect", "fence"),
    [
        ("partial", "execution_partial_requires_new_task"),
        ("unknown", "conversation_recovery_blocked"),
    ],
)
def test_incomplete_execution_fence_survives_composite_summary(effect, fence):
    r, m = feedback(
        dict(
            outcome="failed",
            executed=False,
            execution={
                "effect": effect,
                "request_id": "req1",
                "steps": [
                    {"command_id": 1, "status": "success"},
                    {"command_id": 2, "status": "failed"},
                ],
                "operation_results": [
                    dict(operation_id="e1", completed_command_ids=[1])
                ],
                "not_run_command_ids": [3],
            },
        )
    )
    assert m.manifest.blocked == fence and m.manifest.state == "blocked"
    assert "需核对" in read_status(m)
    assert "stopped" in read_status(m, en=True)
    assert not any(f.record.confirmed or f.record.proposed for f in r.facts)
    assert r.facts[0].record.command_status == {"1": "success", "2": "failed"}
    assert r.facts[1].record.command_status == {"3": "not_run"}


def test_matching_completed_receipts_retire_each_confirmed_step_only_once():
    r, m = feedback(
        dict(
            outcome="scene_updated",
            executed=True,
            scene_commit_status="committed",
            execution={
                "request_id": "req1",
                "effect": "completed",
                "operation_results": [
                    dict(operation_id="e1", completed_command_ids=[1, 2]),
                    dict(operation_id="e2", completed_command_ids=[3]),
                ],
            },
        )
    )
    assert not m.pending_context and not m.manifest.blocked
    assert m.manifest.revisions[-1].completed == [p.key for p in r.current.parts]
    assert "确认完成 2 步" in read_status(m)
    assert "2 confirmed steps" in read_status(m, en=True)
    assert all(f.record.confirmed and not f.record.proposed for f in r.facts)
    for p, fact in zip(r.current.parts, r.facts, strict=True):
        assert fact.record.origin == p.origin
        assert fact.record.origin is not p.origin
        assert set(fact.record.command_operations) == set(fact.record.command_status)
        assert set(fact.record.command_operations.values()) == set(
            fact.record.operation_ids
        )


def test_stale_command_receipt_is_never_an_execution_fact():
    with pytest.raises(ValueError, match="context_request_mismatch"):
        feedback(
            dict(
                outcome="scene_updated", executed=True, execution={"request_id": "req0"}
            )
        )
