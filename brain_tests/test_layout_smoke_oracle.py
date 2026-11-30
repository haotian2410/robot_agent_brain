import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location("layout_smoke", Path(__file__).resolve().parents[1]
                                           / "scripts" / "smoke_layout_qwen.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
from robot_agent_brain.models.layout_planning import LayoutPatternDraft
import pytest


@pytest.mark.parametrize("description", ["心形", "S型", "任意自定义轮廓"])
def test_smoke_accepts_valid_model_path_without_shape_quality_gate(description):
    # A straight line need not resemble the requested shape: quality is not a
    # publication criterion. Protocol and geometric validation stay separate.
    draft = LayoutPatternDraft(path=[{"u": .1, "v": .5}, {"u": .9, "v": .5}])
    plan = module.sample_draft(description, draft, 6)
    assert len(plan.slots) == 6
    assert len({round(slot.v, 8) for slot in plan.slots}) == 1
