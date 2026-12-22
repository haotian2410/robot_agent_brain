"""V3 Web checkpoint faults, using a local scene and no network, model or dispatch."""
import json
from types import SimpleNamespace as NS

import pytest

from robot_agent_brain.adapters.local_scene_platform import LocalScenePlatform
from robot_agent_brain.context_v3 import entry
from robot_agent_brain.context_v3.contracts import Pending
from robot_agent_brain.context_v3.journal import capture, finish
from robot_agent_brain.context_v3.projection import build
from robot_agent_brain.context_v3.reader import decode_page
from robot_agent_brain.context_v3.schema import wire
from robot_agent_brain.contracts.scene import SceneConfig
from robot_agent_brain.contracts.turn import BrainTurn, SceneEditIntent, SceneEditPlan
from robot_agent_brain.pipeline import BrainPipeline
from robot_agent_brain.scene.component_access import SceneIndex
from robot_agent_brain.session.brain_session import BrainSession
from robot_agent_brain.session.conversation_journal import ConversationJournal
from robot_agent_brain.session.conversation_memory import FailureChain, StepLedgerEntry
from robot_agent_brain.session.fusion_memory import Confirmed
from robot_agent_brain.session.store import SessionStore
from robot_agent_brain.web.protocol import StartTask, digest
from robot_agent_brain.web.service import AgentService
from test_component_runtime import entity_, object_


MOVE = "把香蕉向右移动1厘米"
NEXT = "删除苹果"


class NoAssets:
    def resolve(self, *args):
        raise LookupError("asset_missing")


class LocalWorker:
    """Keep the production task ordering, C+D validation, journal and session store."""

    def __init__(self, folder, monkeypatch):
        self.store = SessionStore(folder)
        self.calls = []
        self.results = {}
        self.edits = []
        self.fail = None
        provider = NS(fusion_router=True, decide_routes=lambda clauses: ["scene_edit"] * len(clauses))
        self.pipeline = BrainPipeline(provider, NoAssets(), context_mode="v3")
        scene = SceneConfig(scene_schema_version=1, scene_id=1, scene_version=1, scene_name="workbench",
            objects=[object_(7, "apple"), object_(8, "banana", position=(.445, 0, 0))])
        self.session = BrainSession(scene, self.pipeline, LocalScenePlatform())
        memory = self.session.conversation_memory
        memory.active_failure_chain = FailureChain(chain_id="a", root_failure_turn_id="web-1", root_instruction=MOVE)
        memory.pending_context = [Pending(key="p1", route="scene_edit", instruction=MOVE)]
        memory.goals.lifecycle = "waiting"
        memory.goals.current_goal = MOVE
        memory.goals.goal_id = "web-1"
        self.save("A")
        self.restart()

        def read(_, snapshot):
            self.calls.append(snapshot.current)
            intent = "continue" if snapshot.pending else "new_task"
            raw = dict(intent=intent, steps=[dict(source_text=snapshot.current)])
            return decode_page(snapshot, raw, wire(snapshot))[0]

        monkeypatch.setattr(entry, "read", read)
        # Bind the worker methods directly. No AgentService constructor or server.
        agent = self.agent = object.__new__(AgentService)
        agent.app = NS(store=self.store, get_session=lambda _: self.session, _save_session=self.save,
                       provider=provider, accept_browser_scene=lambda *a, **kw: None)
        agent.config = NS(context_mode="v3", asset_library_root=None, execution_enabled=False,
                          conversation_recovery_max_failed_user_turns=5, conversation_recovery_enabled=True)
        agent.tasks = NS(update=lambda n, state, result=None, **kw: self.results.update({n: (state, result)}))
        agent._bind = agent.app.get_session
        agent.validate_scene = lambda document, session: session.scene
        agent._run_step = self.run_step
        agent.camera_bindings, agent.progress, agent.task_timing = {}, {}, {}

    def save(self, sid):
        if self.fail and self.fail(self.session):
            raise OSError("injected checkpoint failure")
        with self.store.lock(sid):
            current = self.store.load(sid)
            self.store.save(sid, self.session, revision=current.revision + 1 if current else 1)

    def restart(self):
        platform = LocalScenePlatform()
        self.session = self.store.restore(self.store.load("A"), BrainSession(None, self.pipeline, platform))
        platform.capabilities = lambda: None
        platform.acquire_lease = lambda *args: setattr(platform, "lease_state", "granted")
        platform.release_lease = lambda **kw: setattr(platform, "lease_state", "released")

    def run_step(self, session, platform, request, identifier, instruction, **kwargs):
        assert self.store.load("A").pending_conversation_turn_id == f"web-{identifier}"
        self.edits.append(instruction)
        entity = "banana" if instruction == MOVE else "apple"
        op = (SceneEditIntent(operation="translate", target=entity, direction="right", distance_m=.01)
              if instruction == MOVE else SceneEditIntent(operation="remove", target=entity))
        turn = BrainTurn(status="accepted", instruction=instruction, turn_kind="scene_edit",
                         scene_edit=SceneEditPlan(entities=[entity_(entity)], operations=[op]))
        session.fusion_context["cd"].current.check_turn(turn)
        capture(session, session.process_turn(f"local-{identifier}", turn))
        result = dict(outcome="scene_updated", executed=False)
        finish(session, result)
        return None, result, []

    def turn(self, task_id, text=MOVE, *, stale=False, new_task=False):
        scene = self.session.scene
        request = StartTask(command=text, scene=scene.raw_document(), sessionID="A", browserID="browser",
                            sceneDigest="0"*64 if stale else digest(scene), clientRequestID=str(task_id),
                            new_task=new_task)
        self.agent._execute_task(task_id, dict(payload=request.model_dump(), response_language="zh-CN"))
        return self.results[task_id][1]

    def x(self):
        return SceneIndex(self.session.scene).transform(8).position[0]


