"""Role independence, image provenance and control boundaries for review-only files."""

import json
import os
from copy import copy
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from PIL import Image

if not all(os.environ.get(k) for k in ("R", "Q", "T")):
    pytest.skip("isolated v45 run only", allow_module_level=True)

from shared45 import digest, read
from stanza_slots import Abstain

from grounding.replay import ROOT, data, frame_for
from grounding.review.points import point
from grounding.review.runner import PointReview, assemble
from grounding.review.slots import ReviewSlots

TRAY = {
    "id": 9,
    "entity_id": 110,
    "kind": "tray",
    "label": "托盘",
    "bbox_2d": [400, 400, 800, 800],
}
FRUIT = {
    "id": 26,
    "entity_id": 201,
    "kind": "apple",
    "color": "red",
    "label": "苹果",
    "bbox_2d": [60, 40, 240, 250],
}
TEXT = "把苹果放到托盘里"


@pytest.fixture(scope="module")
def parser():
    return ReviewSlots()


def reply(value):
    def call(_):
        return {"choices": [{"message": {"content": json.dumps(value)}}]}

    return call


def disabled(*a):
    pytest.fail("ordinary relation should not need a second visual call")


def prepare(
    parser,
    items,
    text=TEXT,
    task="PickAndPlace",
    arms=1,
    request=False,
    service=disabled,
):
    tool = copy(parser).configure(True)
    proposal = tool.fill(task, text, items, arms)
    assert proposal.get("status") != "fallback", proposal
    entry, timing = assemble(
        task,
        text,
        proposal,
        tool.trace,
        {"objects": items},
        Image.new("RGB", (641, 481)),
        service,
        estimate_missing=request,
    )
    assert entry["skill_name"] == task
    return entry, timing


@pytest.mark.parametrize("items", [[TRAY], [FRUIT], [], [TRAY, FRUIT]])
def test_role_independence(parser, items):
    entry, log = prepare(parser, items)
    assert not log["requested"]
    for key, obj in [("PickUp", FRUIT), ("PlaceOn", TRAY)]:
        part = entry["parameters"][key]
        assert part["target_semantics"]["name"] == obj["label"]
        if obj in items:
            assert not part["needs_localization"]
            assert part["target"] == obj["id"] and part["entity_id"] == obj["entity_id"]
            assert part["target_2d"]["source"] == "detected_center"
        else:
            assert part["target"] is part["entity_id"] is part["target_2d"] is None
            assert part["needs_localization"] and part["binding_status"] == "unresolved"
    dest = entry["parameters"]["PlaceOn"]
    assert dest["relation"] == "inside" and dest["placement_2d"] is None


@pytest.mark.parametrize(
    "text",
    [
        "用右手把左边的红色香蕉放到蓝色水杯右边",
        "With the right hand put the leftmost red banana to the right of the blue cup.",
    ],
)
def test_modifiers_are_role_specific(parser, text):
    entry, _ = prepare(parser, [], text, arms=2)
    assert entry["arm"] == "arm2"
    source = entry["parameters"]["PickUp"]["target_semantics"]
    dst = entry["parameters"]["PlaceOn"]
    assert source["color"] == "red" and source["selection"] == "left"
    assert dst["relation"] == "right" and dst["target_semantics"]["color"] == "blue"


def test_keep_same_named_ambiguity_unbound(parser):
    items = [
        TRAY,
        FRUIT,
        dict(FRUIT, id=99, entity_id=47, bbox_2d=[500, 500, 810, 810]),
    ]
    entry, _ = prepare(parser, items, request=True)
    src = entry["parameters"]["PickUp"]
    assert src["reason"] == "ambiguous_instance" and src["target"] is None


def test_keep_missing_color_and_no_fabricated_id(parser):
    entry, _ = prepare(parser, [TRAY, FRUIT], "把绿色苹果放进托盘里")
    p = entry["parameters"]["PickUp"]
    assert not p["target"] and p["target_semantics"]["color"] == "green"


def test_single_point_does_not_confirm_identity(parser):
    entry, log = prepare(
        parser, [TRAY], request=True, service=reply({"source_xy": [0, 1000]})
    )
    src = entry["parameters"]["PickUp"]
    assert log["requested"] == ["source_xy"]
    assert src["needs_localization"] and src["target"] is src["entity_id"] is None
    assert src["binding_status"] == "estimated"
    assert src["target_2d"]["pixel_xy"] == [0, 480]


def test_missing_roles_share_one_call_and_spot_is_distinct(parser):
    seen = []

    def call(b):
        seen.append(b)
        return reply(
            {"source_xy": None, "reference_xy": [200, 500], "placement_xy": [223, 485]}
        )(b)

    entry, _ = prepare(parser, [], "把苹果放在托盘的右上角", request=True, service=call)
    assert len(seen) == 1
    dest = entry["parameters"]["PlaceOn"]
    assert dest["target_2d"]["point_xy"] == [200, 500] and dest["target"] is None
    assert dest["placement_2d"]["point_xy"] == [223, 485]
    assert dest["placement_description"] == "把苹果放在托盘的右上角"
    assert entry["parameters"]["PickUp"]["binding_status"] == "unresolved"


