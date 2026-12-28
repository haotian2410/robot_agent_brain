"""Unit and metamorphic checks without forced generation or production endpoints.

Forcing an operation in these tests removes classifier uncertainty from the
parser and geometry tests. Normal classification is measured independently.
"""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from fastedit_r3 import FastEdit, EDIT_LABELS
from fastedit_r2 import Revised
from geometry_r3 import CURRENT, use_ledger, unchanged_except_position
from judge46 import Judge, objmap, value, ordered
from lock_r3 import checked, dataset, R3
from paths46 import read, digest
from roles_r3 import Ledger, Abstain
from route46 import gate_reason
from robot_agent_brain.web.protocol import validate_web_scene
from robot_agent_brain.scene.component_access import SceneIndex
from robot_agent_brain.errors import BrainError


@pytest.fixture(scope="module")
def rig():
    obj = Judge()
    engine = FastEdit(obj.lab.svc.app)
    try:
        yield engine, obj
    finally:
        engine.close()
        obj.close()


def decode(engine, text, op):
    log = {}
    _, tokens = engine.parse(text, log, forced=op)
    return Ledger(text, engine.names, log).slots(op, tokens)


def prepare(engine, before, text, op="move"):
    previous = deepcopy(before)
    log = {"lane": "edit"}
    _, tokens = engine.parse(text, log, forced=op)
    try:
        turn, fence, after = engine.edit(
            text, op, tokens, validate_web_scene(before), log
        )
    finally:
        assert before == previous and CURRENT.get() is None
    return turn, fence, after, log


def create(engine, j, extra=None):
    doc = deepcopy(j.template)
    for text in ["在桌子左边加一个蓝色茄子"] + (extra or []):
        _, _, doc, _ = prepare(engine, doc, text, "add")
    return doc


def center(j, doc, oid):
    sc = validate_web_scene(doc)
    return ordered(*j.bounds(sc, SceneIndex(sc), oid))


def test_heads_and_shared_robot():
    assert checked()
    assert FastEdit.parse is Revised.parse
    assert FastEdit.robot is Revised.robot
    assert FastEdit.scene_table is Revised.scene_table
    spec = read(R3 / "training/edit.json")
    assert digest((R3 / "training/edit.npz").read_bytes()) == spec["sha256"]
    assert set(EDIT_LABELS) == {
        "move",
        "add",
        "remove",
        "update_properties",
        "standard",
    }


@pytest.mark.parametrize("mode", ["sim_vision", "real", ""])
def test_sim_only(mode):
    with pytest.raises(ValueError):
        gate_reason(None, SimpleNamespace(runtime_mode=mode), None)


@pytest.mark.parametrize("mode", ["sim_truth", None])
def test_legacy_request_still_requires_synchronized_session(mode):
    assert (
        gate_reason(
            SimpleNamespace(sync_state="conflict"),
            SimpleNamespace(runtime_mode=mode),
            None,
        )
        == "unverified"
    )


@pytest.mark.parametrize(
    "name,n", [("spoken", 120), ("cautions", 30), ("transitions", 10), ("contrast", 19)]
)
def test_signed_holdouts(name, n):
    assert len(dataset(name)) == n


def test_ledger_is_request_local(rig):
    engine, _ = rig
    a, b = (
        Ledger("把西红柿挪到桌面上", engine.names, {}),
        Ledger("增加一个梨", engine.names, {}),
    )
    with use_ledger(a):
        assert CURRENT.get() is a
        assert a.nouns is a.nouns and a.metrics is a.metrics
        with pytest.raises(LookupError):
            with use_ledger(b):
                assert CURRENT.get() is b
                raise LookupError()
        assert CURRENT.get() is a
    assert CURRENT.get() is None


