"""Offline checks from C+D authority through grounded instance and command selection."""

import json
from types import SimpleNamespace

import pytest
from jsonschema import Draft202012Validator
from test_component_runtime import entity_, object_, scene_
from test_fusion_evidence import known
from test_fusion_held_roles import response
from test_fusion_layout_roles import sample as layout_sample
from test_fusion_router import provider
from test_native_dual_arm_assignment import (
    scene as dual_scene,  # noqa: F401  (pytest fixture)
)

from robot_agent_brain.context_v3.binding import authorize
from robot_agent_brain.context_v3.contracts import Pending, TurnFact
from robot_agent_brain.context_v3.journal import finalize, finish
from robot_agent_brain.context_v3.projection import build, present, resolve
from robot_agent_brain.context_v3.reader import decode_page
from robot_agent_brain.context_v3.scheduler import Run, compile_run
from robot_agent_brain.context_v3.schema import wire
from robot_agent_brain.context_v3.sequence import combine
from robot_agent_brain.contracts.scene import SceneConfig
from robot_agent_brain.contracts.spatial import SpatialRelation
from robot_agent_brain.contracts.task_intent import Operation, QuantityMode, TaskIntent
from robot_agent_brain.contracts.turn import BrainTurn
from robot_agent_brain.grounding.scene_grounder import SceneGrounder
from robot_agent_brain.models.fusion_roles import VERSION
from robot_agent_brain.models.fusion_router import protect_actions
from robot_agent_brain.pipeline import BrainPipeline
from robot_agent_brain.scene.arrangement_index import ArrangementIndex
from robot_agent_brain.scene.component_access import SceneIndex
from robot_agent_brain.session.conversation_memory import (
    ConversationMemory,
    ConversationTurn,
    FailureChain,
    StepLedgerEntry,
)
from robot_agent_brain.session.dialogue_state import DialogueState
from robot_agent_brain.web.protocol import digest


def session(scene=None):
    return SimpleNamespace(
        scene=scene or scene_(),
        conversation_memory=ConversationMemory(),
        dialogue=DialogueState(),
        pipeline=SimpleNamespace(asset_catalog=known(), assets=None, aliases={}),
        arm_states=None,
        holding_object=None,
        holding_by_arm={},
        fusion_context={},
    )


def grasp(**fields):
    text = "拿起苹果"
    return BrainTurn(
        status="accepted",
        turn_kind="robot_task",
        instruction=text,
        task_intent=TaskIntent(
            instruction=text,
            entities=[entity_()],
            operations=[Operation(operation_id="op-1", task_type="grasp", target="apple")],
        ),
        **fields,
    )


def pending_grasp(s):
    turn = grasp()
    s.conversation_memory.pending_context = [
        Pending(
            key="p1",
            instruction=turn.instruction,
            route="robot_task",
            unresolved="target",
            canonical=turn.model_dump(mode="json"),
            catalog_revision=s.pipeline.asset_catalog.revision,
            scene_digest=digest(s.scene),
        )
    ]


def compile_checked(s, text, raw, *routes):
    def route(clauses):
        protect_actions(clauses, routes)
        return routes

    snap = build(s, "A", text)
    decision, end = decode_page(snap, raw, wire(snap))
    assert end == len(text)
    run = compile_run(s, Run("A", snap, decision), SimpleNamespace(decide_routes=route), can_execute=True)
    run.verify(s, s.scene)
    run.activate(s)
    return run


@pytest.mark.parametrize(
    "relation,correct,wrong",
    [
        ("leftmost", 12, 11),
        ("rightmost", 11, 12),
        ("nearest", 11, 12),
        ("farthest", 12, 11),
    ],
)
def test_old_focus_cannot_win_a_new_comparison_by_being_pinned(relation, correct, wrong):
    s = session()
    turn = grasp()
    anchor = "table" if relation in {"nearest", "farthest"} else None
    if anchor:
        turn.task_intent.entities.append(entity_("table", "surface"))
    turn.task_intent.spatial_relations = [
        SpatialRelation(subject="apple", relation=relation, reference=anchor)
    ]
    grounder = SceneGrounder()
    with pytest.raises(ValueError, match="context_reference_conflict"):
        authorize(turn, {"target": present(s, "A", [wrong])}, s.scene, grounder=grounder)
    bound = authorize(turn, {"target": present(s, "A", [correct])}, s.scene, grounder=grounder)
    assert grounder.ground(bound.task_intent, s.scene).entities[0].scene_object_ids == [correct]


