import builtins
import json

import pytest

from robot_agent_brain.batch import load_batch_input
from robot_agent_brain.batch_service import ServiceBatchRunner
from robot_agent_brain.cli import parser

openpyxl = pytest.importorskip("openpyxl")


@pytest.mark.parametrize("broken", [
    None, "duplicate", "rejected", "rewritten", "stale", "late_write", "unexpected_step", "implicit",
])
def test_earlier_committed_edits_require_explicit_expectation_and_matching_receipts(broken):
    from robot_agent_brain.batch_oracle import evaluate_turn
    from robot_agent_brain.web.protocol import digest

    snapshots = [{"scene_schema_version": 1, "scene_id": 8, "scene_version": i, "objects": []}
                 for i in range(1, 4)]
    a, b, c = map(digest, snapshots)
    before, _, after = snapshots
    kinds = ["scene_edit", "scene_layout"]
    expected = {"committed_prefix": kinds}
    steps = [dict(state="completed", kind=kind, outcome="scene_updated", commits=1,
                  scene_digest_before=x, scene_digest_after=y)
             for kind, x, y in zip(kinds, (a, b), (b, c), strict=True)]
    steps.extend([dict(state="stopped", outcome="clarification_required", commits=0,
                       scene_digest_before=c, scene_digest_after=c), dict(state="not_run", commits=0)])
    receipts = [dict(transactionID=str(i), status="committed", sceneDigest=value)
                for i, value in enumerate([b, c])]
    if broken == "duplicate":
        receipts[1]["transactionID"] = receipts[0]["transactionID"]
    if broken == "rejected":
        receipts[0]["accepted"] = False
    if broken == "rewritten":
        steps[2]["scene_digest_after"] = a
    if broken == "stale":
        after = snapshots[1]
    if broken == "late_write":
        steps[-1]["commits"] = 1
    if broken == "unexpected_step":
        steps[0]["kind"] = "robot_task"
    if broken == "implicit":
        expected.clear()
    result = dict(outcome="clarification_required", executed=False, metrics={"steps": steps},
                  commitReceipts=receipts)
    check = evaluate_turn(expected=expected, expected_outcome="clarification_required", result=result,
                          before_scene=before, after_scene=after)
    assert bool(check["errors"]) == bool(broken)


def workbook(tmp_path, rows, headers=("测试大类", "功能小类", "用户指令")):
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "测试矩阵"
    sheet.append(headers)
    for row in rows:
        sheet.append(row)
    path = tmp_path / "测试.xlsx"
    book.save(path)
    book.close()
    return path


def test_preset_scene_and_per_turn_expectations_do_not_leak(tmp_path):
    from robot_agent_brain.batch_service import _check_expectation
    path = workbook(tmp_path, [
        ("预设", "连续", "改色\n拿起来\n有几个", "presets/03.json",
         'scene_updated|scene_edit|改色\n{"outcome":"plan_ready","routes":["robot_task"]}\nanswered|scene_query'),
        ("预设", "空白", "增加一个苹果", None, None)
    ], headers=("测试大类", "功能小类", "用户指令", "预设场景", "逐轮预期"))
    document = load_batch_input(path)
    a, b = document["sessions"]
    assert document["compile_manifest"]["format"] == "operation_matrix_xlsx/2"
    assert a.scene == "presets/03.json" and b.scene is None
    assert b.for_turn(1).expected_outcome is None
    assert a.expected_outcome is None
    assert a.for_turn(1).expected_assertions["intent_note"] == "改色"
    assert a.for_turn(2).expected_assertions == {"expected_routes": ["robot_task"], "intent_note": ""}
    assert a.for_turn(3).expected_outcome == "answered"
    assert _check_expectation(a.for_turn(2), {"outcome":"plan_ready"}, {})[0] == "passed"
    assert _check_expectation(a.for_turn(1), {"outcome":"plan_ready"}, {})[0] == "failed"


@pytest.mark.parametrize("preset,expectation,column", [
    ("bad.txt", None, "D"), ("=A2", None, "D"), (None, "answered", "E"),
    (None, "answered|robot_task\nanswered|unknown", "E"),
    (None, "bogus\nscene_updated", "E"), (None, "=A2", "E")
])
def test_excel_preset_diagnostics(tmp_path, preset, expectation, column):
    path = workbook(tmp_path, [("多轮", "歧义", "更换\n再看", preset, expectation)],
                    headers=("测试大类", "功能小类", "用户指令", "预设场景", "逐轮预期"))
    with pytest.raises(ValueError, match="sheet=测试矩阵 row=2 column=" + column):
        load_batch_input(path)


