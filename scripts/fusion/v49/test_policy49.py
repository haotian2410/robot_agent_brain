"""Counterfactual choices, stale references and mutation limits. No LLM involved."""

from types import SimpleNamespace as NS
from unittest.mock import patch

import policy49 as p
import pytest
from geometry_r3 import use_ledger
from paths46 import digest, save
from receipts49 import Member, receipt
from roles_r3 import Ledger


class Vocabulary:
    revision = "snapshot"

    def extract(self, phrase):
        return []


def proposal(role="same_subject", other=False):
    m = Member("r5", 13 if other else 12, "cap", "catalog/7", other)
    ctx = NS(
        trace={"revisable_field": "color"},
        roles={role: m},
        hook=NS(engine=NS(names=Vocabulary())),
    )
    return ctx, m


def choose(text, role, op, value=None):
    ctx, member = proposal(role, role == "other_member")
    raw = {"intent": op, "role": role, "color": value}
    with use_ledger(Ledger(text, Vocabulary(), {})):
        wire = p.choose(ctx, NS(current=text), raw)
    assert ctx.expected_id == member.entity
    return wire["steps"][0]


def test_complement_is_negative_grant_and_preserves_the_whole_quote():
    text = "把剩下的那个删掉。"
    step = choose(text, "other_member", "remove_result")
    assert step["quote"] == text and step["refs"] == {"exclude": "r5"}
    assert choose("还是粉色好。", "same_subject", "color_result", "粉色")["refs"] == {
        "target": "r5"
    }


@pytest.mark.parametrize(
    "bad",
    [
        "不许删除它",
        "别删掉剩下的",
        "删除剩下的了吗？",
        "请拿起另一件",
        "Delete all remaining objects.",
        "Don't remove the other one.",
        "删除它。",
        "换成蓝色。",
    ],
)
def test_corrupt_selection_cannot_authorize_a_removal(bad):
    with pytest.raises(ValueError):
        choose(bad, "other_member", "remove_result")


@pytest.mark.parametrize(
    "bad",
    [
        "改成红色吗？",
        "请不要改成红色。",
        "取消。",
        "全部改成红色。",
        "改成红色或者蓝色。",
        "都删掉，再涂成红色。",
        "把它移动到红色物体旁。",
    ],
)
def test_corrupt_selection_cannot_authorize_a_paint(bad):
    with pytest.raises(ValueError):
        choose(bad, "same_subject", "color_result", "红色")


def test_color_revision_grant_is_field_instance_and_revision_scoped():
    ctx, m = proposal()
    part = NS(
        key="action", origin=NS(revision=3), route="scene_edit", instruction="Paint it."
    )
    grant = p.AttributeAuthority(
        "owner",
        "action",
        3,
        "red",
        "Paint it.",
        "scene_edit",
        "",
        "null",
        "#FF0000",
        12,
    )

    def turn(color="#FF0000", member=m, operation=p.COLOR):
        return p.materialize(
            ctx, part, p.Edit("same_subject", member, operation, color)
        )

    grant.verify("owner", part, turn(), None)
    for malformed in (
        turn("#00FF00"),
        turn(member=proposal(other=True)[1]),
        turn(operation=p.REMOVE),
    ):
        with pytest.raises(ValueError):
            grant.verify("owner", part, malformed, None)
    with pytest.raises(ValueError):
        grant.verify("wrong", part, turn(), None)
    part.origin.revision += 1
    with pytest.raises(ValueError):
        grant.verify("owner", part, turn(), None)


def test_last_committed_result_stops_at_a_newer_request(tmp_path):
    state = {"revision": 12, "scene": {"snapshot": 14}}
    save(tmp_path / "current.json", state)
    lab = NS(
        sid="s",
        current=tmp_path / "current.json",
        world=NS(world=lambda: state["scene"]),
    )
    r = {
        "session": "s",
        "request": "key",
        "published_revision": 12,
        "before": {},
        "after": state["scene"],
        "commits": 1,
        "result": {"outcome": "scene_updated", "executed": False},
    }
    pointer = tmp_path / "dialogue48.json"
    path = tmp_path / "requests" / digest("key") / "receipt.json"
    save(pointer, {"key": "key"})
    save(path, r)
    assert receipt(lab) == r
    for change in (
        {"session": "other"},
        {"request": "other"},
        {"published_revision": 11},
        {"after": {}},
        {"commits": 0},
        {"result": {"outcome": "plan_ready"}},
    ):
        save(path, {**r, **change})
        assert receipt(lab) is None
    save(path, r)
    save(pointer, {"key": "next"})
    assert receipt(lab) is None