@pytest.mark.parametrize(
    "xy",
    [
        [True, 2],
        [0, -2],
        [0, 1001],
        [5, float("nan")],
        [2],
        "point",
        None,
        [float("inf"), 2],
    ],
)
def test_bad_coordinates_are_not_hints(xy):
    assert point(xy, (100, 60), "vlm_estimate") is None


def test_estimation_timeout_and_bad_output_keep_semantics(parser):
    def timeout(*_):
        raise TimeoutError()

    for handler in (
        timeout,
        reply({"source_xy": [10, 2000]}),
        reply({"source_xy": None}),
        reply({"target": 777}),
    ):
        entry, _ = prepare(parser, [TRAY], request=True, service=handler)
        src = entry["parameters"]["PickUp"]
        assert src["target_2d"] is src["target"] is None
        assert src["target_semantics"]["name"] == "苹果"
        assert entry["parameters"]["PlaceOn"]["target"] == 9


def test_known_closed_target_does_not_bypass_planning(parser):
    with pytest.raises(Abstain, match="mechanism_prerequisite"):
        prepare(parser, [dict(TRAY, open_state="closed")])


@pytest.mark.parametrize(
    "text",
    [
        "不要把苹果放到托盘里",
        "把苹果和香蕉放到托盘里",
        "把两个苹果放到托盘里",
        "把苹果放到托盘里，然后拿起杯子",
    ],
)
def test_cannot_relax_task_logic(parser, text):
    out = copy(parser).configure(True).fill("PickAndPlace", text, [TRAY], 1)
    assert out.get("status") == "fallback", out


@pytest.mark.parametrize(
    ("skill", "phrase"),
    [("Open", "拉开第二层抽屉"), ("Close", "关上第二层抽屉"), ("PickUp", "拿起剪刀")],
)
def test_missing_single_operand(parser, skill, phrase):
    entry, _ = prepare(parser, [], phrase, task=skill)
    op = entry["parameters"]
    assert op["target"] is None and op["needs_localization"]
    if skill != "PickUp":
        assert op["target_semantics"]["layer"] == 2


def test_no_truth_override():
    with pytest.raises(ValueError, match="requires_camera_session"):
        PointReview("test", "sim_truth")


@pytest.mark.parametrize("mode", ["real", "sim_vision"])
def test_confirmed_state_provenance_replays_and_stale_frames(mode, parser, monkeypatch):
    if os.environ.get("TRANSFER_ENDPOINT") != "8150":
        pytest.skip("run with the isolated embedding model")
    sample = frame_for(data("eval")[114], mode, "eval")
    calls = []

    def hint(body):
        calls.append(body)
        return reply({"source_xy": [10, 180]})(body)

    monkeypatch.setattr(PointReview, "_load_slots", lambda self: copy(parser))
    with TemporaryDirectory(dir=ROOT / "runtime") as folder:
        pic = Path(folder) / "frame.jpg"
        pic.write_bytes(Path(sample["path"]).read_bytes())

        def open_session():
            return PointReview(
                "instance",
                mode,
                1,
                root=folder,
                recognize=lambda *_: [TRAY, dict(FRUIT, bbox_2d=[0, 0, 0, 0])],
                point_call=hint,
            )

        with open_session() as cli:
            assert cli.turn(TEXT, "first")["reason"] == "need_first_image"
            f = cli.observe(pic, 1, "test")
            assert len(f["objects"]) == 1
            assert cli.turn(TEXT, "second")["reason"] == "hands_not_confirmed_empty"
            cli.graph.feedback(
                "receipt", f["observation_id"], "success", hands={"arm1": "empty"}
            )
            before = cli.graph.snapshot()
            assert (
                cli.turn(TEXT, "pending", pending=True)["reason"] == "context_required"
            )
            with pytest.raises(TypeError):
                cli.turn(TEXT, "truth", obs={"objects": [FRUIT]})
            res = cli.turn(TEXT, "work", estimate_missing=True)
            assert not res["dispatchable"] and not res["executed"]
            assert res["requires_control_review"] and res["status"] == "review_required"
            assert cli.graph.snapshot() == before
            assert (
                read(cli.dir / "reviews" / digest("work") / "task.review.json") == res
            )
            assert not list(cli.dir.rglob("commands*.json"))
        with open_session() as restored:
            assert restored.turn(TEXT, "work", estimate_missing=True) == res
            assert len(calls) == 1
            with pytest.raises(ValueError, match="request_id_conflict"):
                restored.turn(TEXT, "work")
            pic.write_bytes(b"expired")
            assert restored.turn(TEXT, "expired")["reason"] == "stale_rgb"
            assert len(calls) == 1