@pytest.fixture
def worker(tmp_path, monkeypatch):
    return LocalWorker(tmp_path, monkeypatch)


def test_single_step_checkpoint_lands_with_final_memory_and_no_fence(worker):
    result = worker.turn(2)
    assert result["outcome"] == "scene_updated", result
    assert result["conversation"]["lifecycle"] == "completed"
    worker.restart()
    assert worker.x() == pytest.approx(.455)
    assert not worker.session.pending_conversation_turn_id
    assert not build(worker.session, "A", NEXT).pending
    assert "pending_conversation_turn_id" not in json.loads(
        (worker.store.directory("A") / "session_state.json").read_text())
    assert worker.turn(3, NEXT)["outcome"] == "scene_updated"
    assert worker.edits == [MOVE, NEXT]


@pytest.mark.parametrize("restart", [False, True])
def test_committed_single_step_cannot_replay_after_memory_checkpoint_failure(worker, restart):
    worker.fail = lambda s: bool(s.conversation_memory.recent_turns)
    result = worker.turn(2)
    assert result["outcome"] == "scene_updated", result
    assert result["metrics"]["memory_warning"]["code"] == "conversation_memory_write_failed"
    worker.fail = None
    if restart:
        worker.restart()
    assert worker.x() == pytest.approx(.455)
    assert worker.session.pending_conversation_turn_id == "web-2"
    assert worker.session.conversation_memory.unresolved_chain
    reply = worker.turn(3, NEXT, new_task=True)
    assert reply["outcome"] == "clarification_required" and not reply["executed"]
    assert reply["error"]["code"] == "conversation_checkpoint_interrupted"
    assert worker.results[3][0] == "等待澄清"
    assert worker.edits == worker.calls == [MOVE]
    worker.restart()
    assert not worker.session.pending_conversation_turn_id
    assert not build(worker.session, "A", NEXT).pending
    assert not worker.session.conversation_memory.unresolved_chain
    assert worker.turn(4, NEXT)["outcome"] == "scene_updated"
    assert worker.x() == pytest.approx(.455)
    assert worker.edits == [MOVE, NEXT]


def test_process_loss_between_scene_and_turn_checkpoints(worker):
    class ProcessLost(BaseException):
        pass

    def stop_before_final_checkpoint(session):
        if session.conversation_memory.recent_turns:
            raise ProcessLost

    worker.fail = stop_before_final_checkpoint
    with pytest.raises(ProcessLost):
        worker.turn(2)
    worker.fail = None
    worker.restart()
    assert worker.x() == pytest.approx(.455)
    assert worker.session.pending_conversation_turn_id == "web-2"
    assert worker.turn(3, NEXT)["outcome"] == "clarification_required"
    worker.restart()
    assert not worker.session.pending_conversation_turn_id
    assert worker.edits == [MOVE]


