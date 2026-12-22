"""The schema and prompt offer exactly the evidence the compiler can cite."""

import json

import pytest
from test_manifest_diff import scene

from robot_agent_brain.context_v3.manifest.protocol import validate, wire
from robot_agent_brain.context_v3.manifest.reader import _correct_schema, _instructions


def test_inactive_proposal_does_not_make_its_patch_fields_the_current_request():
    from dataclasses import replace

    v = scene("请统计一共有几支笔")
    question = replace(v, memory_json=json.dumps({"goal_state": "waiting_user"}))
    plan = replace(v, memory_json=json.dumps({"goal_state": "planned_only"}))
    expected, offered = _instructions(question), _instructions(plan)
    assert {"editable", "fields", "plan_status"}.isdisjoint(offered)
    assert offered["when_revising"]["editable"] == expected["editable"]
    assert offered["when_revising"]["fields"] == expected["fields"]
    assert "when_revising" not in expected
    assert "new_task" in offered["scope"]
    assert wire(plan) == wire(question)


def test_unmentioned_distance_basis_is_not_offered_for_a_destination_revision():
    assert "basis" not in _instructions(scene("改到另一侧"))["fields"]
    assert (
        "center_to_center"
        in _instructions(scene("按中心到中心计算"))["fields"]["basis"]
    )


@pytest.mark.parametrize("length", ["", "五厘米", "0.1 m", "two hundred millimetres"])
def test_model_can_only_cite_present_lengths(length):
    v = scene("改到另一边 " + length)
    options = _instructions(v)
    assert ("distance" in options["editable"]["p1"]["destination"]) == bool(length)
    schema = wire(v)

    def response(value):
        return dict(
            intent="update",
            steps=[
                dict(
                    id="p1", quote=v.current, edit=dict(destination={"distance": value})
                ),
                dict(id="p2"),
            ],
        )

    with pytest.raises(ValueError, match="context_schema_invalid"):
        validate(response("10cm"), schema)
    if length:
        validate(response(length), schema)
        assert length in options["fields"]["distance"]


def test_multiple_literals_are_not_bound_by_the_schema():
    v = scene("前者用八厘米，后者用 12 mm")
    schema = wire(v)
    for i in ("p1", "p2"):
        for length in ("八厘米", "12 mm"):
            validate(
                dict(
                    intent="update",
                    steps=[
                        dict(
                            id=i,
                            quote=v.current,
                            edit=dict(destination=dict(distance=length)),
                        )
                    ],
                ),
                schema,
            )


@pytest.mark.parametrize(
    "message,counts",
    [
        ("方向改到前面", ()),
        ("都放进去", ("all",)),
        ("只选两个苹果", (2,)),
        ("Both of them", (2,)),
    ],
)
def test_no_unmentioned_count(message, counts):
    v = scene(message)
    for n in (1, 2, 3, "all"):
        plan = dict(
            intent="update",
            steps=[dict(id="p1", quote=message, edit=dict(source=dict(count=n)))],
        )
        if n in counts:
            validate(plan, wire(v))
        else:
            with pytest.raises(ValueError, match="context_schema_invalid"):
                validate(plan, wire(v))


@pytest.mark.parametrize("conflict", ["p1", "p2"])
@pytest.mark.parametrize("failure", ["context_reused_removal", "context_empty_edit"])
def test_repair_removal_offers_both_choices_without_modifying_output(conflict, failure):
    v = scene("只保留另一项")
    schema = wire(v)
    kept = [dict(id=k) for k in ("p1", "p2")]
    removed = [dict(id=conflict, quote=v.current)]
    invalid = dict(intent="update", steps=kept, removed=removed)
    before = json.dumps(invalid)
    _correct_schema(schema, v, failure + ":" + conflict, invalid)
    assert json.dumps(invalid) == before
    with pytest.raises(ValueError, match="context_schema_invalid"):
        validate(invalid, schema)
    for accepted in (
        dict(intent="update", steps=kept),
        dict(
            intent="update",
            steps=[s for s in kept if s["id"] != conflict],
            removed=removed,
        ),
        dict(intent="clarify", question="Which one?"),
    ):
        validate(accepted, schema)
    with pytest.raises(ValueError, match="context_schema_invalid"):
        validate(dict(intent="update", steps=kept, removed=removed, other=True), schema)