def test_no_adoption_of_an_unseen_residual_member():
    with patch("receipts49.receipt") as read_receipt:
        view = NS(fresh=True)
        assert not p.project(None, view)
        read_receipt.assert_not_called()


@pytest.mark.parametrize(
    "text,role,op,paint",
    [
        ("删掉最右边的那个。", "same_subject", "remove_result", None),
        ("Delete the left one.", "same_subject", "remove_result", None),
        ("把它涂成黄色。", "other_member", "color_result", "黄色"),
        ("它是红色的。", "newly_created", "color_result", "红色"),
        ("它是紫色的。", "same_subject", "color_result", "紫色"),
        ("那个是棕色的。", "original_reference", "color_result", "棕色"),
        ("Make the closest one green.", "same_subject", "color_result", "green"),
        ("The other one is green.", "other_member", "color_result", "green"),
    ],
)
def test_unconsumed_selection_or_description_does_not_authorize_result(
    text, role, op, paint
):
    with pytest.raises(ValueError):
        choose(text, role, op, paint)


def test_incompatible_delta_never_offered():
    schema = {
        "anyOf": [p.old.variant(t) for t in ("new_task", "change_target", "clarify")]
    }
    ctx = NS(trace={"pending_edit": {"operation": "remove"}})
    assert p.revise_menu(schema, Ledger("把另一个标成灰色。", Vocabulary(), {}), ctx)
    assert schema["anyOf"] == [p.old.variant(t) for t in ("new_task", "clarify")]


def test_attribute_clause_cannot_authorize_current_motion():
    ledger = Ledger(
        "刚才移动的那个变成橙色",
        Vocabulary(),
        {"ud": {"tokens": [{"dep": "acl:relcl", "start": 2, "end": 4}]}},
    )
    assert not p.motion_conflict(ledger, "same_subject", "move_relative")
    assert p.motion_conflict(ledger, "other_member", "move_relative")
    assert p.motion_conflict(ledger, "same_subject", "add")
    assert p.motion_conflict(
        Ledger("移动后再删除它", Vocabulary(), {}), "same_subject", "move_relative"
    )


def test_asset_ids_are_scoped_to_the_namespace():
    from receipts49 import outside_family

    idx = NS(
        semantic_objects=lambda: [NS(object_id_in_scene=n) for n in (1, 7, 10)],
        metadata_type=lambda n: "robot" if n == 1 else "model",
        metadata_ref=lambda n: "shared",
    )
    assert not outside_family(idx, {"shared"}, {7, 10})
    assert outside_family(idx, {"shared"}, {7})


def test_scope_rejects_disagreement_instead_of_switching_the_subject():
    ctx = NS(roles={"same_subject": object(), "other_member": object()})

    def menu(text):
        return p.permitted_roles(ctx, Ledger(text, Vocabulary(), {}))

    assert menu("Make it indigo.") == ("same_subject",)
    assert menu("Make the remaining one indigo.") == ("other_member",)
    assert menu("把其它那件设成红色") == ("other_member",)
    assert menu("另一个先保留，把它改成蓝色。") == ()
    ctx.roles.pop("other_member")
    assert menu("Remove the other one.") == ()


def test_reject_unconsumed_colour_and_corner_filters():
    with pytest.raises(ValueError):
        choose("不是橙色。", "same_subject", "color_result", "橙色")
    with pytest.raises(ValueError):
        choose("请删除左上角那个。", "same_subject", "remove_result")


def test_new_selector_never_inherits_previous_colour_subject():
    ctx, _ = proposal()
    ctx.trace["scope_set"] = {"remaining": [13]}
    text = "那一件我要紫色。"
    ledger = Ledger(
        text, Vocabulary(), {"ud": {"tokens": [{"pos": "DET", "dep": "det"}]}}
    )
    with use_ledger(ledger), pytest.raises(ValueError):
        p.choose(
            ctx,
            NS(current=text),
            {"intent": "color_result", "role": "same_subject", "color": "紫色"},
        )


def test_protected_operand_is_not_lost_in_single_result_form():
    ctx = NS(trace={})

    def form(text):
        return p.result_form(ctx, Ledger(text, Vocabulary(), {}))

    assert form("Erase it.") == "remove_result"
    assert form("Erase that one, not the reference.") is None
    assert form("Do not erase the original.") is None
    assert form("先移动它，然后把它改成红色。") is None
    assert form("涂成紫色吧。") == "color_result"
