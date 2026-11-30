"""Read the editable three-column operation matrix without a compilation step."""
from __future__ import annotations

import hashlib
from pathlib import Path


def read_operation_workbook(path: Path):
    try:
        from openpyxl import load_workbook
    except ImportError as exc:
        raise ValueError("batch_matrix_requires_openpyxl: install robot-agent-brain[batch]") from exc

    try:
        workbook = load_workbook(path, data_only=False)
    except Exception as exc:
        raise ValueError(f"batch_excel_invalid: {path.name}: {exc}") from exc

    def invalid(row, column, reason):
        return ValueError(f"batch_excel_invalid: sheet=测试矩阵 row={row} column={column}: {reason}")

    try:
        if "测试矩阵" not in workbook.sheetnames:
            raise invalid(1, "A:C", "missing sheet 测试矩阵")
        sheet = workbook["测试矩阵"]
        headers = ("测试大类", "功能小类", "用户指令")
        for index, header in enumerate(headers, 1):
            if sheet.cell(1, index).value != header:
                raise invalid(1, sheet.cell(1, index).column_letter, f"expected header {header}")
        # A merged category denotes the same category for its enclosed rows.
        # Unmerged blank cells are errors rather than implicit inheritance.
        merged = {}
        for area in sheet.merged_cells.ranges:
            if area.min_col == area.max_col and area.min_col in (1, 2) and area.min_row > 1:
                for row in range(area.min_row, area.max_row + 1):
                    merged[row, area.min_col] = sheet.cell(area.min_row, area.min_col)

        sessions, provenance = [], []
        for row in range(2, sheet.max_row + 1):
            cells = [sheet.cell(row, column) for column in (1, 2, 3)]
            if all(cell.value is None or (isinstance(cell.value, str) and not cell.value.strip())
                   for cell in cells):
                continue
            values = []
            for column, cell in enumerate(cells, 1):
                cell = merged.get((row, column), cell)
                if cell.data_type == "f":
                    raise invalid(row, cell.column_letter, "formulas are not supported")
                if not isinstance(cell.value, str) or not cell.value.strip():
                    raise invalid(row, cell.column_letter, f"{headers[column - 1]} must be nonempty text")
                values.append(cell.value.strip())
            category, subcategory, instruction = values
            # Only real line breaks delimit turns. Punctuation and task
            # connectors must reach Brain intact for decomposition testing.
            instructions = [line.strip() for line in instruction.splitlines() if line.strip()]
            name = f"excel-row-{row:04d}"
            sessions.append({"name": name, "scene": None, "instructions": instructions,
                             "test_id": name, "category": subcategory, "capabilities": [category]})
            provenance.append({"session": name, "sheet": sheet.title, "source_row": row,
                               "category": category, "subcategory": subcategory,
                               "turn_count": len(instructions)})
        if not sessions:
            raise invalid(2, "A:C", "no test rows")
        return sessions, {"format": "operation_matrix_xlsx/1", "source_file": str(path),
                          "source_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                          "session_count": len(sessions),
                          "turn_count": sum(len(item["instructions"]) for item in sessions),
                          "rows": provenance}
    finally:
        workbook.close()