@pytest.mark.parametrize("change", ["owner", "scene", "asset", "deleted"])
def test_identity_and_group_are_rechecked_after_json_restart(change):
    s = session()
    old = Pending(key="p1", instruction="把它们改蓝", grants={"target": present(s, "A", [12, 11])})
    s.conversation_memory.pending_context = [old]
    restored = ConversationMemory.model_validate_json(s.conversation_memory.model_dump_json())
    group = restored.pending_context[0].grants["target"]
    assert resolve(s, "A", group) == (12, 11)
    if change == "scene":
        s.scene.scene_id += 1
    elif change == "asset":
        SceneIndex(s.scene).component(12, "MetadataRef").properties["path"] = "$LIBRARY_SERVER/2"
    elif change == "deleted":
        s.scene.objects = [obj for obj in s.scene.objects if obj.object_id_in_scene != 12]
    with pytest.raises(ValueError, match="context_reference_stale"):
        resolve(s, "B" if change == "owner" else "A", group)


def test_group_keeps_all_confirmed_members_without_broadening_to_siblings():
    s = session()
    s.scene.objects.append(object_(15, "apple"))
    bound = authorize(grasp(), {"target": present(s, "A", [12, 11])}, s.scene)
    (entity,) = bound.task_intent.entities
    assert entity.quantity_mode is QuantityMode.ALL
    assert set(SceneGrounder().ground(bound.task_intent, s.scene).entities[0].scene_object_ids) == {11, 12}


@pytest.mark.parametrize("mixed", [False, True])
def test_layout_uses_the_granted_set_even_without_a_quantity_in_the_current_clause(mixed):
    s = session(
        SceneConfig(
            scene_schema_version=1,
            scene_id=1,
            scene_version=1,
            scene_name="table",
            objects=[
                object_(0, "table", "surface"),
                object_(4, "mug", "object", support=0),
                *[object_(i, "banana", "object", support=0) for i in (1, 2, 3)],
            ],
        )
    )
    ids = [1, 4, 2] if mixed else [1, 2]
    ptr = present(s, "A", ids)
    counts = {"banana": 2, **({"mug": 1} if mixed else {})}
    items = {"via": "existing", "as": [{"ay": name, "ct": n} for name, n in counts.items()]}
    if mixed:
        items["uq"] = ["banana", "mug", "banana"]
    raw = layout_sample(items, "rearrange")
    client, calls = provider(raw)
    pipe = BrainPipeline(client, None, context_mode="v3")
    pipe.asset_catalog = known()
    turn = pipe.understand_turn(
        "把它们排成一行", scene=s.scene, step_kind="scene_layout", resolved_roles={"members": ptr}
    )
    spec = turn.arrangement_spec
    assert spec.items.requested_count == len(ids)
    assert {m.semantic_name: m.count for m in spec.members} == counts
    assert all(not m.dialogue_ref_set for m in spec.members)
    record = ArrangementIndex().validate_operation(spec, s.scene, selector=pipe.scene_editor.selector)
    assert list(record.slot_bindings.values()) == ids
    (call,) = calls
    payload = json.loads(call["messages"][1]["content"])
    assert payload["step_members"] == {"members": counts}
    assert "inventory" not in payload
    schema = call["response_format"]["json_schema"]["schema"]
    Draft202012Validator.check_schema(schema)
    wire_schema = Draft202012Validator(schema)
    for bad in (
        "scene:asset:banana",
        "previous_group",
        "registered",
        {"via": "existing", "as": [{"ay": "banana", "ct": 1}, *items["as"][1:]]},
    ):
        assert not wire_schema.is_valid(layout_sample(bad, "rearrange"))
    assert not wire_schema.is_valid(layout_sample(items, "create"))
    # An alternate adapter cannot override this check with a valid-looking turn.
    spec.members[0].count = 1
    with pytest.raises(ValueError, match="context_reference_count_conflict"):
        authorize(turn, {"members": ptr}, s.scene)


