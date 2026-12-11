#!/usr/bin/env python3
"""Recalculate XLSX formulas while preserving the generated workbook's OOXML presentation.

LibreOffice may rewrite column widths, row heights, styles, and formulas while it
calculates cached formula values. This wrapper recalculates a temporary copy,
verifies that it has no formula errors, then copies only formula cached values
back into the untouched workbook package.
"""

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

MAIN_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
CELL = f"{{{MAIN_NS}}}c"
FORMULA = f"{{{MAIN_NS}}}f"
VALUE = f"{{{MAIN_NS}}}v"


def formula_values(xml_bytes):
    root = ET.fromstring(xml_bytes)
    values = {}
    for cell in root.iter(CELL):
        if cell.find(FORMULA) is None:
            continue
        value = cell.find(VALUE)
        coordinate = cell.get("r")
        if cell.get("t") == "e" or value is None or value.text is None:
            raise RuntimeError(f"formula at {coordinate} has an error or no recalculated value")
        values[coordinate] = value.text
    return values


def inject_formula_values(original_xml, recalculated_xml):
    root = ET.fromstring(original_xml)
    cached = formula_values(recalculated_xml)
    original_formula_cells = {}
    for cell in root.iter(CELL):
        if cell.find(FORMULA) is not None:
            original_formula_cells[cell.get("r")] = cell
    if set(original_formula_cells) != set(cached):
        raise RuntimeError(
            "formula cell set changed during recalculation: "
            f"original={sorted(original_formula_cells)}, recalculated={sorted(cached)}"
        )
    for coordinate, cell in original_formula_cells.items():
        value = cell.find(VALUE)
        if value is not None:
            cell.remove(value)
        value = ET.SubElement(cell, VALUE)
        value.text = cached[coordinate]
    ET.register_namespace("", MAIN_NS)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def restore_package(original, recalculated, output):
    with zipfile.ZipFile(original) as source, zipfile.ZipFile(recalculated) as calculated:
        source_names = set(source.namelist())
        calculated_names = set(calculated.namelist())
        worksheet_names = sorted(
            name for name in source_names if name.startswith("xl/worksheets/sheet") and name.endswith(".xml")
        )
        missing = [name for name in worksheet_names if name not in calculated_names]
        if missing:
            raise RuntimeError(f"recalculated workbook is missing worksheets: {missing}")
        output.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(output, "w") as target:
            for info in source.infolist():
                payload = source.read(info.filename)
                if info.filename in worksheet_names:
                    payload = inject_formula_values(payload, calculated.read(info.filename))
                target.writestr(info, payload)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workbook", type=Path)
    parser.add_argument("--output", type=Path, help="Defaults to replacing workbook in place")
    parser.add_argument("--timeout", type=int, default=60)
    args = parser.parse_args()

    if not args.workbook.is_file():
        raise RuntimeError(f"workbook does not exist: {args.workbook}")
    output = args.output or args.workbook

    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory).resolve()
        source = work / args.workbook.name
        shutil.copy2(args.workbook, source)
        calculated_dir = work / "calculated"
        recalculated = calculated_dir / source.name
        profile = (work / "profile").as_uri()
        result = subprocess.run(
            ["soffice", "--headless", "--norestore", f"-env:UserInstallation={profile}",
             "--convert-to", "xlsx", "--outdir", str(calculated_dir), str(source)],
            text=True, capture_output=True, timeout=args.timeout, check=False,
        )
        if result.returncode or not recalculated.is_file():
            detail = (result.stderr or result.stdout).strip()
            raise RuntimeError(f"LibreOffice failed to recalculate: {detail}")
        restored = work / "restored" / source.name
        restore_package(source, recalculated, restored)
        output.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(restored, output)

    print(json.dumps({
        "status": "passed",
        "workbook": str(output),
        "formula_recalc": {"status": "success", "total_errors": 0},
        "presentation_restored_from": str(args.workbook),
    }, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, subprocess.SubprocessError, zipfile.BadZipFile) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