@pytest.mark.parametrize(
    "op,text",
    [
        ("move", "如果可以，先把梨移到桌子中间再删除它"),
        ("move", "别把梨挪到桌子右侧"),
        ("move", "你把梨移到桌子右边了吗？"),
        ("move", "把梨和西红柿挪到桌子右边"),
        ("move", "把另外一个梨挪到桌子右侧"),
        ("move", "把两个梨都移到桌子中间"),
        ("move", "我不想把梨移到桌面左边"),
        ("move", "把梨向右移2厘米向前移3厘米"),
        ("move", "把梨向左移-3厘米"),
        ("move", "把梨移到桌子的两边"),
        ("move", "让机械臂把梨移到桌子左边"),
        ("move", "把梨放到桌子右侧"),
        ("move", "把梨移到右边"),
        ("move", "把梨向右移0米"),
        ("move", "Move both pears to the center of the table."),
        ("move", "Don't move the pear behind the lemon."),
        ("move", "If the pear is blue, slide it to the left of the desk."),
        ("move", "Slide the red pear forward or backward by three centimeters."),
        ("move", "Move the other lemon to the front of the table."),
        ("remove", "千万别删这个梨。"),
        ("remove", "删除另一个梨"),
        ("remove", "除了绿色的梨都删掉"),
        ("remove", "Have you deleted the pear?"),
        ("remove", "Can you tell me whether you removed the pear?"),
        ("update_properties", "把它改成绿色"),
        ("update_properties", "除了左边那个，把梨改成蓝色"),
        ("update_properties", "蓝色绿色的梨改成黄色"),
        ("update_properties", "不要把梨改成绿色"),
        ("add", "请不要给我加一个梨"),
        ("add", "在柠檬左边添加两个梨"),
        ("add", "add a pear and a lemon"),
        ("add", "新建一个梨，挪到桌子右边"),
        ("add", "在柠檬右边加个梨，留白多一些"),
    ],
)
def test_unresolved_or_forbidden_cannot_publish(rig, op, text):
    with pytest.raises(Abstain):
        decode(rig[0], text, op)


@pytest.mark.parametrize(
    "point",
    [
        "x=4cm y=5cm",
        "世界坐标 x=2cm",
        "世界坐标 y=12cm",
        "世界坐标 x=5cm y=12",
        "世界坐标 x=11mm y=0mm z=3cm",
        "世界坐标 (4,5)",
        "world x=5cm x=4cm",
        "camera coordinates x=5cm y=4cm",
        "world x=1pixel y=11pixel",
        "world x=11cm y=4cm (1,2)cm",
        "world (4,5) cm x=1 y=2",
        "world x=4cm y=12cm local",
        "world (1,0.1,0) m",
    ],
)
def test_world_point_requires_frame_and_units(rig, point):
    m = Ledger(point, rig[0].names, {}).metrics
    assert m.issue and not m.metric.point


@pytest.mark.parametrize(
    "point",
    [
        "世界坐标 X=-12厘米，Y=5厘米",
        "世界坐标 y=50毫米 X=-12cm",
        "world x=-0.12 m, y=+0.05 m",
        "world frame (-120,50) mm",
        "世界坐标系 ( -12, 5 ) 厘米",
    ],
)
def test_world_unit_and_order_invariant(rig, point):
    m = Ledger(point, rig[0].names, {}).metrics
    assert m.metric.point.xy == pytest.approx((-0.12, 0.05))


@pytest.mark.parametrize(
    "text",
    [
        "把茄子移动到世界坐标 X=-12厘米，Y=5厘米",
        "把茄子移到世界坐标 Y=50mm X=-0.12米",
        "Move the eggplant to world (-120, 50) mm.",
    ],
)
def test_move_to_point_preserves_instance_and_rotation(rig, text):
    engine, j = rig
    before = create(engine, j)
    (n,) = set(objmap(before)) - set(objmap(j.template))
    xform = value(objmap(before)[n], "Transform")
    # Deliberately replace the default yaw with a different valid rotation.
    xform["quaternion_xyzw"] = [0.0, 0.0, 0.6, 0.8]
    turn, fence, after, log = prepare(engine, before, text)
    assert len(turn.scene_edit.operations) == 1
    unchanged_except_position(before, after, n)
    assert center(j, after, n)[:2] == pytest.approx([-0.12, 0.05], abs=0.00001)
    assert log["binding"]["target"] == n
    assert not fence.verified
    fence(before, after)
    assert fence.verified
    forged = deepcopy(after)
    value(objmap(forged)[n], "Transform")["position"][0] += 0.04
    with pytest.raises(ValueError):
        fence(before, forged)
    assert not fence.verified


