"""Independent examples for R4. All handoff files are inert."""

import json
import os
from pathlib import Path

import pytest
from PIL import Image

if not all(os.environ.get(x) for x in ("R", "T", "Q")):
    pytest.skip("requires an isolated v45 run", allow_module_level=True)

from jsonschema import Draft202012Validator
from shared45 import digest, read

from grounding.fast.policy import decide
from grounding.fast.runner import recommend
from grounding.fast.slots import CameraSlots
from grounding.review.contract import role
from grounding.review.runner import assemble


@pytest.fixture(scope="module")
def engine():
    return CameraSlots().configure(True, {"objects": []})


def data(i=3, kind="spoon", name="勺子", x=200):
    return dict(
        id=i,
        entity_id=i + 90,
        kind=kind,
        label=name,
        bbox_2d=[x - 50, 250, x + 50, 400],
    )


@pytest.mark.parametrize(
    "text,rel,sel",
    [
        ("把左侧那只杯子放到另一只后面", "behind", "left"),
        ("把右边的球放到另一颗球左侧", "left", "right"),
        ("Place the book on the left behind the other book.", "behind", "left"),
        ("Put the right spoon to the left of the other one.", "left", "right"),
        ("把左边那根铅笔摆在另一根铅笔前面", "front", "left"),
    ],
)
def test_peer_without_id(engine, text, rel, sel):
    result = engine.fill("PickAndPlace", text, [], 2)
    assert result.get("r") == rel, result
    assert result["s"] is result["d"] is None
    a, b = engine.trace["operands"].values()
    assert a["name"] == b["name"] and a["selection"] == sel
    assert b.get("selection") is None and b["different_from"] == "source"
    Draft202012Validator(role(True)["properties"]["target_semantics"]).validate(b)


def test_peer_single_candidate(engine):
    single = [data()]
    text = "Put the left spoon behind the other spoon."
    args = engine.fill("PickAndPlace", text, single, 2)
    assert args["s"] == 3 and args["d"] is None
    assert engine.trace["operands"]["d"]["different_from"] == "source"
    cmd, info = assemble(
        "PickAndPlace",
        text,
        args,
        engine.trace,
        {"objects": single},
        Image.new("RGB", (40, 40)),
        None,
    )
    assert cmd["parameters"]["PlaceOn"]["target"] is None
    assert cmd["parameters"]["PlaceOn"]["needs_localization"] is True
    assert info["requested"] == []


def test_two_or_three_peers(engine):
    items = [data(), data(6, x=500)]
    text = "把右侧勺子放在另一只勺子前面"
    a = engine.fill("PickAndPlace", text, items, 2)
    assert (a["s"], a["d"]) == (6, 3)
    a = engine.fill("PickAndPlace", text, items + [data(9, x=750)], 2)
    assert a.get("d") is None


@pytest.mark.parametrize("text", ["麻烦把勺子放进盒子里", "麻烦把钥匙放在纸张后面"])
def test_patient_not_nsubj(engine, text):
    p = engine.fill("PickAndPlace", text, [], 1)
    assert not p.get("reason"), p
    assert "麻烦" not in str(engine.trace["operands"])


@pytest.mark.parametrize(
    "text",
    [
        "Put the forks to the left of the knife.",
        "Place the spoons in the case.",
        "Put the other one next to the spoon.",
        "把它放到另一个的左边",
        "把书和铅笔放到盒子里",
        "把小球放在另一颗旁边再把它拿起来",
        "把右边的球放到另一个瓶子左侧",
        "Put the toy behind the other one then remove the book.",
        "不要把书放在纸后面",
        "把那两支铅笔放到桌子上",
    ],
)
def test_unsafe_semantic_fallback(engine, text):
    assert engine.fill("PickAndPlace", text, [], 2).get("status") == "fallback"


def test_domain_veto_once():
    raw = dict(
        task="PickAndPlace",
        domain="robot_task",
        raw_task="PickAndPlace",
        margin=0.8,
        domain_margin=0.9,
    )
    for text in (
        "Stack the coaster on the notebook.",
        "Set the tray next to the sink.",
    ):
        assert decide(raw, text, False)["authorized"] == "PickAndPlace"
    for text in ("不要把玩偶放进袋子", "把袋子放到抽屉里吗？"):
        assert decide(raw, text, False)["authorized"] == "standard"
    assert (
        decide(
            dict(raw, task="standard", domain="scene_edit"),
            "Set the tray beside the sink.",
            False,
        )["authorized"]
        == "standard"
    )


def frame(tmp_path):
    img = tmp_path / "view.png"
    Image.new("RGB", (120, 90)).save(img)
    obs = dict(
        path=str(img),
        objects=[data(), data(4, x=650), data(7, x=480)],
        observation_id="s:17",
        image_sha256=digest(img.read_bytes()),
    )
    compiled = dict(
        observation_id="s:17", parameters={"s": 3, "d": 4, "r": "on"}, reference_id=7
    )
    return obs, compiled


@pytest.mark.parametrize("xy", [[200, 300], [1000, 1000], None, [3000, -4]])
def test_advisory_not_spatial_gate(tmp_path, xy):
    obs, compiled = frame(tmp_path)
    calls = []

    def mock(body):
        calls.append(body)
        return {"choices": [{"message": {"content": json.dumps({"placement_xy": xy})}}]}

    advice = recommend("Keep nearby", obs, compiled, tmp_path, mock)
    assert advice["target"] == 4 and advice["reference_id"] == 7 and len(calls) == 1
    assert advice["requires_control_review"] and advice["point_advisory"]
    if xy is None or xy[0] > 1000:
        assert advice["placement_2d"] is None and advice["needs_placement"]
    else:
        assert advice["placement_2d"]["point_xy"] == xy
    assert not read(tmp_path / "manifest.json")["dispatchable"]


