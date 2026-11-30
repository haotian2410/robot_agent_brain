import builtins
import json

import pytest

from robot_agent_brain.batch import load_batch_input
from robot_agent_brain.batch_service import ServiceBatchRunner
from robot_agent_brain.cli import parser

openpyxl = pytest.importorskip("openpyxl")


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
