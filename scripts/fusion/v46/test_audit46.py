"""Locks for independent historical scoring and model-ID based permissions."""

from copy import deepcopy
from uuid import uuid4

from check_color46 import observed_case, check_matrix
from guarded46 import GuardedLab
from judge46 import objmap, value
from ols46 import UNSUPPORTED
from paths46 import ROOT, read
from prefix46 import content_key, equivalent, local_change


def test_color_only_and_repeated_assignment():
    lab = GuardedLab(ROOT / "regression/extra" / uuid4().hex)
    try:
        old = observed_case(lab)
        assert old["denied"] == UNSUPPORTED
        assert old["scene_before"] == old["scene_after"]
        assert old["unrelated_removal_allowed"]
        rows = check_matrix(lab)
        assert len(rows) == len(lab.colors.models) * 2
        assert sum(r["expected"] == UNSUPPORTED for r in rows) == 2 * sum(
            n["recolorable"] is False for n in lab.colors.models.values()
        )
    finally:
        lab.close()


def test_serializers_and_actual_differences():
    assert content_key([0, 1]) == content_key([0.0, 1.0])
    assert content_key([0, 1]) != content_key([False, True])
    assert content_key([0, 1]) != content_key([0, 1.0000001])
    assert content_key({"v": 1}) != content_key({"v": "1"})


def test_allocator_equivalence_is_sticky_across_turns():
    source = read(ROOT / "ols_policy/inputs.json")[8]["before"]
    fixed = read(ROOT / "inputs/scenes/table.json")
    new = deepcopy(source)
    a, b = objmap(new)[8], objmap(new)[9]
    a["object_id_in_scene"], b["object_id_in_scene"] = 10, 11
    aliases = {}
    assert equivalent(new, source, fixed, aliases) == "allocator_only"
    assert aliases[10] == 8 and aliases[11] == 9
    a["object_id_in_scene"], b["object_id_in_scene"] = 11, 10
    assert equivalent(new, source, fixed, aliases) == "different"
    a["object_id_in_scene"], b["object_id_in_scene"] = 10, 11
    value(b, "Transform")["position"][0] += 0.01
    assert equivalent(new, source, fixed, aliases) == "different"
    moved = deepcopy(new)
    value(b, "MeshRenderer")["forceOverrideColor"] = "#3366CC"
    change = local_change(moved, new, aliases)
    assert len(change) == 1 and change[0]["id"] == 9 and change[0]["payload"] == "color_only"
    assert local_change(moved, moved) == []
    assert local_change(source, new, aliases) != change