def test_advice_timeout_and_provenance(tmp_path):
    obs, compiled = frame(tmp_path)

    def timeout(_):
        raise TimeoutError()

    a = recommend("Keep nearby", obs, compiled, tmp_path, timeout)
    assert a["needs_placement"] and a["placement_2d"] is None
    with pytest.raises(ValueError, match="preview_frame_mismatch"):
        recommend("test", dict(obs, observation_id="s:16"), compiled, tmp_path, timeout)
    with pytest.raises(ValueError, match="stale_image"):
        recommend("test", dict(obs, image_sha256="old"), compiled, tmp_path, timeout)
    with pytest.raises(ValueError, match="invalid_placement_binding"):
        recommend("test", obs, dict(compiled, reference_id=123), tmp_path, timeout)


@pytest.mark.parametrize("text", ["把文件放入柜子", "Place the spoon in the oven."])
def test_unknown_mechanism_is_not_an_ordinary_bin(engine, text):
    assert engine.fill("PickAndPlace", text, [], 2).get("status") == "fallback"


def test_unspecified_kind_with_state_is_also_checked(engine):
    items = [data(), dict(data(66, "safe", "保险箱", 800), open_state="closed")]
    assert (
        engine.fill("PickAndPlace", "把勺子放入保险箱", items, 2).get("status")
        == "fallback"
    )


@pytest.mark.parametrize(
    "text",
    [
        "将小球放进盒子，拿起画笔",
        "把尺子放到橡皮后面，拧动旋钮",
        "Take the paper, place the book behind the album.",
        "Put the tape in the case; lift the pencil.",
        "把螺丝放进盒中，把零件拿走",
    ],
)
def test_cannot_lose_a_predicate_even_if_an_object_is_missing(engine, text):
    proposal = engine.fill("PickAndPlace", text, [], 2)
    assert proposal.get("status") == "fallback", proposal


@pytest.mark.parametrize("state", ["open", "closed", "unknown", "invalid", "timeout"])
def test_access_is_independent_of_points(state, engine, tmp_path):
    from copy import copy

    from grounding.fast.runner import CameraReview
    from grounding.review.contract import check_file

    class Camera(CameraReview):
        def _load_slots(self):
            return copy(engine)

    initial = data()
    calls = []

    def call(body):
        calls.append(body)
        if state == "timeout":
            raise TimeoutError()
        return {
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "access_state": state,
                                "reference_xy": [500, 500] if state != "open" else None,
                            }
                        )
                    }
                }
            ]
        }

    image = tmp_path / "access.png"
    Image.new("RGB", (160, 120)).save(image)
    from tempfile import TemporaryDirectory

    from grounding.workspace import ROOT

    with TemporaryDirectory(dir=ROOT / "runtime") as base:
        with Camera(
            "unconfirmed-" + state,
            "sim_vision",
            root=Path(base),
            recognize=lambda path, local: [initial],
            point_call=call,
        ) as cli:
            cli.heads.probe = lambda text, visual: {
                "single": {"authorized": "PickAndPlace"}
            }
            view = cli.observe(image, 1, "desk")
            cli.graph.feedback(
                "initial", view["observation_id"], "success", hands={"arm1": "empty"}
            )
            before = cli.graph.snapshot()
            entry = cli.turn("Put the spoon inside the oven.", "trial")
            assert len(calls) == 1
            assert not entry["executed"] and not entry["dispatchable"]
            assert cli.graph.snapshot() == before
            actual = list(cli.dir.rglob("task.review.json"))
            assert bool(actual) == (state == "open")
            if actual:
                assert check_file(actual[0]) == entry
                place = entry["commands"][0]["parameters"]["PlaceOn"]
                assert place["target"] is None and place["needs_localization"]
                assert place["target_semantics"]["open_state"] == "open"
            else:
                assert entry["status"] == "fallback"
            assert not list(cli.dir.rglob("commands.json"))


@pytest.mark.parametrize(
    "text,task",
    [
        ("将抽屉合上把卷尺放在柜子上", "Close"),
        ("把门拉开将文件夹放进去", "Open"),
        ("把小球洗干净放在纸箱里", "PickAndPlace"),
        ("把钢笔包装好搁到书前面", "PickAndPlace"),
        ("碟子里没有东西的话把糖果放在上面", "PickAndPlace"),
        ("把相册拿走，把钥匙放到它旁边", "PickAndPlace"),
    ],
)
def test_coverage_even_if_routing_decides_direct(engine, text, task):
    result = engine.fill(task, text, [], 2)
    assert result.get("status") == "fallback", result


@pytest.mark.parametrize(
    "text,rel",
    [
        ("用左臂，把勺子放进盒子里", "inside"),
        ("把勺子拿起来放到叉子后方", "behind"),
        ("把勺子放到盒子中", "inside"),
    ],
)
def test_single_predicate_can_have_instrument_and_aspect(engine, text, rel):
    result = engine.fill("PickAndPlace", text, [], 2)
    assert result.get("r") == rel, result