def test_fence_write_failure_never_starts_child_or_loses_original_work(worker):
    worker.fail = lambda s: bool(s.pending_conversation_turn_id)
    result = worker.turn(2)
    assert result["outcome"] == "failed"
    assert result["error"]["code"] == "checkpoint_write_failed"
    assert not worker.edits
    worker.fail = None
    worker.restart()
    assert not worker.session.pending_conversation_turn_id
    assert worker.session.conversation_memory.unresolved_chain
    assert worker.session.conversation_memory.pending_context[0].instruction == MOVE
    assert worker.turn(3)["outcome"] == "scene_updated"
    assert worker.edits == [MOVE]


def test_unverified_browser_frame_does_not_begin_or_retire_a_turn(worker):
    assert worker.turn(2, stale=True)["error"]["code"] == "context_snapshot_changed"
    assert not worker.edits
    worker.restart()
    assert not worker.session.pending_conversation_turn_id
    memory = worker.session.conversation_memory
    assert memory.unresolved_chain and memory.pending_context
    worker.session.pending_conversation_turn_id = "web-3"
    worker.save("A")
    reply = worker.turn(4, NEXT, stale=True)
    assert reply["error"]["code"] == "conversation_recovery_pending_ledger"
    assert reply["conversation"]["reconciliation_required"]
    worker.restart()
    assert worker.session.pending_conversation_turn_id == "web-3"
    assert worker.session.conversation_memory == memory
    assert worker.turn(5, NEXT)["outcome"] == "clarification_required"
    worker.restart()
    assert not worker.session.pending_conversation_turn_id
    assert not worker.edits


def test_interrupted_composite_with_old_chain_retires_only_its_pending_work(worker):
    # Legacy V3 interrupted composites have a ledger and no single-turn ID.
    s = worker.session
    s.holding_object = 7
    s.holding_by_arm = {"single": 7}
    prior = s.conversation_memory.goals.confirmed = Confirmed(
        source_turn="web-0", scene_id=1, version=1, sub_version=0, digest=digest(s.scene),
        focus=[7], hands={"single": 7}, transaction_ids=["receipt"], completed_steps=["pick"])
    s.pending_step_ledger = [StepLedgerEntry(step_id="a", original_step_index=1,
                                             status="committed", instruction=MOVE)]
    worker.save("A")
    other = BrainSession(s.scene, s.pipeline, LocalScenePlatform())
    with worker.store.lock("B"):
        worker.store.save("B", other, revision=1)
    before = worker.store.load("B")
    worker.restart()
    reply = worker.turn(2, NEXT)
    assert reply["outcome"] == "clarification_required"
    assert not worker.calls and not worker.edits
    worker.restart()
    s = worker.session
    assert not s.pending_step_ledger
    assert s.holding_object == s.holding_by_arm["single"] == 7
    memory = s.conversation_memory
    assert memory.goals.confirmed == prior
    assert not build(s, "A", MOVE).pending
    assert not memory.recent_turns[-1].step_ledger
    assert not memory.recent_turns[-1].executed
    journal = worker.store.directory("A") / "conversation/turns/web-2.json"
    assert json.loads(journal.read_text())["interrupted_step_ledger"][0]["step_id"] == "a"
    assert worker.store.load("B") == before


def test_interrupted_recovery_save_can_fail_without_reenabling_prior_action(worker):
    worker.session.pending_conversation_turn_id = "web-1"
    worker.save("A")
    worker.fail = lambda s: not s.pending_conversation_turn_id
    result = worker.turn(2, NEXT)
    assert result["metrics"]["memory_warning"]["code"] == "conversation_memory_write_failed"
    assert worker.session.pending_conversation_turn_id == "web-1"
    assert worker.session.conversation_memory.pending_context
    worker.fail = None
    worker.restart()
    assert worker.turn(3, NEXT)["outcome"] == "clarification_required"
    assert not worker.edits
    assert worker.turn(4, NEXT)["outcome"] == "scene_updated"
    assert worker.edits == [NEXT]


