"""Result capabilities come from routes, never from free-form model assertions."""

import pytest
from test_context_v3_contracts import Tape
from test_manifest_sequence import make, page

from robot_agent_brain.context_v3.manifest.entry import compile_run
from robot_agent_brain.context_v3.manifest.reader import read
from robot_agent_brain.context_v3.manifest.runtime import Run
from robot_agent_brain.context_v3.manifest.state import OUTPUTS, RESULT_ROLES, ROUTES


def test_all_result_roles_have_declared_producers():
    assert set(RESULT_ROLES) == set(ROUTES)
    assert set.union(set(), *RESULT_ROLES.values()) == set(OUTPUTS)


@pytest.mark.parametrize("paged", [True, False])
@pytest.mark.parametrize(
    "producer, invalid",
    [
        ("robot_task", "created_set"),
        ("scene_query", "created_set"),
        ("scene_layout", "destination"),
        ("scene_edit", "source"),
    ],
)
def test_impossible_results_abort_before_even_an_independent_edit(
    paged, producer, invalid
):
    texts = ["把碗改成蓝色", "检查第二件物体", "把它也改成绿色"]
    s, view = make(texts)
    if paged:
        raw = [None, *[page(text, start=i) for i, text in enumerate(texts, 1)]]
    else:
        raw = [page(*texts)]
    raw[-1]["steps"][-1]["refs"] = {"target": "n2." + invalid}
    model = Tape(*raw)
    batches = []

    def decide(clauses):
        batches.append(clauses)
        return ["scene_edit", producer, "scene_edit"]

    model.decide_routes = decide
    before = repr(s.conversation_memory), repr(s.scene)
    op = Run(view, decision=read(model, view))
    if paged:
        body = model.calls[-1]["body"]
        assert body["original_input"] == view.current
        assert body["page"]["next_new_id"] == "n3"
        assert body["page"]["format"]["id"] == "n3"
        assert body["page"]["prefix"] == {"n1": texts[0], "n2": texts[1]}
        assert "memory" not in body
    with pytest.raises(
        ValueError, match="context_result_role_invalid:n3.target<-n2." + invalid
    ):
        compile_run(s, op, model)
    assert before == (repr(s.conversation_memory), repr(s.scene))
    assert not op.segments and not op.activated
    assert batches == [texts]


@pytest.mark.parametrize("output", ["target", "source", "focus", "destination"])
def test_possible_outputs_keep_the_origin_and_merge_robot_steps_across_pages(output):
    texts = ["把球放进杯子", "把它放到盘子旁"]
    s, view = make(texts)
    raw = page(texts[1], start=2)
    raw["steps"][0]["refs"] = {"source": "n1." + output}
    model = Tape(None, page(texts[0]), raw)
    op = Run(view, decision=read(model, view))
    compile_run(s, op, model)
    assert len(op.segments) == 1
    first, second = op.segments[0].parts
    assert second.depends_on == {"source": first.key}
    assert second.origin.result_roles == {"source": output}
    assert model.routes == [texts]