def test_matched_unboxed_name_gets_hint_and_keeps_sibling(parser):
    from grounding.review.inventory import separate

    rows, names = separate([TRAY, dict(FRUIT, bbox_2d=None)])
    assert rows == [TRAY] and "苹果" in names
    engine = copy(parser).configure(True)
    args = engine.fill("PickAndPlace", TEXT, rows, 1)
    engine.trace["unboxed_terms"] = names
    cmd, info = assemble(
        "PickAndPlace",
        TEXT,
        args,
        engine.trace,
        {"objects": rows},
        Image.new("RGB", (100, 200)),
        reply({"source_xy": [320, 150]}),
    )
    assert info["requested"] == ["source_xy"]
    pickup = cmd["parameters"]["PickUp"]
    assert pickup["binding_status"] == "estimated" and pickup["reason"] == "missing_box"
    assert pickup["target"] is None and pickup["target_2d"]["point_xy"] == [320, 150]
    assert cmd["parameters"]["PlaceOn"]["target"] == 9


def test_bad_detector_row_cannot_drop_its_peer_or_cross_frames(tmp_path):
    from shared45 import save

    from grounding.review.inventory import last_inventory, separate

    raw = {
        "objects": [
            {
                "label": "盒",
                "kind": "box",
                "color": "blue",
                "aliases": [],
                "bbox_2d": [20, 50, 70, 350],
            },
            {
                "label": "卷尺",
                "kind": "tape measure",
                "color": "brown",
                "aliases": [],
                "bbox_2d": [10, 60, 10, 60],
            },
        ]
    }
    save(
        tmp_path / "call-1.json",
        {
            "response": {
                "model": "v45-27b",
                "choices": [
                    {"message": {"content": json.dumps(raw)}, "finish_reason": "stop"}
                ],
            }
        },
    )
    save(tmp_path / "request.json", {"image_sha256": "frame-a"})
    seen, weak = separate(last_inventory(tmp_path, "frame-a"))
    assert len(seen) == 1 and seen[0]["kind"] == "box" and "卷尺" in weak
    with pytest.raises(ValueError, match="foreign_inventory"):
        last_inventory(tmp_path, "frame-b")


def test_review_schema_rejects_unsafe_combinations(parser):
    from jsonschema import ValidationError

    from grounding.review.contract import CHECK

    entry, _ = prepare(parser, [TRAY])
    task = {
        "schema_version": "visual_task_review/1",
        "request_id": "1",
        "runtime_mode": "real",
        "dispatchable": False,
        "executed": False,
        "requires_control_review": True,
        "task_description": TEXT,
        "status": "review_required",
        "fingerprint": "f" * 64,
        "commands": [entry],
        "observation": {
            "observation_id": "obs",
            "version": 1,
            "camera_id": 5,
            "image_sha256": "a" * 64,
            "image_size": [641, 481],
            "path": "example.jpg",
        },
    }
    CHECK.validate(task)
    for patch in (
        {"dispatchable": True},
        {"executed": True},
        {"requires_control_review": False},
        {"runtime_mode": "sim_truth"},
    ):
        with pytest.raises(ValidationError):
            CHECK.validate(task | patch)
    for patch in (
        {"target": 9},
        {"target_semantics": {}},
        {"binding_status": "estimated"},
        {"needs_localization": False},
    ):
        original = entry["parameters"]["PickUp"]
        entry["parameters"]["PickUp"] = original | patch
        with pytest.raises(ValidationError):
            CHECK.validate(task)
        entry["parameters"]["PickUp"] = original


def test_nominal_head_is_not_a_spatial_suffix():
    from stanza_slots import Token

    from grounding.review.slots import mentions

    text = "放到面罩右边"
    toks = [
        Token(2, 3, "面", 2, "NOUN", "obj", 1, "面"),
        Token(3, 4, "罩", 3, "PART", "obl", 2, "罩"),
    ]
    assert [n.key for n in mentions(text, toks, {})] == ["面罩"]


def test_compound_cannot_promote_a_direction_fragment():
    from stanza_slots import Token

    from grounding.review.slots import mentions

    text = "最左侧的玩具"
    toks = [
        Token(0, 2, "最左", 1, "ADJ", "compound", 2, "最左"),
        Token(2, 3, "侧", 2, "PART", "nmod", 3, "侧"),
        Token(4, 6, "玩具", 3, "NOUN", "obj", 4, "玩具"),
    ]
    assert [n.key for n in mentions(text, toks, {})] == ["玩具"]


@pytest.mark.parametrize("gap", [" ", "  ", "\t"])
def test_separated_directional_suffix_is_not_an_object(gap):
    from stanza_slots import Token

    from grounding.review.slots import mentions

    phrase = "left" + gap + "side of the mug"
    i = phrase.index("side")
    names = mentions(
        phrase, [Token(i, i + 4, "side", 2, "NOUN", "obl", 1, "side")], {"mug": {}}
    )
    assert [w.key for w in names] == ["mug"]
