"""A referenced pool and the requested subset retain different cardinalities."""

import json

import pytest
from jsonschema import Draft202012Validator, ValidationError
from test_component_runtime import object_
from test_context_v3_safety_audit import session
from test_fusion_router import provider
from test_manifest_runtime import robot_response

from robot_agent_brain.context_v3.binding import authorize
from robot_agent_brain.context_v3.manifest.members import group
from robot_agent_brain.context_v3.projection import present
from robot_agent_brain.context_v3.sequence import combine
from robot_agent_brain.contracts.turn import BrainTurn
from robot_agent_brain.grounding.scene_grounder import SceneGrounder
from robot_agent_brain.models.fusion_domains import decode_output, robot_request
from robot_agent_brain.models.task_understanding import TaskUnderstandingRequest


def req(n=2, **options):
    return TaskUnderstandingRequest(
        instruction=f"把刚才的三个苹果中最左边的{n}个放到篮子里",
        route_hint="robot_task",
        step_references={"source": "bound_set"},
        preserve_omissions=options.get("enabled", True),
    )


def reply(**ct):
    raw = robot_response()
    raw["o"] = raw["o"][:1]
    raw["o"][0].pop("si")
    raw["e"] = raw["e"][:2]
    raw["e"][0].update(ct=ct, c="fruit", by=[{"rl": "leftmost"}])
    return raw


@pytest.mark.parametrize("n", [1, 2])
def test_successful_scoped_subset_survives_reuse_and_relabeling(n):
    m, calls = provider(reply(pool=3, take=n))
    t = m.understand_turn(req(n))
    assert t.selection_pools == {"a": 3}
    assert group(t, t.task_intent.entities[0]).requested_count == n
    assert len(calls) == 1 and "scene_context" not in json.loads(
        calls[0]["messages"][-1]["content"]
    )
    s = session()
    s.scene.objects.append(object_(19, "apple", position=(-10, 0, 0)))
    s.scene.objects.append(object_(21, "apple", position=(-15, 0, 0)))

    def bound(turn, ids):
        return authorize(
            turn,
            {"source": present(s, "scope", ids)},
            s.scene,
            grounder=SceneGrounder(),
            scoped=True,
        )

    with pytest.raises(ValueError, match="context_reference_count_conflict"):
        bound(t, [11, 12])
    out = bound(t, [11, 12, 19])
    picked = out.task_intent.entities[0].scene_object_ids
    assert len(picked) == n and 19 in picked and 21 not in picked
    again = bound(BrainTurn.model_validate_json(out.model_dump_json()), [11, 12, 19])
    assert again == out
    merged, _ = combine([(t, {}), (t, {})], "合段")
    assert merged.selection_pools == {"s1_a": 3, "s2_a": 3}


def test_take_never_grants_more_than_the_declared_scope():
    _, _, schema = robot_request(req(), True)
    with pytest.raises(ValueError, match="context_reference_count_conflict"):
        decode_output(
            "robot_task", schema, reply(pool=2, take=3), True, preserve_omissions=True
        )


@pytest.mark.parametrize(
    "bad",
    [
        dict(pool=3),
        dict(pool=3, take=0),
        dict(pool=3, take=4),
        dict(pool=7, take=2),
        dict(pool=2, take=True),
    ],
)
def test_bad_cardinalities_never_silently_default_to_one(bad):
    _, _, schema = robot_request(req(), True)
    with pytest.raises(ValidationError):
        Draft202012Validator(schema).validate(reply(**bad))


def test_v3_unmodified_wire():
    _, _, schema = robot_request(req(enabled=False), True)
    Draft202012Validator(schema).validate(reply(pool=3))
    with pytest.raises(ValidationError):
        Draft202012Validator(schema).validate(reply(pool=3, take=2))
