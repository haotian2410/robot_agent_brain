"""Proposals may change a landing parameter without changing either end of the transfer."""

import pytest
from test_context_v3_revise import change, pending_steps
from test_context_v3_safety_audit import compile_checked, entity_, session

from robot_agent_brain.context_v3.contracts import Pending
from robot_agent_brain.context_v3.projection import build
from robot_agent_brain.contracts.task_intent import (
    Operation,
    PlacementTarget,
    TaskIntent,
)
from robot_agent_brain.contracts.turn import BrainTurn
from robot_agent_brain.web.protocol import digest


def relative(*, inside=False):
    s = session()
    text = "把苹果放进篮子" if inside else "把苹果放在篮子左边"
    target = (
        PlacementTarget(kind="container_interior", reference="basket", relation="inside")
        if inside
        else PlacementTarget(kind="relative_object", reference="basket", relation="left_of")
    )
    turn = BrainTurn(
        turn_kind="robot_task",
        instruction=text,
        status="accepted",
        task_intent=TaskIntent(
            instruction=text,
            entities=[entity_(), entity_("basket", "container")],
            operations=[
                Operation(
                    operation_id="op-1",
                    task_type="pick_and_place",
                    source="apple",
                    destination="basket",
                    placement_target=target,
                )
            ],
        ),
    )
    s.conversation_memory.pending_context = [
        Pending(
            key="p1",
            instruction=text,
            route="robot_task",
            clauses=[text],
            bindings={"apple": [11], "basket": [12]},
            canonical=turn.model_dump(mode="json"),
            scene_digest=digest(s.scene),
            catalog_revision=s.pipeline.asset_catalog.revision,
        )
    ]
    return s


def patch(s, text, key, value):
    prior = s.conversation_memory.pending_context[0]
    before = prior.model_dump(mode="json")
    r = compile_checked(s, text, change(text, key, value))
    (p,) = r.segments[0].parts
    assert p.bindings == before["bindings"]
    assert before == prior.model_dump(mode="json")
    s.conversation_memory.pending_context = [p]
    turn = BrainTurn.model_validate(p.canonical)
    (op,) = turn.task_intent.operations
    assert (op.source, op.destination) == ("apple", "basket")
    return op.placement_target


def test_add_then_revise_a_separation_and_side_without_another_u():
    s = relative()
    t = patch(s, "边缘间距五厘米", "landing_spacing", "edge_to_edge")
    assert t.relation == "left_of" and t.offset.measurement.metres == pytest.approx(0.05)
    assert t.offset.basis == "edge_to_edge" and t.offset.basis_source == "explicit"
    t = patch(s, "改到后面", "landing_relation", "behind")
    assert t.relation == "behind" and t.offset.measurement.metres == pytest.approx(0.05)
    t = patch(s, "30 mm", "landing_distance", "30 mm")
    assert t.relation == "behind" and t.offset.measurement.metres == pytest.approx(0.03)
    assert t.offset.basis == "edge_to_edge"
    t.offset.measurement.verify_binding("30 mm", "op-1", "placement_offset")


def test_new_separation_preserves_default_and_requires_literal_evidence():
    s = relative()
    with pytest.raises(ValueError):
        patch(s, "10 mm", "landing_distance", "10 cm")
    t = patch(s, "10 mm", "landing_spacing", "product_default")
    assert t.offset.basis_source == "product_default"
    assert t.offset.measurement.metres == pytest.approx(0.01)
    assert not {"landing_distance", "landing_relation"}.intersection(build(s, "A", "3 cm or 7 cm").patches)


@pytest.mark.parametrize("unrelated", ["好", "right now", "改到后方", "左边"])
def test_landing_change_requires_the_direction_it_specifies(unrelated):
    with pytest.raises(ValueError):
        patch(relative(), unrelated, "landing_relation", "right_of")


def test_explicit_english_side_change_keeps_the_same_members():
    t = patch(relative(), "Actually, on the right instead.", "landing_relation", "right_of")
    assert t.relation == "right_of" and t.offset is None


def test_no_side_or_gap_inferred_for_an_interior_or_unresolved_selector():
    s = relative(inside=True)
    assert "landing_distance" not in build(s, "A", "隔开10厘米").patches
    assert "landing_relation" not in build(s, "A", "右边的").patches
    s = relative()
    s.conversation_memory.pending_context[0].unresolved = "source"
    assert "landing_relation" not in build(s, "A", "左边的").patches


@pytest.mark.parametrize(
    "a,b,expected",
    [
        ("先把甲放入盒子", "再把乙放在桌上", "把乙放在桌上；然后把甲放入盒子"),
        ("First, lift A", "Then move B", "move B; then lift A"),
        (
            "Pick up the first cup",
            "放最后一个球",
            "放最后一个球; then Pick up the first cup",
        ),
    ],
)
def test_reordered_unbound_sequence_has_no_contradictory_position_words(a, b, expected):
    s = pending_steps(a, b)
    text = "调换两项的执行次序"
    r = compile_checked(s, text, change(text, "step_order", [2, 1]))
    assert r.segments[0].step.instruction == expected
    assert [p.instruction for p in r.snapshot.pending] == [a, b]