@pytest.mark.parametrize("structured", [True, False])
def test_dependent_edit_waits_for_the_revised_grasp_to_commit(structured):
    s = session()
    a, b = "拿起苹果", "把它涂蓝"
    initial = {
        "intent": "new_task",
        "steps": [{"source_text": a}, {"source_text": b}],
        "links": [{"step": 2, "from_step": 1, "role": "target"}],
    }
    run = compile_checked(s, a + "，然后" + b, initial, "robot_task", "scene_edit")
    s.fusion_context.update(cd=run, intent="new_task")
    run.start(s, 1)
    run.current.turn = grasp()
    run.current.roles = dict.fromkeys(("focus", "target"), present(s, "A", [11]))
    run.current.bindings = {"apple": [11]}
    proposed = {"outcome": "plan_ready", "executed": False}
    finish(s, proposed)
    finalize(s, proposed, False)
    assert not run.outcomes
    s.conversation_memory = ConversationMemory.model_validate_json(s.conversation_memory.model_dump_json())
    producer, consumer = s.conversation_memory.pending_context
    assert not consumer.grants and consumer.depends_on == {"target": producer.key}
    if structured:
        text = "左边的"
        raw = {
            "intent": "revise",
            "change": {"field": "target.selection", "value": "leftmost", "quote": text},
        }
        revised = compile_checked(s, text, raw)
        turn = revised.start(s, 1)
    else:
        text = "拿起左边的苹果"
        raw = {"intent": "revise", "steps": [{"source_text": text}]}
        revised = compile_checked(s, text, raw, "robot_task")
        assert revised.start(s, 1) is None
        turn = revised.current.turn = grasp()
        turn.instruction = turn.task_intent.instruction = text
        turn.task_intent.spatial_relations = [SpatialRelation(subject="apple", relation="leftmost")]
    selected = SceneGrounder().ground(turn.task_intent, s.scene).entities[0].scene_object_ids
    assert selected == [12]
    s.fusion_context.update(cd=revised, intent="revise")
    revised.current.roles = dict.fromkeys(("focus", "target"), present(s, "A", selected))
    finish(s, {"outcome": "simulation_completed", "executed": True})
    revised.start(s, 2)
    assert revised.current.refs == {"target": present(s, "A", [12])}


