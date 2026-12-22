"""Evidence, capability confinement and V2 isolation for context_decomposition.v1."""

import json

import pytest
from jsonschema import Draft202012Validator
from test_fusion_evidence import known
from test_fusion_router import provider

from robot_agent_brain.context_v3 import reader
from robot_agent_brain.context_v3.contracts import Pending, Pointer, Snapshot
from robot_agent_brain.context_v3.scheduler import Run, compile_run
from robot_agent_brain.context_v3.schema import wire
from robot_agent_brain.models.qwen_http import QwenProviderError
from robot_agent_brain.models.task_understanding import TaskUnderstandingRequest


def snapshot(text, *, pending=False):
    return Snapshot(
        text,
        '{"recent_tasks":[{"instruction":"旧请求"}]}',
        "test",
        pointers={"previous.focus": Pointer((7,), ("cup",), 12, "A")},
        patches={"target.selection": {"type": "string", "enum": ["leftmost", "rightmost"]}},
        pending=(Pending(key="p1", instruction="拿杯子"),) if pending else (),
    )


def test_only_authorized_references_and_structured_arguments():
    snap = snapshot("把它放到托盘里")
    raw = {
        "intent": "follow_up",
        "steps": [
            {
                "source_text": snap.current,
                "instruction": "把杯子放到托盘里",
                "references": {"previous.focus": "source"},
            }
        ],
    }
    schema = wire(snap)
    Draft202012Validator.check_schema(schema)
    got, end = reader.decode_page(snap, raw, schema)
    assert end == len(snap.current)
    assert got.steps[0].references[0].ref == "previous.focus"
    assert got.steps[0].source_span == (0, end)
    assert "12" not in json.dumps(schema)
    for bad in (
        {"route": "robot_task"},
        {"step": 12},
        {"scene_id": 1},
        {"origin": "pending"},
        {"from_step": {"step": 1, "role": "source"}},
        {"references": {"previous.something": "target"}},
        {"references": {"previous.focus": "whatever"}},
        {"references": {"previous.focus": 7}},
        {"instruction": "把编号#19放进箱子"},
        {"instruction": "从原始场景里删除水杯"},
    ):
        with pytest.raises(ValueError):
            reader.decode_page(snap, {**raw, "steps": [{**raw["steps"][0], **bad}]}, schema)


def test_source_cannot_skip_negative_or_duplicate_a_committed_span():
    snap = snapshot("不要移动餐盘，拿起盒子")
    for quote in ("拿起盒子", "不要移盘子"):
        with pytest.raises(ValueError):
            reader.decode_page(snap, {"intent": "new_task", "steps": [{"source_text": quote}]}, wire(snap))
    with pytest.raises(ValueError):
        reader.decode_page(
            snap, {"intent": "new_task", "steps": [{"source_text": snap.current}]}, wire(snap), 2
        )


@pytest.mark.parametrize("intent", ["continue", "revise", "append", "follow_up"])
def test_deictic_command_requires_a_real_grant_before_routing(intent):
    snap = snapshot("Just pick up the same one.", pending=intent != "follow_up")
    if snap.pending:
        snap.pending[0].roles["target"] = snap.pointers["previous.focus"]
    raw = {"intent": intent, "steps": [{"source_text": snap.current, "instruction": "Pick up the same cup."}]}
    with pytest.raises(ValueError, match="context_reference_required"):
        reader.decode_page(snap, raw, wire(snap))
    repaired = wire(snap, needs_reference=True)
    schema = Draft202012Validator(repaired)
    assert not schema.is_valid(raw)
    raw["steps"][0]["references"] = {}
    assert not schema.is_valid(raw)
    raw["steps"][0]["references"] = {"previous.focus": "target"}
    assert reader.decode_page(snap, raw, repaired)[0].steps[0].references[0].ref == "previous.focus"
    assert schema.is_valid({"intent": "clarify", "question": "Which one?"})


@pytest.mark.parametrize(
    "prefix,suffix,ok",
    [
        ("取消这个任务，", "吧。", True),
        ("改", "", True),
        ("那就", "", True),
        ("不要", "", False),
        ("还是不要", "", False),
        ("不对，", "吗？", False),
        ("取消这个任务，", "但不要松手", False),
        ("请先把球放下，", "", False),
    ],
)
def test_independent_instruction_cannot_remove_a_condition_or_actuate_a_question(prefix, suffix, ok):
    cmd = "拿起右边的物体"
    snap = snapshot(f"{prefix}{cmd}{suffix}", pending=True)
    wire_value = {"intent": "new_task", "steps": [{"source_text": snap.current, "instruction": cmd}]}
    if ok:
        assert reader.decode_page(snap, wire_value, wire(snap))[0].steps[0].instruction == cmd
    else:
        with pytest.raises(ValueError, match="context_independent_rewrite"):
            reader.decode_page(snap, wire_value, wire(snap))


class Tape:
    def __init__(self, *replies):
        self.replies = iter(replies)
        self.calls = []
        self.last_raw_text = {}
        self.planner_max_completion_tokens = 90
        self.routes = []

    def _call(self, stage, sys, user, schema, parser, **kwargs):
        assert stage == "context_decomposition"
        data = next(self.replies)
        self.calls.append({"body": json.loads(user), "retry": kwargs["retry_index"]})
        if data is None:
            raise QwenProviderError("truncated", code="model_output_truncated")
        return parser(data)

    def decide_routes(self, clauses):
        self.routes.append(clauses)
        return ["robot_task"] * len(clauses)


