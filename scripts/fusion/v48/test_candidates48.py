"""No model, editor process, persistent session or hardware required."""

import json
from dataclasses import replace
from types import SimpleNamespace as NS

import pytest
from candidates48 import offer
from geometry_r3 import use_ledger
from roles_r3 import ColorClaim, Ledger

from robot_agent_brain.context_v3 import manifest_safety as safety
from robot_agent_brain.context_v3.contracts import Pending, RoleSet, StepOrigin
from robot_agent_brain.context_v3.manifest import diff, entry
from robot_agent_brain.context_v3.manifest.state import ManifestState
from robot_agent_brain.context_v3.manifest.view import View
from robot_agent_brain.context_v3.projection import present
from robot_agent_brain.contracts.scene import SceneConfig
from robot_agent_brain.contracts.turn import BrainTurn
from robot_agent_brain.grounding.scene_grounder import SceneGrounder
from robot_agent_brain.web.protocol import digest


def fixture(text, *, tie=False, same=False, operation="remove"):
    ids = [930, 104]
    colors = ["#00FF00", "#00FF00" if same else "#A52A2A"]
    scene = SceneConfig(
        scene_schema_version=1,
        scene_version=7,
        scene_id=42,
        objects=[
            {
                "object_id_in_scene": n,
                "object_name_in_scene": "pin",
                "components": [
                    {
                        "component_type": "Transform",
                        "properties": {"position": [0 if tie else i * 0.3, 0, 0]},
                    },
                    {
                        "component_type": "MeshRenderer",
                        "properties": {"forceOverrideColor": colors[i]},
                    },
                ],
            }
            for i, n in enumerate(ids)
        ],
    )
    pipe = NS(
        assets=None, asset_catalog=NS(revision="r", models=[]), grounder=SceneGrounder()
    )
    session = NS(scene=scene, pipeline=pipe)
    paint = operation == "update_properties"
    instruction = "把别针改成黄色" if paint else "删除别针"
    turn = BrainTurn(
        status="accepted",
        turn_kind="scene_edit",
        instruction=instruction,
        scene_edit={
            "entities": [
                {"entity_id": "pin", "category": "object", "semantic_name": "pin"}
            ],
            "operations": [
                {
                    "operation": operation,
                    "target": "pin",
                    "properties": {"color": "yellow"} if paint else {},
                }
            ],
        },
    )
    p = Pending(
        key="step",
        route="scene_edit",
        instruction=instruction,
        unresolved="target",
        canonical=turn.model_dump(mode="json"),
        scene_digest=digest(scene),
        catalog_revision="r",
        origin=StepOrigin(
            goal_id="g",
            turn="past",
            quote=instruction,
            span=(0, len(instruction)),
            groups={
                "target": RoleSet(mode="one", requested_count=1, candidate_ids=ids)
            },
        ),
    )
    state = ManifestState(owner="owner", state="waiting_user", goal_id="g", revision=1)
    memory = {"pending": [{"id": "p1", "select": "target", "roles": {"target": "r1"}}]}
    view = View(
        text,
        "owner",
        "now",
        "stamp",
        json.dumps(memory),
        state,
        {"p1": p},
        {"r1": present(session, "owner", ids)},
        {},
        frozenset({"r1"}),
    )
    return view, session


def select(member):
    return {"intent": "choose_candidate", "member": member}


@pytest.mark.parametrize(
    ("answer", "member", "expected"),
    [
        ("最右侧那一个", "c2", {"selection": "rightmost"}),
        ("选左手边那只。", "c1", {"selection": "leftmost"}),
        ("棕的那颗。", "c2", {"color": "棕"}),
        ("靠左的绿色那个", "c1", {"color": "绿色", "selection": "leftmost"}),
        (
            "The brown one on the right.",
            "c2",
            {"color": "brown", "selection": "rightmost"},
        ),
    ],
)
def test_private_handle_compiles_as_original_edit(answer, member, expected):
    view, session = fixture(answer)
    choice = offer(view, session)
    assert choice is not None
    assert not any(str(n) in json.dumps(choice.payload) for n in (104, 930))
    original = safety.evidence(answer)
    raw = choice.decode(select(member))
    assert choice.selected_id == (930 if member == "c1" else 104)
    assert raw == {
        "intent": "update",
        "steps": [{"id": "p1", "quote": answer, "edit": {"target": expected}}],
    }
    with choice.permissions():
        run = entry.Run(view, decision=diff.decode(raw, view))
        entry.compile_run(session, run, provider=None)
        assert run.program.actions[0].grants["target"] == view.pointers["r1"]
        assert run.permissions["step"].quote == answer
    assert safety.evidence(answer) == original
    assert not view.by_alias["p1"].grants


def test_ledger_uses_pre_edit_restriction_and_preserves_paint():
    answer = "绿色的那一个。"
    view, session = fixture(answer, operation="update_properties")
    choice = offer(view, session)
    ledger = Ledger(answer, NS(extract=lambda _: []), {})
    with use_ledger(ledger):
        raw = choice.decode(select("c1"))
        with choice.permissions():
            run = entry.Run(view, decision=diff.decode(raw, view))
            entry.compile_run(session, run, provider=None)
        assert ledger.color_claims == (ColorClaim("target", "pin", "绿色"),)
        assert ledger.attributed_operation == "update_properties"
        edit = run.program.actions[0].canonical["scene_edit"]
        assert edit["operations"][0]["properties"]["color"] == "yellow"
        assert edit["entities"][0]["color"] == "green"


@pytest.mark.parametrize(
    "text",
    [
        "棕色的",
        "the green one on the right",
        "请用左手抓起绿色的",
        "不要选左边那个",
        "左边和右边",
        "绿色那两个",
        "都选绿色的",
        "改成绿色",
        "不选绿色",
        "the one",
        "直接删除左侧的那个",
    ],
)
def test_wrong_member_missing_proof_or_other_intent(text):
    view, session = fixture(text)
    choice = offer(view, session)
    with pytest.raises(ValueError):
        choice.decode(select("c1"))
    assert choice.selected_id is None


def test_closed_contract_unchanged_scope_and_expiration():
    view, session = fixture("左侧那个")
    choice = offer(view, session)
    for raw in (select("r1"), select(930), select("c3"), dict(select("c1"), id=930)):
        with pytest.raises(ValueError):
            choice.decode(raw)
    for invalid in (
        replace(view, owner="alien"),
        replace(view, fresh=True),
        replace(view, blocked="busy"),
        replace(view, candidates=frozenset()),
        replace(view, by_alias={**view.by_alias, "p2": view.pending[0]}),
    ):
        assert offer(invalid, session) is None
    session.scene.scene_version += 1
    assert offer(view, session) is None
    with pytest.raises(ValueError, match="stale"):
        choice.decode(select("c1"))


@pytest.mark.parametrize(
    "field,value",
    [
        ("canonical", None),
        ("unresolved", "reference"),
        ("route", "robot_task"),
        ("catalog_revision", "other"),
    ],
)
def test_no_synthetic_pool(field, value):
    view, session = fixture("绿色的")
    setattr(view.pending[0], field, value)
    assert offer(view, session) is None


def test_no_id_order_tiebreaker():
    for t, kw in (("左侧那个", {"tie": True}), ("绿色的", {"same": True})):
        view, session = fixture(t, **kw)
        with pytest.raises(ValueError):
            offer(view, session).decode(select("c1"))
