"""Planner invariants independent of classifier scores and test-case identifiers."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from locked_r2 import R2, ROOT, checked
from paths46 import read, digest
from judge46 import Judge, objmap, value
from roles_r2 import Abstain, extract
from fastedit_r2 import Revised, NewObjectCheck
from robot_agent_brain.web.protocol import validate_web_scene
from robot_agent_brain.scene.component_access import SceneIndex
from robot_agent_brain.errors import BrainError
from runtime46 import Engine
from slots46 import Role
from route46 import gate_reason


@pytest.fixture(scope="module")
def lab():
    obj = Judge()
    engine = Revised(obj.lab.svc.app)
    try:
        yield engine, obj
    finally:
        engine.close()
        obj.close()


def args(eng, op, text):
    trace = {}
    g, tok = eng.parse(text, trace, forced=op)
    assert g["embedding_calls"] == 0
    return extract(op, text, tok, eng.names, trace)


def test_integrity():
    checked()
    d = read(R2 / "freeze.json")
    for k, f in [
        ("domain", "classification/domain-paired.npz"),
        ("robot", "baselines/heads/truth.npz"),
        ("old_edit", "classification/edit.npz"),
        ("new_edit", "round2/training/edit.npz"),
    ]:
        assert d[k] == digest((ROOT / f).read_bytes())
    assert d["new_edit"] != d["old_edit"]


def test_robot_module_identity():
    assert Revised.robot is Engine.robot
    assert Revised.parse is Engine.parse
    assert Revised.scene_table is Engine.scene_table


@pytest.mark.parametrize("mode", ["real", "sim_vision", "bad"])
def test_not_enabled_elsewhere(mode):
    with pytest.raises(ValueError, match="sim_truth_only"):
        gate_reason(None, SimpleNamespace(runtime_mode=mode), None)


@pytest.mark.parametrize(
    "op,text",
    [
        ("add", "不要增加一个梨"),
        ("add", "再新增一对柠檬"),
        ("add", "先别加桃子"),
        ("add", "再添一个"),
        ("add", "在旁边再添加一个西红柿"),
        ("add", "再添一把螺丝刀吗？"),
        ("add", "先添加一个西红柿，再拿起它"),
        ("add", "先增加一个梨，另一个放到桌子上"),
        ("add", "再加一只杯子和一个盘子"),
        ("add", "先移到左边然后新增一个橙子"),
        ("add", "再加一个红色绿色的柠檬"),
        ("add", "添加三个底座"),
        ("add", "Please don't create a pear."),
        ("add", "Add two more forks."),
        ("add", "Add another one."),
        ("add", "Create a mug, then a bowl."),
        ("add", "Add a pear to the right of an empty box."),
        ("add", "在空托盘的右边再加一个红苹果"),
        ("add", "如果合适，再放一个新杯子"),
        ("add", "在右后角加一个梨，间距15厘米"),
        ("add", "请在纸箱左前方加一个杯子，左边10厘米"),
        ("remove", "千万不要删掉梨"),
        ("remove", "你删除那个柠檬了吗？"),
        ("remove", "Remove all the cups."),
        ("remove", "把上一个删掉"),
        ("remove", "先删掉柠檬再增加一个"),
        ("update_properties", "把它改成红色"),
        ("update_properties", "将另外一个也改成黄色"),
        ("update_properties", "把那个杯子改成最开始的颜色"),
        ("update_properties", "把所有的梨改成红色"),
        ("update_properties", "把梨改成绿色，再往左移"),
        ("update_properties", "不要把梨改成黄色"),
    ],
)
def test_reject_unresolved_even_with_forced_operation(lab, op, text):
    with pytest.raises(Abstain):
        args(lab[0], op, text)


@pytest.mark.parametrize(
    "text", ["先增加一个梨", "再新建一个梨。", "首先请添加一个梨", "在桌子上再添加一个梨"]
)
def test_single_complete_addition(lab, text):
    goal = args(lab[0], "add", text)
    assert goal.target.name == "梨" and goal.relation == "on" and not goal.reference


def test_binary_surface_before_action(lab):
    goal = args(lab[0], "add", "在桌面上添加一个紫色的梨到绿色茄子的左边")
    assert goal.target.name == "梨" and goal.target.color == "#800080"
    assert goal.reference.name == "茄子" and goal.reference.color == "#00FF00"
    assert goal.reference.table and goal.relation == "left_of"


def test_empty_is_constrained_to_new_entity(lab):
    eng, j = lab
    doc = deepcopy(j.template)
    snapshot = deepcopy(doc)
    for text in ["请再创建一个空的托盘吧", "先添加一个空篮子"]:
        tr = {}
        g, tok = eng.parse(text, tr, forced="add")
        turn, check, after = eng.edit(text, "add", tok, validate_web_scene(doc), tr)
        assert len(turn.scene_edit.operations) == 1
        assert isinstance(check, NewObjectCheck) and check.initial_state == "empty"
        # A preview proves the initial state only for its own snapshot.
        # Publication must re-run the check on the actual submitted patch.
        assert not check.verified and tr["verified_initial_state"] == "empty"
        check(doc, after)
        assert check.verified
        assert len(after["objects"]) == len(snapshot["objects"]) + 1 and doc == snapshot


def test_non_container_must_not_use_empty(lab):
    eng, j = lab
    text = "先加一个空的梨"
    tr = {}
    _, tok = eng.parse(text, tr, forced="add")
    with pytest.raises(Abstain, match="initial_state_not_supported"):
        eng.edit(text, "add", tok, validate_web_scene(j.template), tr)


def test_postcondition_checks_new_contents(lab):
    eng, j = lab
    text = "增加一个空托盘"
    tr = {}
    _, tok = eng.parse(text, tr, forced="add")
    _, check, after = eng.edit(text, "add", tok, validate_web_scene(j.template), tr)
    # A patch can pass the item-count check while placing a container
    # over a pre-existing item. The independent postcondition must detect it.
    existing = read(ROOT / "inputs/strict.json")[0]["before"]["objects"][-1]
    after = deepcopy(after)
    old = deepcopy(j.template)
    extra = deepcopy(existing)
    extra["object_id_in_scene"] = 901
    new_id = max(objmap(after))
    value(extra, "Transform")["position"] = value(objmap(after)[new_id], "Transform")["position"]
    old["objects"].append(extra)
    after["objects"].append(deepcopy(extra))
    with pytest.raises(ValueError, match="initial_state_unproven|occupied_initial_state"):
        check(old, after)
    assert not check.verified


def test_binding_requires_surface_only_if_qualified(lab, monkeypatch):
    eng, j = lab
    sc = validate_web_scene(read(ROOT / "inputs/strict.json")[0]["before"])
    idx = SceneIndex(sc)

    def no_surface(*args, **kw):
        raise ValueError("surface_not_available")

    monkeypatch.setattr(eng.binder.editor, "_default_surface_id", no_surface)
    assert eng.binder.bind(sc, idx, Role("马克杯"))[0] == 8
    with pytest.raises(ValueError, match="surface_not_available"):
        eng.binder.bind(sc, idx, Role("马克杯", table=True))


def test_recolor_forbidden_even_without_surface(lab):
    eng, _ = lab
    sc = validate_web_scene(read(ROOT / "inputs/strict.json")[0]["before"])
    tr = {}
    text = "把马克杯改为橙色"
    _, tok = eng.parse(text, tr, forced="update_properties")
    with pytest.raises((ValueError, BrainError), match="capability_recolor_unsupported"):
        eng.edit(text, "update_properties", tok, sc, tr)
