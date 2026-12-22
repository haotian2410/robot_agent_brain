"""Regressions for contradictory singleton grants and group-restricted rank."""

import pytest
from test_component_runtime import entity_, object_
from test_context_v3_safety_audit import grasp, session

from robot_agent_brain.context_v3.binding import authorize
from robot_agent_brain.context_v3.projection import present
from robot_agent_brain.contracts.spatial import SpatialRelation
from robot_agent_brain.grounding.scene_grounder import SceneGrounder


@pytest.mark.parametrize(
    "scope,size,expected", [("candidate_pool", 2, 1), ("all", 3, 2), ("all", 2, None)]
)
def test_selector_does_not_confuse_full_pool_with_result_count(scope, size, expected):
    from robot_agent_brain.contracts.task_intent import QuantityMode

    s = session()
    s.scene.objects.append(object_(16, "apple", position=(-10, 0, 0)))
    t = grasp()
    e = t.task_intent.entities[0]
    e.count = 2
    e.quantity_mode = QuantityMode(scope)
    t.task_intent.spatial_relations = [
        SpatialRelation(subject=e.entity_id, relation="leftmost")
    ]
    ref = present(s, "A", [11, 12, 16][:size])

    def select():
        return authorize(
            t, {"target": ref}, s.scene, grounder=SceneGrounder(), scoped=True
        )

    if expected is None:
        with pytest.raises(ValueError, match="dialogue_reference_ambiguous"):
            select()
    else:
        got = select().task_intent.entities[0].scene_object_ids
        assert len(got) == expected and set(got) <= set(ref.ids)


@pytest.mark.parametrize(
    "op,winner,wrong",
    [
        ("leftmost", 12, 11),
        ("rightmost", 11, 12),
        ("nearest", 11, 12),
        ("farthest", 12, 11),
    ],
)
def test_single_handle_cannot_define_the_comparison_domain(op, winner, wrong):
    s = session()
    t = grasp()
    anchor = "table" if op in {"nearest", "farthest"} else None
    if anchor:
        t.task_intent.entities.append(entity_("table", "surface"))
    t.task_intent.spatial_relations = [
        SpatialRelation(subject="apple", relation=op, reference=anchor)
    ]

    def resolve(ids):
        return authorize(
            t,
            {"target": present(s, "A", ids)},
            s.scene,
            grounder=SceneGrounder(),
            scoped=True,
        )

    with pytest.raises(ValueError, match="context_reference_conflict"):
        resolve([wrong])
    assert resolve([winner]).task_intent.entities[0].scene_object_ids == [winner]
    s.scene.objects.append(
        object_(16, "apple", position=(-10 if op == "leftmost" else 25, 0, 0))
    )
    assert resolve([winner, wrong]).task_intent.entities[0].scene_object_ids == [winner]
    assert not t.task_intent.entities[0].scene_object_ids


@pytest.mark.parametrize("text", ["另一个改成蓝色", "Make the other one red"])
def test_reference_polarity_is_never_inferred_as_positive(text):
    from test_manifest_diff import scene

    from robot_agent_brain.context_v3.manifest.diff import decode

    shot = scene(text)

    def one(key):
        return decode(
            {
                "intent": "follow_up",
                "steps": [{"id": "n1", "quote": text, "refs": {key: "r1"}}],
            },
            shot,
        )

    with pytest.raises(ValueError, match="context_reference_polarity"):
        one("target")
    assert one("exclude").steps[0].refs == {"exclude": "r1"}


def test_utterance_quote_cannot_advance_rows_omitted_by_truncation():
    from test_manifest_sequence import Tape, make, page

    from robot_agent_brain.context_v3.manifest.reader import read

    a, b = "move the plate right", "move the blue bottle back"
    _, shot = make([a, b])
    model = Tape(None, dict(page(a), quote=shot.current), page(b, start=2))
    assert len(read(model, shot).steps) == 2
    assert len(model.calls) == 3
    assert model.calls[-1]["body"]["page"]["remaining_input"].endswith(b)


def test_supersession_preface_can_cite_the_entire_message():
    from test_manifest_diff import scene

    from robot_agent_brain.context_v3.manifest.diff import compile_plan, decode

    shot = scene("取消上面的任务，打开微波炉")
    m = decode(
        {
            "intent": "new_task",
            "quote": shot.current,
            "steps": [{"id": "n1", "quote": "打开微波炉"}],
        },
        shot,
    )
    assert len(compile_plan(shot, m).revision.superseded) == 2