@pytest.mark.parametrize(
    "text,delta",
    [
        ("把茄子往右挪4厘米", (0.04, 0)),
        ("把茄子向后移动15毫米", (0, -0.015)),
        ("把茄子往前挪1厘米", (0, 0.01)),
        ("Shift the eggplant right by 20 mm.", (0.02, 0)),
    ],
)
def test_translation_is_incremental(rig, text, delta):
    engine, j = rig
    before = create(engine, j)
    turn, fence, after, tr = prepare(engine, before, text)
    n = tr["binding"]["target"]
    a, b = center(j, before, n), center(j, after, n)
    assert [b[i] - a[i] for i in range(2)] == pytest.approx(delta)
    assert turn.scene_edit.operations[0].operation == "translate"
    fence(before, after)


@pytest.mark.parametrize(
    "text",
    [
        "在世界坐标 X=50米 Y=-80米 处添加一个茄子",
        "在世界坐标 X=0米 Y=0米 处添加一个茄子",
    ],
)
def test_no_sliding_invalid_points(rig, text):
    engine, j = rig
    _, _, base, _ = prepare(engine, deepcopy(j.template), "在桌子中间加个梨", "add")
    with pytest.raises((ValueError, BrainError, Abstain)):
        prepare(engine, base, text, "add")


def test_invariant_to_order_not_to_appearance(rig):
    engine, j = rig
    doc = create(engine, j, ["在桌子右侧新增一个红色茄子"])
    variants = [doc, dict(doc, objects=list(reversed(doc["objects"])))]
    for world in variants:
        # Overlap is expected at the exact center, independent of index order.
        with pytest.raises(BrainError, match="scene_edit_layout_collision"):
            prepare(engine, world, "把蓝色的茄子移到桌子中央")
        _, guard, after, log = prepare(engine, world, "把蓝色的茄子移到桌子左前角")
        assert (
            value(objmap(world)[log["binding"]["target"]], "MeshRenderer")[
                "forceOverrideColor"
            ]
            == "#0000FF"
        )
        guard(world, after)
        with pytest.raises((ValueError, Abstain, BrainError)):
            prepare(engine, world, "把茄子挪到桌面左前角")
        with pytest.raises((ValueError, Abstain, BrainError)):
            prepare(engine, world, "删掉绿色茄子", "remove")


def test_nonparticipant_cannot_change(rig):
    engine, j = rig
    before = create(engine, j, ["请在桌子右方新增一个梨"])
    _, test, after, tr = prepare(engine, before, "把茄子挪到桌面正中间")
    n = tr["binding"]["target"]
    for field in ["scale", "quaternion_xyzw"]:
        copy = deepcopy(after)
        value(objmap(copy)[n], "Transform")[field][0] += 0.01
        with pytest.raises(ValueError):
            test(before, copy)
    forged = deepcopy(after)
    others = set(objmap(before)) - set(objmap(j.template)) - {n}
    value(objmap(forged)[others.pop()], "Transform")["position"][0] -= 0.005
    with pytest.raises(ValueError):
        test(before, forged)


# Compare the same assets with colors reversed, independent of the generation
# model. Supply a candidate plan under one ledger and validate the other roles
# against it exactly as the post-fallback transaction would.
@pytest.mark.parametrize(
    "spoken",
    [
        "在蓝色茄子右边也新增一个红色茄子",
        "在蓝色的茄子右侧也加一个红色的茄子",
        "也在蓝茄子右边加一个红茄子",
        "Add a red eggplant to the right of the blue eggplant as well.",
    ],
)
def test_typed_color_claims_survive_exit(rig, spoken):
    from guard_r3 import verify_constraints

    engine, judge = rig
    scene = create(engine, judge)
    original = digest(scene)
    log = {"lane": "full", "semantic_ms": 0}
    ledger = Ledger(spoken, engine.names, log)
    _, tokens = engine.parse(spoken, log, forced="add")
    with pytest.raises(Abstain, match="unaccounted_modifier"):
        ledger.slots("add", tokens)
    assert len(ledger.color_claims) == 2
    assert ledger.attributed_operation == "add"
    neutral = "在蓝色茄子右边新加一个红色茄子"
    _, t = engine.parse(neutral, log, forced="add")
    ctx = Ledger(neutral, engine.names, log)
    with use_ledger(ctx):
        _, _, after = engine.edit(neutral, "add", t, validate_web_scene(scene), log)
    ledger.passed_plan = ctx.passed_plan
    packet = {"before": scene, "after": after}
    assert verify_constraints(ledger, engine.binder, packet) is None
    (n,) = set(objmap(after)) - set(objmap(scene))
    (anchor,) = set(objmap(scene)) - set(objmap(judge.template))
    x = {c["binding"]: (c["frame"], c["ids"]) for c in log["role_color_checks"]}
    assert x == {"reference": ("before", [anchor]), "target": ("after", [n])}

    # A different paint value or a previously unconfirmed landmark must
    # remain a rejection even though the name and both object IDs exist.
    swapped = deepcopy(after)
    value(objmap(swapped)[n], "MeshRenderer")["forceOverrideColor"] = "#0000FF"
    assert (
        verify_constraints(ledger, engine.binder, dict(packet, after=swapped))
        == "unconfirmed_color"
    )
    intent, prior, output = ctx.passed_plan
    missing = deepcopy(scene)
    value(objmap(missing)[anchor], "MeshRenderer").pop("forceOverrideColor")
    ledger.passed_plan = intent, validate_web_scene(missing), output
    assert (
        verify_constraints(ledger, engine.binder, dict(packet, before=missing))
        == "unconfirmed_color"
    )
    assert digest(scene) == original