def test_excel_rows_are_isolated_and_only_newlines_split_turns(tmp_path):
    sentence = "先删除苹果和魔方，再把小汽车放进托盘里；最后查询"
    path = workbook(tmp_path, [("编辑", "多轮", "新增苹果\n\n把苹果改蓝\r\n查询苹果"),
                               (None, None, None), ("混合", "长程", sentence)])
    loaded = load_batch_input(path)
    a, b = loaded["sessions"]
    assert a.scene is b.scene is None
    assert a.name == "excel-row-0002" and b.name == "excel-row-0004"
    assert a.instructions == ["新增苹果", "把苹果改蓝", "查询苹果"]
    assert b.instructions == [sentence]
    assert a.capabilities == ["编辑"] and a.category == "多轮"
    manifest = loaded["compile_manifest"]
    assert (manifest["session_count"], manifest["turn_count"]) == (2, 4)
    assert [row["source_row"] for row in manifest["rows"]] == [2, 4]
    assert load_batch_input(path)["compile_manifest"] == manifest


@pytest.mark.parametrize("count", [1, 3, 121])
def test_excel_has_no_fixed_row_count(tmp_path, count):
    path = workbook(tmp_path, [("编辑", "新增", f"新增物体{i}") for i in range(count)])
    assert len(load_batch_input(path)["sessions"]) == count


@pytest.mark.parametrize("row,column", [(("编辑", "新增", None), "C"),
                                       ((None, "新增", "新增苹果"), "A"),
                                       (("编辑", None, "新增苹果"), "B"),
                                       (("编辑", "新增", 123), "C"),
                                       (("编辑", "新增", '=A1'), "C")])
def test_invalid_excel_identifies_row_and_column_before_browser_use(tmp_path, row, column):
    path = workbook(tmp_path, [("编辑", "新增", "新增苹果"), row])
    runner = ServiceBatchRunner(agent_url="http://agent", gateway_url="http://gateway",
                                output_dir=tmp_path / "out")
    runner._resolve_browser = lambda **kwargs: pytest.fail("invalid file reached browser")
    with pytest.raises(ValueError, match=f"sheet=测试矩阵 row=3 column={column}"):
        runner.run(path)
    assert not (tmp_path / "out").exists()


def test_headers_sheet_empty_and_corrupt_files(tmp_path):
    path = workbook(tmp_path, [], headers=("测试大类", "功能小类", "指令"))
    with pytest.raises(ValueError, match="row=1 column=C"):
        load_batch_input(path)
    path = workbook(tmp_path, [])
    with pytest.raises(ValueError, match="no test rows"):
        load_batch_input(path)
    book = openpyxl.load_workbook(path)
    book.active.title = "其他"
    book.save(path)
    book.close()
    with pytest.raises(ValueError, match="missing sheet"):
        load_batch_input(path)
    path.write_bytes(b"broken workbook")
    with pytest.raises(ValueError, match="batch_excel_invalid"):
        load_batch_input(path)


def test_merged_categories_are_explicitly_inherited(tmp_path):
    path = workbook(tmp_path, [("编辑", "新增", "新增苹果"), (None, "删除", "删除苹果")])
    book = openpyxl.load_workbook(path)
    book.active.merge_cells("A2:A3")
    book.save(path)
    book.close()
    assert [s.capabilities for s in load_batch_input(path)["sessions"]] == [["编辑"], ["编辑"]]


def test_optional_dependency_reports_actionable_error(tmp_path, monkeypatch):
    path = workbook(tmp_path, [("编辑", "新增", "新增苹果")])
    original = builtins.__import__

    def without_openpyxl(name, *args, **kwargs):
        if name == "openpyxl":
            raise ImportError("not installed")
        return original(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", without_openpyxl)
    with pytest.raises(ValueError, match="batch_matrix_requires_openpyxl"):
        load_batch_input(path)


def test_service_archives_workbook_normalized_input_and_provenance(tmp_path):
    path = workbook(tmp_path, [("编辑", "新增", "新增苹果\n查询苹果")])
    args = parser().parse_args(["batch", "--cases", str(path), "--transport", "service"])
    runner = ServiceBatchRunner(agent_url=args.agent_url, gateway_url=args.gateway_url,
                                output_dir=tmp_path / "out")
    runner._resolve_browser = lambda **kwargs: ("browser-1", {"agent": {}, "gateway": {}})

    def stop_before_tasks(*args):
        raise RuntimeError("test_stop_before_tasks")

    runner._validate_session_fixture = stop_before_tasks
    with pytest.raises(RuntimeError, match="test_stop_before_tasks"):
        runner.run(args.cases)
    root, = (tmp_path / "out").iterdir()
    assert (root / "input.xlsx").read_bytes() == path.read_bytes()
    normalized = load_batch_input(root / "input.json")
    assert normalized["sessions"] == load_batch_input(path)["sessions"]
    assert json.loads((root / "compile_manifest.json").read_text())["turn_count"] == 2