def test_wire_single_step_cannot_invent_a_predecessor_but_page_can_consume_one():
    snap = snapshot("把小球放到盒子里，再旋转它")
    schema = wire(snap)
    first, second = {"source_text": "把小球放到盒子里"}, {"source_text": "再旋转它"}
    edge = {"step": 2, "from_step": 1, "role": "target"}
    request = {"intent": "new_task", "steps": [first], "links": [edge]}
    assert not Draft202012Validator(schema).is_valid(request)
    assert Draft202012Validator(schema).is_valid(dict(request, steps=[first, second]))
    assert not Draft202012Validator(wire(snap, limit=1)).is_valid(dict(request, steps=[first, second]))
    page = wire(snap, limit=1, covered=1, locked="new_task")
    payload = {"intent": "new_task", "steps": [second], "via": {"target": 1}}
    for bad in ({"target": 2}, {"other": 1}, {"target": 0}, {"target": True}):
        assert not Draft202012Validator(page).is_valid(dict(payload, via=bad))
    assert not Draft202012Validator(page).is_valid(dict(payload, links=[edge]))
    value, end = reader.decode_page(snap, payload, page, len(first["source_text"]), 1)
    assert end == len(snap.current)
    assert value.steps[0].references[0].ref == "step_1.result"


@pytest.mark.parametrize(
    "text,ok",
    [
        ("Take the green can.", True),
        ("拿起#00FF00的罐子", True),
        ("拿起#00FF007F的罐子", False),
        ("Pick the red can.", False),
    ],
)
def test_provenance_preserves_actual_colour_even_when_language_changes(text, ok):
    snap = snapshot("绿色的", pending=True)
    data = {"intent": "continue", "steps": [{"source_text": snap.current, "instruction": text}]}
    if ok:
        assert reader.decode_page(snap, data, wire(snap))[0].steps[0].instruction == text
    else:
        with pytest.raises(ValueError, match="context_literal_provenance"):
            reader.decode_page(snap, data, wire(snap))


@pytest.mark.parametrize("count", [1, 6, 7, 12])
def test_unbounded_batches_lock_intent_and_merge_across_pages(count):
    parts = ["Pick the piece " + str(i) for i in range(1, count + 1)]
    snap = snapshot(", ".join(parts))
    tape = Tape(None, *({"intent": "new_task", "steps": [{"source_text": t}]} for t in parts))
    plan = reader.read(tape, snap)
    assert [s.step for s in plan.steps] == list(range(1, count + 1))
    assert not tape.routes
    assert tape.calls[-1]["body"]["memory"] == snap.memory
    assert len(tape.calls) == count + 1
    compiled = compile_run(None, Run("A", snap, plan), tape)
    assert tape.routes == [parts]
    assert len(compiled.segments) == 1
    assert compiled.segments[0].clauses == parts
    assert compiled.segments[0].turn is None


def test_partial_page_cannot_cancel_change_intent_or_stall():
    snap = snapshot("拿起甲，再拿起乙")
    first = {"intent": "new_task", "steps": [{"source_text": "拿起甲"}]}
    for wrong in (
        first,
        {"intent": "status"},
        {"intent": "clarify", "question": "哪一个？"},
        {"intent": "follow_up", "steps": [{"source_text": "拿起乙"}]},
    ):
        tape = Tape(first, wrong)
        with pytest.raises(ValueError):
            reader.read(tape, snap)
        assert not tape.routes
    with pytest.raises(QwenProviderError, match="truncated"):
        reader.read(Tape(None, None), snap)


@pytest.mark.parametrize(
    "route,text",
    [
        ("scene_edit", "增加一个香蕉"),
        ("scene_layout", "用香蕉摆成两排"),
        ("robot_task", "把香蕉放入杯子"),
        ("scene_query", "有几个杯子？"),
    ],
)
def test_wire_is_independent_of_unrelated_history_and_ungranted_scene(route, text):
    client, _ = provider()

    def wire_for(mark):
        req = TaskUnderstandingRequest(
            instruction=text,
            route_hint=route,
            step_references={},
            asset_catalog=known(),
            task_memory=[mark, "assistant:" + mark],
            scene_context={
                "history": mark,
                "intent_draft": mark,
                "focus_markers": {"dialogue_ref": [mark]},
                "focus": {mark: {"names": ["banana"], "ids": [1]}},
                "focused_member_counts": {mark: 2},
                "arrangements": [{"instruction": mark}],
                "assistant": mark,
                "objects": [],
            },
        )
        packet = client.build_understanding_request(req)
        return packet.prompt, packet.content, packet.schema

    first = wire_for("DO_NOT_EXPORT_RAW_HISTORY")
    assert first == wire_for("OTHER_HISTORY")
    assert "DO_NOT_EXPORT_RAW_HISTORY" not in str(first)
    data = json.loads(first[1])
    assert "task_memory" not in data
    assert data["step_references"] == {}
    if route == "robot_task":
        assert data == {"instruction": text, "step_references": {}}


def test_proposal_options_are_not_history_or_permission_to_execute():
    snap = snapshot("左边的", pending=True)
    good = {
        "intent": "continue",
        "change": {"field": "target.selection", "value": "leftmost", "quote": "左边的"},
    }
    assert reader.decode_page(snap, good, wire(snap))[0].change.field == "target.selection"
    for bad in ({"value": "middle"}, {"field": "source.name"}, {"quote": "右边"}):
        with pytest.raises(ValueError):
            reader.decode_page(snap, dict(good, change={**good["change"], **bad}), wire(snap))
    with pytest.raises(ValueError):
        reader.decode_page(
            snap, {"intent": "append", "steps": [{"source_text": "左边的", "origin": "pending"}]}, wire(snap)
        )
