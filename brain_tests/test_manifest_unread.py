"""A named amendment on a step that never acquired a valid domain structure."""

import json

import pytest
from test_context_v3_safety_audit import session
from test_fusion_evidence import known
from test_fusion_router import provider
from test_manifest_diff import old, scene

from robot_agent_brain.context_v3.contracts import Pending
from robot_agent_brain.context_v3.manifest.diff import decode
from robot_agent_brain.context_v3.manifest.domain import _named_roles
from robot_agent_brain.context_v3.manifest.entry import compile_run
from robot_agent_brain.context_v3.manifest.runtime import Run
from robot_agent_brain.models.fusion_roles import VERSION
from robot_agent_brain.models.task_understanding import TaskUnderstandingRequest
from robot_agent_brain.pipeline import BrainPipeline


def amended(answer="Pick up the banana.", term="banana"):
    step = old("unresolved", "x", "y", 7)
    step.instruction = step.origin.quote = "Pick up the same one."
    step.origin.span = (0, len(step.instruction))
    step.canonical = None
    step.bindings.clear()
    view = scene(answer, rows=[step])
    manifest = decode(
        {
            "intent": "update",
            "steps": [
                {"id": "p1", "quote": answer, "edit": {"target": {"name": term}}}
            ],
        },
        view,
    )
    run = Run(view, decision=manifest)
    sess = session()
    compile_run(sess, run, None)
    return sess, run.segments[0]


def grasp(name):
    return {
        "v": VERSION,
        "s": "accepted",
        "k": "robot_task",
        "e": [{"id": "s", "n": name, "c": "object", "ct": 1, "al": ["same one"]}],
        "o": [{"op": "grasp", "t": "s", "dp": []}],
    }


@pytest.mark.parametrize("model_name", ["banana", "dialogue_focus"])
def test_name_survives_restart_and_is_not_a_scene_grant(model_name):
    sess, seg = amended()
    original = seg.parts[0]
    assert not original.canonical and not original.grants
    seg.parts[0] = Pending.model_validate_json(original.model_dump_json())
    model, packets = provider(grasp(model_name))
    sess.pipeline = BrainPipeline(model, None, context_mode="v3.1")
    sess.pipeline.asset_catalog = known()
    turn = seg.begin(sess)
    assert turn.task_intent.entities[0].semantic_name == "banana"
    assert not turn.task_intent.entities[0].scene_object_ids and not seg.bindings
    assert seg.parts[0].key == original.key
    assert not seg.parts[0].origin.changes and original.origin.changes
    assert len(packets) == 1
    assert json.loads(packets[0]["messages"][-1]["content"]) == {
        "instruction": original.instruction,
        "step_references": {},
        "role_names": {"target": "banana"},
    }


def test_unread_step_cannot_import_unattested_or_stale_name():
    _, seg = amended()
    step = seg.parts[0]
    step.origin.fields["target.name"].quote = "Use a different one."
    with pytest.raises(ValueError, match="context_field_evidence_missing"):
        _named_roles(step)


def test_retry_has_the_identical_user_scope_without_scene_or_chat():
    invalid = grasp("banana")
    invalid["o"] = [
        {
            "op": "pick_and_place",
            "sr": "s",
            "ds": "s",
            "pt": {"ki": "free_space"},
            "dp": [],
        }
    ]
    model, packets = provider(invalid, grasp("banana"))
    req = TaskUnderstandingRequest(
        instruction="Pick up the same one.",
        route_hint="robot_task",
        role_names={"target": "banana"},
        preserve_omissions=True,
        step_references={},
        task_memory=["OLD-TEXT"],
        scene_context={"objects": [{"secret": "REAL-ID"}]},
    )
    assert model.understand_turn(req).task_intent.operations[0].task_type == "grasp"
    assert len(packets) == 2 and model.calls[1]["retry_index"] == 1
    for p in packets:
        v = json.loads(p["messages"][-1]["content"])
        assert v["role_names"] == {"target": "banana"}
        assert "REAL-ID" not in json.dumps(p) and "OLD-TEXT" not in json.dumps(p)