@pytest.mark.parametrize(
    "reason", ["context_reference_polarity", "context_reference_in_instruction"]
)
def test_technical_retry_rejects_a_single_positive_reference_on_exclusion(reason):
    from dataclasses import replace

    v = scene("把另一个挪到前面")
    v = replace(v, pointers={"r1": v.pointers["r1"]})

    def use(role):
        return dict(
            intent="follow_up",
            steps=[dict(id="n1", quote=v.current, refs={role: "r1"})],
        )

    schema = wire(v)
    _correct_schema(schema, v, reason, use("target"))
    validate(use("exclude"), schema)
    validate(dict(intent="clarify", question="Which object?"), schema)
    for role in ("source", "target", "members"):
        with pytest.raises(ValueError, match="context_schema_invalid"):
            validate(use(role), schema)


def test_explicit_empty_withdrawals_has_the_same_semantics_as_omission():
    from robot_agent_brain.context_v3.manifest.diff import decode

    v = scene("Reverse the sequence.")
    rows = dict(intent="update", steps=[dict(id="p2"), dict(id="p1")], quote=v.current)
    assert decode(rows, v) == decode(dict(**rows, removed=[]), v)


@pytest.mark.parametrize("intent", ["new_task", "follow_up"])
def test_incomplete_single_row_repair_offers_a_full_quote_or_a_split(intent):
    v = scene("Paint the bowl white. Move it left.")
    s = wire(v)
    wrong = dict(intent=intent, steps=[dict(id="n1", quote="Move it left.")])
    _correct_schema(s, v, "context_source_incomplete", wrong)
    with pytest.raises(ValueError, match="context_schema_invalid"):
        validate(wrong, s)
    validate(dict(intent=intent, steps=[dict(id="n1", quote=v.current)]), s)
    validate(
        dict(
            intent=intent,
            steps=[
                dict(id="n1", quote="Paint the bowl white."),
                dict(id="n2", quote="Move it left.", refs={"target": "n1.target"}),
            ],
        ),
        s,
    )


@pytest.mark.parametrize(
    "prefix,action", [("改口，", "把碗移到左边"), ("Once done, ", "turn it off")]
)
def test_only_the_broken_citation_is_reported_on_a_repair(prefix, action):
    from test_fusion_router import provider

    from robot_agent_brain.context_v3.manifest.reader import read

    v = scene(prefix + action)
    keep = [{"id": "p1"}, {"id": "p2"}]

    def answer(text):
        return dict(
            intent="update",
            steps=[*keep, dict(id="n1", quote=text, instruction=action)],
        )

    p, calls = provider(answer(action), answer(v.current))
    got = read(p, v)
    assert len(calls) == 2
    first, second = (json.loads(x["messages"][-1]["content"]) for x in calls)
    assert "correction" not in first
    assert json.dumps(prefix, ensure_ascii=False) in second.pop("correction")
    assert first == second
    assert got.model_dump()["steps"] == answer(v.current)["steps"]


def test_citation_repair_must_keep_real_missing_goals_and_never_rewrite_them():
    from test_fusion_router import provider
    from test_manifest_sequence import page

    from robot_agent_brain.context_v3.manifest.reader import read

    a, b = "换成绿色", "把杯子往右移动"
    v = scene(a + "，" + b)
    p, calls = provider(page(b), page(a, b))
    assert [s.quote for s in read(p, v).steps] == [a, b]
    assert len(calls) == 2
    p, calls = provider(page(b), page(b))
    with pytest.raises(ValueError, match="context_"):
        read(p, v)
    assert len(calls) == 2


@pytest.mark.parametrize("invalid", ["n3.focus", "n2.focus"])
def test_link_retry_does_not_erase_the_second_leg_of_a_real_dependency(invalid):
    from test_fusion_router import provider

    from robot_agent_brain.context_v3.manifest.reader import read

    clauses = ["打开柜子", "拿起量杯", "把它放进去"]
    v = scene("，".join(clauses))

    def graph(landmark):
        rows = [dict(id=f"n{i}", quote=t) for i, t in enumerate(clauses, 1)]
        rows[-1]["refs"] = {"source": "n2.focus", "destination": landmark}
        return dict(intent="new_task", steps=rows)

    p, calls = provider(graph(invalid), graph("n1.target"))
    assert read(p, v).steps[-1].refs == {
        "source": "n2.focus",
        "destination": "n1.target",
    }
    assert len(calls) == 2
    initial, repair = (json.loads(x["messages"][-1]["content"]) for x in calls)
    assert "只有一处代词" in repair.pop("correction")
    assert initial == repair
    p, calls = provider(graph(invalid), graph(invalid))
    with pytest.raises(
        ValueError, match="context_(forward_reference|reference_role_conflict)"
    ):
        read(p, v)
    assert len(calls) == 2


def test_no_unhashable_value_crash_on_repair():
    v = scene("第一次")
    _correct_schema(
        wire(v),
        v,
        "context_reference_role_conflict",
        {"steps": [{"refs": {"source": []}}]},
    )
