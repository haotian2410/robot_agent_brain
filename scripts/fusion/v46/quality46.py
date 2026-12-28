"""Read-only delivery audit. Write only a separate integrity manifest."""

import hashlib
import re
from pathlib import Path
from subprocess import run
from zipfile import ZipFile
from xml.etree import ElementTree as XML
from paths46 import BASE, ROOT, read, save
from seal46 import check
from judge46 import load


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def workbook(folder, file):
    verification = read(folder / "audit/sheets/checked.json")
    rows = verification["rows"]
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    formulas = 0
    with ZipFile(file) as z:
        assert z.testzip() is None
        book = XML.fromstring(z.read("xl/workbook.xml"))
        names = [s.attrib["name"] for s in book.iter(ns + "sheet")]
        assert names == ["实验总览", *rows.keys()]
        for n, name in enumerate(names, 1):
            page = XML.fromstring(z.read(f"xl/worksheets/sheet{n}.xml"))
            panes = list(page.iter(ns + "pane"))
            if not panes or panes[0].attrib["state"] != "frozen":
                raise AssertionError(f"missing frozen header in {name}")
            cells = list(page.iter(ns + "c"))
            assert not any(cell.attrib.get("t") == "e" for cell in cells), name
            for cell in cells:
                if cell.find(ns + "f") is None:
                    continue
                assert n == 1 and cell.find(ns + "v") is not None and cell.find(ns + "v").text
                formulas += 1
            if n > 1:
                numbers = {
                    int(cell.attrib["r"][1:])
                    for cell in cells
                    if re.fullmatch("A[0-9]+", cell.attrib["r"])
                    and (cell.find(ns + "v") is not None or cell.find(ns + "is") is not None)
                }
                assert numbers == set(range(1, rows[name] + 1)), (name, len(numbers), rows[name])
            assert (folder / "audit/sheets" / (name + ".png")).stat().st_size > 5000
    assert formulas == 85
    return dict(
        sheets=len(names),
        data_rows=sum(x - 1 for x in rows.values()),
        row_counts=rows,
        cached_formulas=formulas,
        errors=0,
    )


def verify(partial=False):
    check()
    for path, manifest in [
        (BASE, ROOT / "baselines/other.sha256"),
        (ROOT / "baselines", "sha256"),
        (ROOT / "baselines/v45-later", "../later.sha256"),
    ]:
        run(["sha256sum", "--check", "--quiet", str(manifest)], cwd=path, check=True)
    folder = ROOT / "audit/draft" if partial else ROOT
    summary = read(folder / "report.json")
    assert summary["draft"] == partial
    assert summary["service_mode"] == "sim_truth" and summary["execution_enabled"] is False
    for test in summary["tests"].values():
        assert test["tests"] and not (test["failures"] or test["errors"] or test["skipped"])
    physical = folder / "outputs" / ("v46-" + ROOT.name) / "results.xlsx"
    if not partial:
        assert (ROOT / "results.xlsx").samefile(physical)
    book = workbook(folder, physical)
    if not partial:
        assert book["sheets"] == 25 and book["row_counts"]["待办对照"] == 1 + sum(
            x["n"] for x in summary["pending_test"].values()
        )
    out = folder / "audit"
    paths = set()
    for issue in read(folder / "issues/index.json"):
        line = read(folder / issue["file"])
        assert line["id"] == issue["key"] and line["proof"] == issue["source"]
        assert (ROOT / issue["source"]).is_file()
    for file in sorted(out.glob("*.json")):
        if file.name == "integrity.json":
            continue
        data = read(file)
        if not isinstance(data, list):
            continue
        for row in data:
            if not isinstance(row, dict):
                continue
            evidence = [row.get("proof"), row.get("frame")]
            if file.name == "camera.json":
                evidence.extend(row["files"].values())
            if file.name == "transport.json":
                evidence.extend([row.get("path"), row.get("retry")])
            for path in evidence:
                if not path:
                    continue
                assert (
                    isinstance(path, str)
                    and (ROOT / path).resolve().is_relative_to(ROOT)
                    and (ROOT / path).is_file()
                ), path
                paths.add(path)
    wrapped = 0
    for path in sorted(paths):
        if not path.endswith(".json"):
            continue
        obj = read(ROOT / path)
        if isinstance(obj, dict) and "sha" in obj and "record" in obj:
            load(ROOT / path)
            wrapped += 1
    markdown = (folder / "report.md").read_text()
    links = re.findall(r"\]\(([^)]+)\)", markdown)
    if not partial:
        for name in links:
            assert (ROOT / name).exists(), name
    dimensions = {}
    for png in [ROOT / "architecture.png", *(out / "sheets").glob("*.png")]:
        with png.open("rb") as stream:
            header = stream.read(24)
        assert header[:8] == b"\x89PNG\r\n\x1a\n"
        dims = tuple(int.from_bytes(header[i : i + 4], "big") for i in (16, 20))
        assert all(v > 0 for v in dims)
        dimensions[png.name] = dims
    XML.parse(ROOT / "architecture.svg")
    delivery = [
        folder / "report.json",
        folder / "report.md",
        physical,
        ROOT / "architecture.svg",
        ROOT / "architecture.png",
        ROOT / "freeze/manifest.json",
    ]
    prev = (ROOT / "baselines/start-status.txt").read_text().splitlines()
    now = run(
        ["git", "status", "--short"], cwd=BASE, capture_output=True, check=True, text=True
    ).stdout.splitlines()
    catalog = sorted(f for f in Path(__file__).parent.iterdir() if f.is_file())
    integrity = dict(
        draft=partial,
        workbook=book,
        links=len(links),
        evidence_files=len(paths),
        validated_record_hashes=wrapped,
        file_hashes={str(p.relative_to(ROOT)): sha(p) for p in delivery},
        module_hashes={f.name: sha(f) for f in catalog},
        image_dimensions=dimensions,
        status_added=sorted(set(now) - set(prev)),
        status_removed=sorted(set(prev) - set(now)),
        baseline_hashes_unchanged=True,
    )
    save(out / "integrity.json", integrity)
    print(
        "checks",
        book["sheets"],
        book["data_rows"],
        book["cached_formulas"],
        len(paths),
        wrapped,
        integrity["status_added"],
        integrity["status_removed"],
    )


if __name__ == "__main__":
    import sys

    verify("--partial" in sys.argv)