def test_interrupted_text_cannot_be_inherited_until_a_fresh_task_starts(worker, monkeypatch):
    worker.session.pending_conversation_turn_id = "web-1"
    worker.session.conversation_memory.goals.goal_id = ""
    worker.save("A")
    assert worker.turn(2, NEXT)["outcome"] == "clarification_required"
    read = entry.read
    seen = []

    def decision(provider, snapshot):
        seen.append((snapshot.current, snapshot.fresh))
        if snapshot.fresh:
            assert not snapshot.memory.get("recent_tasks") and not snapshot.pending
        if snapshot.current == "进展":
            return decode_page(snapshot, {"intent": "status"}, wire(snapshot))[0]
        if snapshot.current == "继续":
            stale = dict(intent="follow_up", steps=[dict(source_text="继续", instruction=NEXT)])
            return decode_page(snapshot, stale, wire(snapshot))[0]
        return read(provider, snapshot)

    monkeypatch.setattr(entry, "read", decision)
    assert worker.turn(3, "进展")["outcome"] == "answered"
    worker.restart()
    assert worker.turn(4, "继续")["error"]["code"] == "context_schema_invalid"
    assert not worker.edits
    worker.restart()
    assert worker.turn(5, NEXT)["outcome"] == "scene_updated"
    worker.restart()
    assert worker.turn(6, "进展")["outcome"] == "answered"
    assert worker.edits == [NEXT]
    assert seen == [("进展", True), ("继续", True), (NEXT, True), ("进展", False)]


def test_journal_only_fault_keeps_the_committed_turn_and_no_fence(worker, monkeypatch):
    def unavailable(*args):
        raise OSError("journal unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(ConversationJournal, "write", unavailable)
        result = worker.turn(2)
    assert result["outcome"] == "scene_updated"
    assert result["metrics"]["memory_warning"]["code"] == "conversation_journal_write_failed"
    assert result["conversation"]["lifecycle"] == "completed"
    worker.restart()
    assert not worker.session.pending_conversation_turn_id
    assert worker.session.conversation_memory.recent_turns[-1].turn_id == "web-2"
    assert worker.turn(3, NEXT)["outcome"] == "scene_updated"
    assert worker.edits == [MOVE, NEXT]


def test_cancelled_goal_cannot_reappear_if_the_final_checkpoint_fails(worker, monkeypatch):
    def cancel(_, snapshot):
        return decode_page(snapshot, {"intent": "cancel"}, wire(snapshot))[0]

    goals = worker.session.conversation_memory.goals
    goals.lifecycle, goals.remaining = "planned", [MOVE]
    worker.save("A")
    worker.fail = lambda s: bool(s.conversation_memory.recent_turns)
    with monkeypatch.context() as patch:
        patch.setattr(entry, "read", cancel)
        reply = worker.turn(2, "取消")
    assert reply["metrics"]["memory_warning"]["code"] == "conversation_memory_write_failed"
    worker.fail = None
    worker.restart()
    assert worker.session.pending_conversation_turn_id == "web-2"
    assert worker.turn(3, NEXT)["outcome"] == "clarification_required"
    worker.restart()
    assert not build(worker.session, "A", MOVE).pending
    assert not worker.edits


@pytest.mark.parametrize("lease", ["unknown", "quarantine", "granted"])
def test_unresolved_lease_keeps_interruption_guard(worker, lease):
    worker.session.pending_conversation_turn_id = "web-1"
    worker.session.platform.lease_state = lease
    worker.save("A")
    result = worker.turn(2, NEXT, new_task=True)
    assert result["outcome"] == "failed" and not result["executed"]
    assert not worker.calls and not worker.edits
    assert worker.store.load("A").pending_conversation_turn_id == "web-1"


def test_v2_composite_keeps_journal_first_handoff(worker, monkeypatch):
    worker.agent.config.context_mode = "v2"
    s = worker.session
    s.pending_step_ledger = [StepLedgerEntry(step_id="old", original_step_index=1,
                                             status="committed", instruction=MOVE)]
    s.fusion_context = {"predictions": [], "intent": "new_task"}
    req = NS(sessionID="A", clientRequestID="2", command=MOVE)

    def unavailable(*args):
        raise OSError("journal unavailable")

    monkeypatch.setattr(ConversationJournal, "write", unavailable)
    result = {"outcome": "scene_updated", "executed": False}
    receipt = worker.agent._record_conversation_turn(req, 2, result, digest(s.scene), False)
    assert receipt is None and "metrics" not in result
    assert worker.store.load("A").pending_step_ledger == s.pending_step_ledger
    assert s.pending_step_ledger and not s.pending_conversation_turn_id
