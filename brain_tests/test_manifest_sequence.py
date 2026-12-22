"""One activation and one route batch independent of technical page boundaries."""

import json

import pytest
from test_component_runtime import object_
from test_context_v3_contracts import Tape
from test_context_v3_safety_audit import session
from test_fusion_held_roles import response
from test_fusion_router import provider

from robot_agent_brain.context_v3.manifest.diff import decode
from robot_agent_brain.context_v3.manifest.entry import compile_run
from robot_agent_brain.context_v3.manifest.reader import read
from robot_agent_brain.context_v3.manifest.runtime import Run
from robot_agent_brain.context_v3.manifest.view import build
from robot_agent_brain.contracts.scene import SceneConfig
from robot_agent_brain.models.qwen_http import QwenProviderError
from robot_agent_brain.pipeline import BrainPipeline


def make(texts, *, before=None):
    s = before or session()
    utterance = ", ".join(texts)
    return s, build(s, "A", utterance, "T")


def page(*texts, start=1):
    return {
        "intent": "new_task",
        "steps": [
            {"id": "n" + str(i), "quote": text} for i, text in enumerate(texts, start)
        ],
    }


@pytest.mark.parametrize("n", [1, 6, 7, 12])
@pytest.mark.parametrize("paged", [False, True])
def test_segmentation_never_follows_budget(n, paged):
    texts = [f"put box {i} inside the cupboard" for i in range(1, n + 1)]
    s, v = make(texts)
    batch = (
        [None] + [page(t, start=i) for i, t in enumerate(texts, 1)]
        if paged
        else [page(*texts)]
    )
    model = Tape(*batch)
    decision = read(model, v)
    assert len(model.calls) == len(batch)
    if paged:
        assert model.calls[-1]["body"]["page"]["remaining_input"].endswith(texts[-1])
        assert len({p["snapshot"] for p in model.last_decomposition_pages}) == 1
    run = Run(v, decision=decision)
    compile_run(s, run, model)
    assert model.routes == [texts]
    assert len(run.segments) == 1 and run.segments[0].clauses == texts
    assert len(set(run.program.revision.order)) == n
    assert [
        v.current[a:b] for a, b in (p.origin.span for p in run.program.actions)
    ] == texts
    assert not run.activated and not s.conversation_memory.manifest


def test_interleaved_domains_keep_real_boundaries():
    texts = [
        "拿起红球",
        "把书改成蓝色",
        "把三个杯子排成一排",
        "桌上有几个盒子",
        "打开柜门",
        "关上柜门",
    ]
    s, v = make(texts)
    model = Tape(page(*texts))
    routes = [
        "robot_task",
        "scene_edit",
        "scene_layout",
        "scene_query",
        "robot_task",
        "robot_task",
    ]
    model.decide_routes = lambda x: routes if x == texts else []
    r = Run(v, decision=read(model, v))
    compile_run(s, r, model)
    assert [seg.step.kind.value for seg in r.segments] == routes[:-1]
    assert r.segments[-1].clauses == texts[-2:]


def test_no_progress_is_terminal_before_router_or_lease():
    texts = ["put box A on the shelf", "put box B on the tray"]
    s, v = make(texts)
    model = Tape(None, page(texts[0]), page(texts[0]))
    with pytest.raises(ValueError, match="context_page_no_progress"):
        read(model, v)
    assert len(model.calls) == 3 and not model.routes
    assert (
        not s.conversation_memory.pending_context and not s.conversation_memory.manifest
    )


def test_incomplete_last_page_cannot_authorize_earlier_side_effects():
    s, v = make(["删除盘子", "夹起杯子"])
    model = Tape(None, page("删除盘子"), None)
    with pytest.raises(
        QwenProviderError, match="context_decomposition_output_truncated"
    ):
        read(model, v)
    assert len(model.calls) == 3 and not model.routes
    assert (
        not s.conversation_memory.pending_context and not s.conversation_memory.manifest
    )


def test_page_can_resolve_a_previous_step_result_without_losing_producer_id():
    texts = ["新增两只杯子", "把它们都改成紫色"]
    s, v = make(texts)
    second = page(texts[1], start=2)
    second["steps"][0]["refs"] = {"target": "n1.created_set"}
    tape = Tape(None, page(texts[0]), second)
    tape.decide_routes = lambda _: ["scene_edit", "scene_edit"]
    r = Run(v, decision=read(tape, v))
    compile_run(s, r, tape)
    one, two = r.program.actions
    assert two.depends_on == {"target": one.key} and two.origin.result_roles == {
        "target": "created_set"
    }
    r.verify(s, s.scene)
    r.activate(s)
    with pytest.raises(ValueError, match="context_step_result_unavailable"):
        r.start(s, 2)


@pytest.mark.parametrize("held_explicit", [False, True])
def test_confirmed_hand_survives_new_action_and_is_not_reacquired(held_explicit):
    text = "Put the cup you're holding in the box." if held_explicit else "Put the cup in the box."
    client, requests = provider(response(ref=held_explicit))
    s = session(
        SceneConfig(
            scene_schema_version=1,
            scene_id=14,
            scene_version=1,
            scene_name="worktop",
            objects=[
                object_(5, "cup", "object"),
                object_(6, "cup", "object"),
                object_(7, "box", "object"),
            ],
        )
    )
    pipe = s.pipeline = BrainPipeline(client, None, context_mode="v3.1")
    s.holding_object = 5
    _, v = make([text], before=s)
    alias = v.memory["confirmed_hands"]["single"]
    raw = page(text)
    raw.update(intent="follow_up")
    raw["steps"][0]["refs"] = {"source": alias}
    r = Run(v, decision=decode(raw, v))
    compile_run(s, r, Tape())
    r.verify(s, s.scene)
    r.activate(s)
    assert r.start(s, 1) is None
    turn = pipe.understand_turn(
        text, scene=s.scene, step_kind="robot_task", resolved_roles=r.current.refs
    )
    r.current.check_turn(turn)
    assert json.loads(requests[0]["messages"][1]["content"]) == {
        "instruction": text,
        "step_references": {"source": "bound"},
    }
    result = pipe.process_turn("place", turn, s.scene, held_object=5)
    assert result.grounded_task.entities[0].scene_object_ids == [5]
    assert [cmd.skill_name for cmd in result.commands.commands] == [
        "approach",
        "put",
        "retreat",
    ]
    for actual in (None, 6):
        with pytest.raises(ValueError, match="grounding_binding_conflict: held_item"):
            pipe.process_turn("stale", turn, s.scene, held_object=actual)