@pytest.mark.parametrize(
    "text,operation,roles",
    [
        (
            "把蓝色茄子改成红色",
            "update_properties",
            [("target", "蓝色"), ("paint", "红色")],
        ),
        (
            "在绿色的茄子左边加一个蓝色的梨",
            "add",
            [("reference", "绿色"), ("target", "蓝色")],
        ),
        (
            "把蓝色的梨挪到红色的梨左边",
            "move",
            [("target", "蓝色"), ("reference", "红色")],
        ),
        ("删除一个白色的梨", "remove", [("target", "白色")]),
        (
            "Add a red pear behind the blue pear.",
            "add",
            [("target", "red"), ("reference", "blue")],
        ),
    ],
)
def test_assignment_is_typed_once(rig, text, operation, roles):
    engine, _ = rig
    ledger = Ledger(text, engine.names, {})
    _, tokens = engine.parse(text, {}, forced=operation)
    ledger.slots(operation, tokens)
    assert [(p.binding, p.literal) for p in ledger.color_claims] == roles
    assert len(ledger.color_claims) == len(ledger.colors)


@pytest.mark.parametrize(
    "text, surface, pos, count",
    [
        ("新建一个空托盘", "空", "ADJ", 1),
        ("我要一个空的容器", "空", "ADJ", 1),
        ("加个空盒子", "空盒子", "VERB", 1),
        ("删除空的", "空", "VERB", 1),
        ("add an empty bowl", "empty", "ADJ", 1),
        ("让两个物品空出一点距离", "空出", "VERB", 0),
        ("边缘净空 60 mm", "净空", "NOUN", 0),
        ("在空盘子边上空出一点位置", "空出", "VERB", 1),
    ],
)
def test_container_form_uses_consumed_spans(rig, text, surface, pos, count):
    engine, _ = rig
    begin = text.index(surface)
    token = dict(start=begin, end=begin + len(surface), pos=pos)
    ledger = Ledger(text, engine.names, {"ud": {"tokens": [token]}})
    assert len(ledger.empty) == count
    assert ledger.empty is ledger.empty


def test_move_keeps_contrastive_roles_across_protocol_boundary(rig):
    from guard_r3 import verify_constraints

    engine, judge = rig
    scene = create(engine, judge, ["在蓝色茄子右边增加一个红色茄子"])
    a, b = sorted(set(objmap(scene)) - set(objmap(judge.template)))
    text = "把红色茄子挪到蓝色茄子的前面"
    log = {"lane": "full"}
    _, t = engine.parse(text, log, forced="move")
    led = Ledger(text, engine.names, log)
    with use_ledger(led):
        _, _, after = engine.edit(text, "move", t, validate_web_scene(scene), log)
    packet = dict(before=scene, after=after)
    assert verify_constraints(led, engine.binder, packet) is None
    recorded = {p["binding"]: p["ids"] for p in log["role_color_checks"]}
    assert recorded == {"target": [b], "reference": [a]}

    # Both required colors still occur, but each belongs to the wrong role.
    inverted = Ledger("把蓝色茄子挪到红色茄子的前面", engine.names, {"lane": "full"})
    _, t = engine.parse(inverted.source, inverted.trace, forced="move")
    inverted.slots("move", t)
    inverted.passed_plan = led.passed_plan
    assert verify_constraints(inverted, engine.binder, packet) == "unconfirmed_color"