def test_newly_typed_patch_is_private_until_the_entire_segment_is_ready():
    sess, seg = amended()
    second = old("later", "apple", "tray", 8)
    second.canonical = None
    second.bindings.clear()
    seg.parts.append(second)
    seg.run.program.actions.append(second)
    before = [step.model_dump() for step in seg.parts]
    question = "Which container should I use?"
    model, packets = provider(
        grasp("banana"),
        {
            "v": VERSION,
            "s": "clarification_required",
            "k": "robot_task",
            "q": question,
        },
    )
    sess.pipeline = BrainPipeline(model, None, context_mode="v3.1")
    sess.pipeline.asset_catalog = known()
    turn = seg.begin(sess)
    assert turn.clarification_question == question
    assert not seg.ready and not seg.units and not seg.lineage
    assert before == [step.model_dump() for step in seg.parts]
    assert before == [step.model_dump() for step in seg.run.program.actions]
    assert "role_names" not in packets[1]["messages"][-1]["content"]


def test_failed_role_audit_cannot_publish_unverified_u(monkeypatch):
    sess, seg = amended()
    original = seg.parts[0].model_dump_json()
    model, _ = provider(grasp("banana"))
    sess.pipeline = BrainPipeline(model, None, context_mode="v3.1")
    sess.pipeline.asset_catalog = known()

    def deny(part, turn):
        assert not part.canonical
        raise ValueError("context_action_conflict")

    monkeypatch.setattr(seg.run, "audit", deny)
    with pytest.raises(ValueError, match="context_action_conflict"):
        seg.begin(sess)
    assert seg.parts[0].model_dump_json() == original
    assert seg.run.program.actions[0].model_dump_json() == original
    assert not seg.ready and not seg.units


def test_question_survives_domain_preparation_without_partial_dispatch():
    sess, seg = amended()
    question = "Which color should I use?"
    model, _ = provider(
        {"v": VERSION, "s": "clarification_required", "k": "robot_task", "q": question}
    )
    sess.pipeline = BrainPipeline(model, None, context_mode="v3.1")
    turn = seg.begin(sess)
    assert (
        turn.status == "clarification_required"
        and turn.clarification_question == question
    )
    assert not seg.ready and not seg.units and not seg.lineage
    assert seg.parts[0].canonical is None and seg.parts[0].origin.changes


def test_amendment_cannot_replace_an_unrelated_role_or_bind_two_values():
    sess, seg = amended()
    model, _ = provider(grasp("dialogue_focus"), grasp("dialogue_focus"))
    pipeline = BrainPipeline(model, None, context_mode="v3.1")
    pipeline.asset_catalog = known()
    for names, code in [
        ({"destination": "banana"}, "dialogue_reference_missing"),
        ({"source": "banana", "target": "cup"}, "dialogue_reference_ambiguous"),
    ]:
        with pytest.raises(ValueError, match=code):
            pipeline.understand_turn(
                seg.parts[0].instruction,
                scene=sess.scene,
                step_kind="robot_task",
                resolved_roles={},
                role_names=names,
            )


@pytest.mark.parametrize(
    "route,role",
    [
        ("robot_task", "source"),
        ("robot_task", "destination"),
        ("scene_query", "target"),
        ("scene_edit", "reference"),
        ("scene_layout", "members"),
    ],
)
def test_named_domain_payload_is_explicit_and_keeps_private_text_out(route, role):
    model, _ = provider()
    payload = TaskUnderstandingRequest(
        instruction="Use that instead.",
        route_hint=route,
        role_names={role: "杯子"},
        step_references={},
        preserve_omissions=True,
        scene_context={"old_chat": "old-user-message"},
        task_memory=["old-user-message"],
    )
    req = model.build_understanding_request(payload)
    assert json.loads(req.content)["role_names"] == {role: "杯子"}
    assert "old-user-message" not in req.content
    if route == "robot_task":
        assert set(json.loads(req.content)) == {
            "instruction",
            "step_references",
            "role_names",
        }
    plain = model.build_understanding_request(
        payload.model_copy(update={"role_names": None})
    )
    assert "role_names" not in plain.content and "role_names" not in plain.prompt
    assert req.schema == plain.schema


@pytest.mark.parametrize(
    "extra",
    [
        {"step_references": None},
        {"step_references": {"target": "bound"}},
        {"preserve_omissions": False},
        {"step_units": {"u1": "Pick it up."}},
    ],
)
def test_no_named_amendment_on_legacy_combined_or_bound_input(extra):
    model, _ = provider()
    req = TaskUnderstandingRequest(
        instruction="pick it up",
        route_hint="robot_task",
        role_names={"target": "apple"},
        **({"step_references": {}, "preserve_omissions": True} | extra),
    )
    with pytest.raises(ValueError, match="context_role_scope_conflict"):
        model.build_understanding_request(req)