def test_deleted_focus_cannot_be_recovered_from_the_only_remaining_name():
    s = session()
    fact = TurnFact(
        instruction="把最左边的苹果改蓝", outcome="scene_updated", roles={"focus": present(s, "A", [12])}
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
    text = "拿起它"
    assert "previous.focus" in build(s, "A", text).memory["unavailable_references"]
    raw = {"intent": "follow_up", "steps": [{"source_text": text, "instruction": "拿起苹果"}]}
    with pytest.raises(ValueError, match="context_reference"):
        compile_checked(s, text, raw, "robot_task")


@pytest.mark.parametrize(
    "text",
    [
        "左边的苹果有几个？",
        "不要抓左边的苹果",
        "把左边的苹果删掉",
        "取消",
        "How many apples are on the left?",
        "Don't pick up the left apple.",
    ],
)
def test_a_wrong_structured_change_cannot_revive_pending_motion(text):
    s = session()
    pending_grasp(s)
    before = s.conversation_memory.model_dump_json()
    raw = {"intent": "continue", "change": {"field": "target.selection", "value": "leftmost", "quote": text}}
    with pytest.raises(ValueError, match="context_"):
        compile_checked(s, text, raw)
    assert s.conversation_memory.model_dump_json() == before


def test_actual_disambiguation_can_still_reuse_a_grasp_without_another_model():
    s = session()
    pending_grasp(s)
    text = "左边的"
    raw = {"intent": "continue", "change": {"field": "target.selection", "value": "leftmost", "quote": text}}
    run = compile_checked(s, text, raw)
    turn = run.start(s, 1)
    assert SceneGrounder().ground(turn.task_intent, s.scene).entities[0].scene_object_ids == [12]


@pytest.mark.parametrize("text,route", [("桌上有几个苹果？", "scene_query"), ("删除苹果", "scene_edit")])
def test_append_does_not_promote_a_read_or_edit_into_unrelated_motion(text, route):
    s = session()
    pending_grasp(s)
    with pytest.raises(ValueError, match="context_"):
        compile_checked(s, text, {"intent": "append", "steps": [{"source_text": text}]}, route)


def test_completed_edit_cannot_be_reintroduced_by_semantic_completion():
    s = session()
    s.conversation_memory.active_failure_chain = FailureChain(
        chain_id="chain",
        root_failure_turn_id="t1",
        root_instruction="增加香蕉，然后删除苹果",
        step_ledger=[
            StepLedgerEntry(
                step_id="one",
                original_step_index=1,
                instruction="增加香蕉",
                route_hint="scene_edit",
                status="committed",
            ),
            StepLedgerEntry(
                step_id="two",
                original_step_index=2,
                instruction="删除苹果",
                route_hint="scene_edit",
                status="clarification",
            ),
        ],
    )
    text = "左边的"

    def plan(completion):
        return compile_checked(
            s,
            text,
            {"intent": "continue", "steps": [{"source_text": text, "instruction": completion}]},
            "scene_edit",
        )

    with pytest.raises(ValueError, match="context_completed_replay"):
        plan("增加香蕉")
    run = plan("删除最左边的苹果")
    assert [row.step_id for row in run.prefix] == ["one"]
    assert [segment.step.instruction for segment in run.segments] == ["删除最左边的苹果"]


def test_other_apple_excludes_only_the_authorized_instance_even_when_dialogue_differs():
    text = "Pick up the other apple"
    raw = {
        "v": VERSION,
        "s": "accepted",
        "k": "robot_task",
        "e": [{"id": "S", "n": "apple", "al": ["apple"], "c": "fruit", "base": "except_focus", "ct": 1}],
        "o": [{"op": "grasp", "t": "S", "dp": []}],
    }
    client, requests = provider(raw, raw, raw)
    s = session()
    pipe = BrainPipeline(client, None, context_mode="v3")
    s.dialogue = DialogueState(last_entity_ids=[11], accepted_utterances=["unrelated"])

    def understand(grants):
        return pipe.understand_turn(
            text, scene=s.scene, step_kind="robot_task", dialogue=s.dialogue, resolved_roles=grants
        )

    turn = understand({"exclude": present(s, "A", [12])})
    assert json.loads(requests[0]["messages"][1]["content"]) == {
        "instruction": text,
        "step_references": {"exclude": "exclude"},
    }
    assert turn.task_intent.entities[0].exclude_scene_object_ids == [12]
    assert not turn.focus_complements
    assert pipe.grounder.ground(turn.task_intent, s.scene).entities[0].scene_object_ids == [11]
    for bad in ({}, {"exclude": present(s, "A", [0])}):
        with pytest.raises(ValueError, match="dialogue_reference_missing"):
            understand(bad)


@pytest.mark.parametrize("u_says_held", [False, True])
def test_v3_held_pin_is_rechecked_and_never_causes_a_second_pick(u_says_held):
    s = session(
        SceneConfig(
            scene_schema_version=1,
            scene_id=13,
            scene_name="Table",
            scene_version=1,
            objects=[object_(5, "cup", "object"), object_(6, "cup", "object"), object_(7, "box", "object")],
        )
    )
    s.holding_object = 5
    text = "Put the cup you're holding in the box." if u_says_held else "Put the cup in the box."
    client, requests = provider(response(ref=u_says_held))
    pipe = BrainPipeline(client, None, context_mode="v3")
    s.pipeline = pipe
    pointer = build(s, "A", text).pointers["confirmed.held"]
    turn = pipe.understand_turn(
        text, scene=s.scene, step_kind="robot_task", resolved_roles={"source": pointer}
    )
    assert json.loads(requests[0]["messages"][1]["content"]) == {
        "instruction": text,
        "step_references": {"source": "bound"},
    }
    assert turn.held_roles == ["s"]
    turn = BrainTurn.model_validate_json(turn.model_dump_json())
    result = pipe.process_turn("place", turn, s.scene, held_object=5)
    assert result.grounded_task.entities[0].scene_object_ids == [5]
    assert [cmd.skill_name for cmd in result.commands.commands] == ["approach", "put", "retreat"]
    for actual in (None, 6):
        s.holding_object = actual
        with pytest.raises(ValueError, match="context_reference_stale"):
            resolve(s, "A", pointer)
        with pytest.raises(ValueError, match="grounding_binding_conflict: held_item"):
            pipe.process_turn("stale", turn, s.scene, held_object=actual)
    with pytest.raises(ValueError, match="grounding_binding_invalid: held_item"):
        BrainPipeline(client, None).process_turn("v2", turn, s.scene, held_object=5)


@pytest.mark.parametrize("held", [{"arm1": 8}, {"arm2": 11}, {"arm1": 8, "arm2": 11}])
def test_native_two_arm_pour_reuses_confirmed_grips_and_checks_explicit_side(dual_scene, held):  # noqa: F811
    for oid, name in ((8, "pitcher"), (11, "cup")):
        SceneIndex(dual_scene).component(oid, "Semantic").properties.update(
            semantic_name=name, category="object"
        )
    s = session(dual_scene)
    s.holding_by_arm = {"arm1": None, "arm2": None, **held}
    text = "Pour from the pitcher into the cup."
    raw = {
        "v": VERSION,
        "s": "accepted",
        "k": "robot_task",
        "e": [
            {"id": key, "n": name, "al": [name], "c": "object", "ct": 1}
            for key, name in (("S", "pitcher"), ("D", "cup"))
        ],
        "o": [{"op": "pour_water", "sr": "S", "ds": "D", "dp": []}],
    }
    client, requests = provider(raw)
    pipe = s.pipeline = BrainPipeline(client, None, context_mode="v3")
    snap = build(s, "A", text)
    grants = {
        role: snap.pointers["confirmed.held_" + side]
        for role, side in (("source", "arm1"), ("destination", "arm2"))
        if side in held
    }
    turn = pipe.understand_turn(text, scene=s.scene, step_kind="robot_task", resolved_roles=grants)
    assert json.loads(requests[0]["messages"][1]["content"]) == {
        "instruction": text,
        "step_references": dict.fromkeys(grants, "bound"),
    }
    turn.task_intent.operations[0].arm = "left"
    result = pipe.process_turn("pour", turn, s.scene, holding_by_arm=s.holding_by_arm)
    commands = [cmd.model_dump(mode="json") for cmd in result.commands.commands]
    picks = [cmd["parameters"]["target"] for cmd in commands if cmd["skill_name"] == "PickUp"]
    assert sorted(picks) == sorted({8, 11} - set(held.values()))
    (pour,) = [cmd for cmd in commands if cmd["skill_name"] == "Pour"]
    assert (pour["pouring_arm"], pour["receiving_arm"]) == ("arm1", "arm2")
    assert not any(cmd["skill_name"] == "PlaceOn" and cmd["arm"] in held for cmd in commands)
    turn.task_intent.operations[0].arm = "right"
    with pytest.raises(ValueError, match="grounding_binding_conflict: held_item"):
        pipe.process_turn("wrong-arm", turn, s.scene, holding_by_arm=s.holding_by_arm)


def test_unknown_hand_or_changed_hand_cannot_be_used_from_a_frozen_snapshot():
    s = session()
    arm = SimpleNamespace(state_known=False, holding_object=12)
    s.arm_states = SimpleNamespace(arms={"single": arm})
    text = "抓起苹果"
    snap = build(s, "A", text)
    assert snap.memory["holding"] == {"single": "unknown"} and not snap.pointers
    decision, _ = decode_page(snap, {"intent": "new_task", "steps": [{"source_text": text}]}, wire(snap))
    run = Run("A", snap, decision)
    arm.state_known = True
    with pytest.raises(ValueError, match="context_snapshot_changed"):
        run.verify(s, s.scene)
    assert not run.verified


def test_robot_merge_scopes_all_role_metadata_and_preserves_independent_terminals():
    first = grasp(implicit_quantities=["apple"], role_exclusions={"apple": ["pear"]})
    first.task_intent.entities.append(entity_("other"))
    first.task_intent.operations.append(Operation(operation_id="op-2", task_type="grasp", target="other"))
    second = grasp(held_roles=["apple"], focus_complements=["apple"], role_exclusions={"apple": ["banana"]})
    second.task_intent.spatial_relations = [SpatialRelation(subject="apple", relation="leftmost")]
    before = (first.model_dump_json(), second.model_dump_json())
    merged, bindings = combine([(first, {"apple": [11]}), (second, {"apple": [12]})], "A, then B")
    assert bindings == {"s1_apple": [11], "s2_apple": [12]}
    assert merged.implicit_quantities == ["s1_apple"]
    assert merged.held_roles == merged.focus_complements == ["s2_apple"]
    assert merged.role_exclusions == {"s1_apple": ["pear"], "s2_apple": ["banana"]}
    assert merged.task_intent.spatial_relations[0].subject == "s2_apple"
    a, b, c = merged.task_intent.operations
    assert c.depends_on == [a.operation_id, b.operation_id] and not b.depends_on
    assert before == (first.model_dump_json(), second.model_dump_json())
    second.held_roles = ["absent"]
    with pytest.raises(ValueError, match="context_reference_role_missing"):
        combine([(first, {}), (second, {})], "invalid")
