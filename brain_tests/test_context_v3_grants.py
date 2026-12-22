"""Whole-set references, unowned counts and immutable lease authority."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest
from jsonschema import Draft202012Validator
from test_context_v3_safety_audit import session
from test_fusion_evidence import known
from test_fusion_layout_roles import request as layout_request
from test_fusion_layout_roles import sample
from test_fusion_router import provider

from robot_agent_brain.context_v3.contracts import Decision
from robot_agent_brain.context_v3.projection import build
from robot_agent_brain.context_v3.scheduler import Run
from robot_agent_brain.models.task_understanding import TaskUnderstandingRequest
from robot_agent_brain.web.protocol import digest


@pytest.mark.parametrize(
    "text", ["不要左边的", "左边的不抓", "右边的", "别删左边的", "the right one", "Not the left one."]
)
def test_negative_or_opposite_answer_is_not_a_grant_for_the_left_candidate(text):
    from test_context_v3_safety_audit import compile_checked, pending_grasp

    s = session()
    pending_grasp(s)
    before = s.conversation_memory.model_dump_json()
    raw = {"intent": "continue", "change": {"field": "target.selection", "value": "leftmost", "quote": text}}
    with pytest.raises(ValueError, match="context_"):
        compile_checked(s, text, raw)
    assert s.conversation_memory.model_dump_json() == before


def test_same_ordered_identity_has_one_handle_even_if_source_and_focus_are_both_saved():
    from robot_agent_brain.context_v3.contracts import TurnFact
    from robot_agent_brain.context_v3.projection import build, present
    from robot_agent_brain.session.conversation_memory import ConversationTurn

    s = session()
    source = present(s, "A", [12])
    fact = TurnFact(
        instruction="把苹果放在桌上",
        outcome="plan_ready",
        roles={"focus": source, "source": source, "destination": present(s, "A", [0])},
    )
    s.conversation_memory.upsert_turn(
        ConversationTurn(
            turn_id="t1",
            session_id="A",
            sequence=1,
            raw_user_text=fact.instruction,
            final_outcome=fact.outcome,
            context_facts=[fact],
        )
    )
    view = build(s, "A", "换到地上")
    assert set(view.pointers) == set(view.memory["references"]) == {"previous.source", "previous.destination"}
    assert set(view.memory["recent_tasks"][0]["steps"][0]["roles"]) == set(fact.roles)


def test_valid_destination_cannot_authorize_a_deleted_source():
    from test_context_v3_safety_audit import compile_checked

    from robot_agent_brain.context_v3.contracts import TurnFact
    from robot_agent_brain.context_v3.projection import present
    from robot_agent_brain.session.conversation_memory import ConversationTurn

    s = session()
    source = present(s, "A", [12])
    fact = TurnFact(
        instruction="把左边苹果放在桌上",
        outcome="simulation_completed",
        roles={"focus": source, "source": source, "destination": present(s, "A", [0])},
    )
    s.conversation_memory.upsert_turn(
        ConversationTurn(
            turn_id="t1",
            session_id="A",
            sequence=1,
            raw_user_text=fact.instruction,
            final_outcome=fact.outcome,
            context_facts=[fact],
        )
    )
    s.scene.objects = [obj for obj in s.scene.objects if obj.object_id_in_scene != 12]
    text = "把它放回刚才的桌子上"
    raw = {
        "intent": "follow_up",
        "steps": [
            {
                "source_text": text,
                "instruction": "把苹果放到桌子上",
                "references": {"previous.destination": "destination"},
            }
        ],
    }
    with pytest.raises(ValueError, match="context_reference_stale"):
        compile_checked(s, text, raw, "robot_task")


def test_command_language_is_pinned_to_current_turn_without_changing_request_identity(tmp_path):
    from robot_agent_brain.web.protocol import StartTask
    from robot_agent_brain.web.task_store import TaskStore

    store = TaskStore(tmp_path / "turns.sqlite3")
    try:
        sid = store.activate("editor")
        rows = [
            ("把蓝色的放在 UR10 前面", "en-US", "zh-CN"),
            ("The right one.", "zh-CN", "en-US"),
            ("5 cm", "zh-CN", "zh-CN"),
            ("Spell “你好” on the table", "zh-CN", "en-US"),
        ]
        for i, (text, ui, expected) in enumerate(rows):
            request = StartTask(
                sessionID=sid,
                browserID="editor",
                clientRequestID=f"turn-{i}",
                scene={},
                sceneDigest=digest({}),
                command=text,
                language=ui,
            )
            task, fresh = store.submit(request, turn_locale=True)
            assert fresh and task["response_language"] == expected
            assert task["payload"]["language"] == ui
            store.update(task["id"], "任务完成", terminal=True)
            retry, fresh = store.submit(request, turn_locale=True)
            assert not fresh and retry["id"] == task["id"] and retry["response_language"] == expected
    finally:
        store.close()


def test_instance_size_is_measured_after_scaling_without_changing_v2_answers():
    from test_scene_scale_color import fixture

    from robot_agent_brain.contracts.task_intent import TaskEntity
    from robot_agent_brain.contracts.turn import SceneQueryIntent
    from robot_agent_brain.scene.query import SceneQueryEngine, state_reply

    assets, scene = fixture()
    next(c for c in scene.objects[1].components if c.component_type == "Transform").properties["scale"] = [
        2,
        1,
        0.5,
    ]
    q = SceneQueryIntent(
        query_type="state",
        target="q",
        entities=[TaskEntity(entity_id="q", semantic_name="basket", category="container")],
    )
    assert "world_extent_m" not in SceneQueryEngine(assets=assets).query(q, scene).states[1]
    answer = SceneQueryEngine(assets=assets, include_extents=True).query(q, scene)
    assert answer.states[1]["world_extent_m"] == pytest.approx([0.4, 0.2, 0.1])
    assert "40 × 20 × 10 cm" in answer.reply
    assert "40 × 20 × 10 cm" in state_reply(answer, english=True)


def test_permuted_proposal_survives_strict_json_readback():
    from test_context_v3_contracts import Tape
    from test_fusion_memory import turn
    from test_fusion_proposal_order import saved_pair

    from robot_agent_brain.context_v3.entry import activate, prepare
    from robot_agent_brain.session.dialogue_state import DialogueState

    s, row = saved_pair()
    s.pipeline = SimpleNamespace(assets=None, aliases={}, asset_catalog=SimpleNamespace(revision="catalog-A"))
    s.dialogue = DialogueState()
    goals = s.conversation_memory.goals
    goals.record(s, turn(steps=[row]), {}, uncertain=False)
    text = "Do the second one first"
    provider = Tape({"intent": "revise", "change": {"field": "order", "value": [2, 1], "quote": text}})
    req = SimpleNamespace(sessionID="A", command=text, language="en-US", sceneDigest=digest(s.scene))
    service = SimpleNamespace(
        app=SimpleNamespace(provider=provider),
        config=SimpleNamespace(
            execution_enabled=False,
            conversation_recovery_enabled=True,
            conversation_recovery_max_failed_user_turns=5,
        ),
    )
    s.fusion_context = {}
    effective = prepare(service, s, req)
    run = s.fusion_context["cd"]
    run.verify(s, s.scene)
    activate(s)
    prepared = run.start(s, 1)
    assert [op.source for op in prepared.task_intent.operations] == ["b", "a"]
    assert not provider.routes
    revised = turn("web-2", text)
    revised.effective_instruction = effective
    s.fusion_context["planned_sequence"] = goals.reorderable
    goals.record(s, revised, {}, uncertain=False)
    assert goals.revisions[-1].changes[0]["value"] == [2, 1]
    memory = s.conversation_memory
    assert type(memory).model_validate_json(memory.model_dump_json()) == memory
    assert goals.remaining == list(reversed(row.source_clauses))


def test_preset_snapshot_is_verified_even_before_the_session_owns_a_scene():
    s = session()
    preset, s.scene = s.scene, None
    before = build(s, "A", "How many objects are there?")
    run = Run("A", before, Decision(intent="new_task"), submitted_digest=digest(preset))
    run.verify(s, preset)
    assert run.verified
    other = preset.model_copy(update={"scene_sub_version": preset.scene_sub_version + 1})
    with pytest.raises(ValueError, match="snapshot_changed"):
        run.verify(s, other)
    assert not run.verified
    with pytest.raises(ValueError, match="lease_not_verified"):
        run.activate(s)
    run.snapshot = replace(before, stamp="old")
    with pytest.raises(ValueError, match="snapshot_changed"):
        run.verify(s, preset)


@pytest.mark.parametrize(
    "text,allowed,not_allowed",
    [
        ("删除苹果", 1, [2, "all"]),
        ("删除两个苹果", 2, [3, "all"]),
        ("把苹果向右移5厘米", 1, [5, "all"]),
        ("删除所有苹果", "all", [2]),
    ],
)
def test_visible_instances_do_not_authorize_exact_counts(text, allowed, not_allowed):
    q, _ = provider()
    context = {"objects": [{"object_id": i, "semantic_name": "apple", "category": "fruit"} for i in (3, 4)]}
    req = TaskUnderstandingRequest(
        instruction=text,
        route_hint="scene_edit",
        step_references={},
        asset_catalog=known(),
        scene_context=context,
    )
    validator = Draft202012Validator(q.build_understanding_request(req).schema)

    def permitted(count):
        return validator.is_valid(
            {
                "v": "u.roles.v15",
                "s": "accepted",
                "k": "scene_edit",
                "se": {"o": [{"op": "remove", "t": {"n": "apple", "c": "fruit", "by": "any", "ct": count}}]},
            }
        )

    assert permitted(allowed)
    assert not any(map(permitted, not_allowed))


def test_layout_multiple_whole_sets_bind_only_supplied_inventory_and_keep_order():
    groups = ["scene:asset:banana", "scene:asset:apple"]
    msg = sample(groups, "rearrange")
    q, _ = provider(msg)
    context = {
        "primary_table_object_id": 1,
        "objects": [
            {"object_id": oid, "semantic_name": name, "category": "fruit", "support": 1}
            for oid, name in [(3, "banana"), (4, "apple"), (5, "banana"), (6, "pear")]
        ],
    }
    req = layout_request("Line up all bananas and apples", scene_context=context, step_references={})
    spec = q.understand_turn(req).arrangement_spec
    assert spec.items.requested_count == 3
    assert [m.scene_object_ids for m in spec.members] == [[3, 5], [4]]
    assert spec.items.sequence == ["banana", "banana", "apple"]
    legacy = req.model_copy(update={"step_references": None})
    assert not Draft202012Validator(q.build_understanding_request(legacy).schema).is_valid(msg)
    from robot_agent_brain.models.layout_roles import expand_layout

    with pytest.raises(ValueError, match="inventory_overlap"):
        expand_layout(sample([groups[0], "table:class:fruit"], "rearrange"), {}, context)
    with pytest.raises(ValueError, match="inventory_unavailable"):
        expand_layout(msg, {}, {})


def test_first_read_only_reply_requires_live_unowned_scene_and_does_not_bind():
    from unittest.mock import Mock

    from test_context_v3_safety_audit import session

    from robot_agent_brain.web.service import _read_only_identity

    s = session()
    scene = s.scene
    s.scene = None
    s.sync_state = "synchronized"
    s.platform = SimpleNamespace(browser_id="A", session_id="one", read_live=Mock(return_value=scene))
    request = SimpleNamespace(browserID="A", sessionID="one", sceneDigest=digest(scene))

    def identify():
        return _read_only_identity(s, request, verify_initial=True)

    result = identify()
    assert result["sceneDigest"] == digest(scene) and not result["commitReceipts"]
    assert s.scene is None
    s.platform.read_live.assert_called_once_with(lease_snapshot=False, remember_allocator=False)
    s.platform.read_live.reset_mock()
    request.browserID = "B"
    assert identify() == {}
    request.browserID, request.sessionID = "A", "two"
    assert identify() == {}
    s.platform.read_live.assert_not_called()
    request.sessionID, request.sceneDigest = "one", "stale"
    assert identify() == {}
    s.platform.read_live.side_effect = ValueError("gateway_scene_digest_mismatch")
    assert identify() == {} and s.scene is None
