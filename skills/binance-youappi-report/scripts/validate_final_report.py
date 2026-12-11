#!/usr/bin/env python3
"""Fail-closed validation for a recalculated Binance<>Youappi final workbook."""

import argparse
import json
import sys
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter, range_boundaries

from generate_final_report import TEMPLATE_HEADER_VARIANTS, find_header_row, find_total_row

MAIN_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
CELL = f"{{{MAIN_NS}}}c"
FORMULA = f"{{{MAIN_NS}}}f"
VALUE = f"{{{MAIN_NS}}}v"


def adjusted_template_row(row, data_start, final_total, template_total):
    if row < data_start:
        return row
    if row < final_total:
        return min(row, template_total - 1)
    return template_total + (row - final_total)


def dimension_signature(dimension):
    return {
        "width": dimension.width,
        "hidden": dimension.hidden,
        "outlineLevel": dimension.outlineLevel,
        "collapsed": dimension.collapsed,
        "bestFit": getattr(dimension, "bestFit", None),
        "style": getattr(dimension, "style_id", None),
    }


def row_dimension_signature(dimension):
    return {
        "height": dimension.height,
        "hidden": dimension.hidden,
        "outlineLevel": dimension.outlineLevel,
        "collapsed": dimension.collapsed,
    }


def formula_cache_audit(path):
    formula_cells = []
    missing_cached_values = []
    with zipfile.ZipFile(path) as workbook:
        for name in workbook.namelist():
            if not name.startswith("xl/worksheets/sheet") or not name.endswith(".xml"):
                continue
            root = ET.fromstring(workbook.read(name))
            for cell in root.iter(CELL):
                if cell.find(FORMULA) is None:
                    continue
                coordinate = cell.get("r")
                formula_cells.append(f"{name}:{coordinate}")
                if cell.find(VALUE) is None:
                    missing_cached_values.append(f"{name}:{coordinate}")
    if not formula_cells:
        raise RuntimeError("final workbook contains no formulas")
    if missing_cached_values:
        raise RuntimeError(f"formula cells are missing cached values after recalculation: {missing_cached_values}")
    return {"total_formulas": len(formula_cells), "missing_cached_values": 0}


def validate(final_path, template_path, expected_rows=None):
    final_workbook = load_workbook(final_path, data_only=False)
    template_workbook = load_workbook(template_path, data_only=False)
    if final_workbook.sheetnames != template_workbook.sheetnames:
        raise RuntimeError("final workbook sheet names/order differ from the Client Reports template")
    if len(final_workbook.worksheets) != 1:
        raise RuntimeError("expected one report worksheet")
    final = final_workbook.active
    template = template_workbook.active
    header_row = find_header_row(final)
    template_header_row = find_header_row(template)
    if header_row is None or template_header_row is None or header_row != template_header_row:
        raise RuntimeError("final/template header row mismatch")
    if [final.cell(header_row, column).value for column in range(1, 14)] not in TEMPLATE_HEADER_VARIANTS:
        raise RuntimeError("final report headers are invalid")
    data_start = header_row + 1
    final_total = find_total_row(final, data_start)
    template_total = find_total_row(template, data_start)
    if final_total is None or template_total is None:
        raise RuntimeError("final/template TOTAL row missing")
    rows = final_total - data_start
    if expected_rows is not None and rows != expected_rows:
        raise RuntimeError(f"final workbook has {rows} data rows; expected {expected_rows}")

    for column in range(1, 14):
        letter = get_column_letter(column)
        if dimension_signature(final.column_dimensions[letter]) != dimension_signature(template.column_dimensions[letter]):
            raise RuntimeError(f"final column {letter} dimension differs from Client Reports template")

    row_delta = final_total - template_total
    expected_merged = []
    for item in template.merged_cells.ranges:
        min_col, min_row, max_col, max_row = range_boundaries(str(item))
        if min_row >= template_total:
            min_row += row_delta
            max_row += row_delta
        expected_merged.append((min_col, min_row, max_col, max_row))
    actual_merged = [range_boundaries(str(item)) for item in final.merged_cells.ranges]
    if sorted(actual_merged) != sorted(expected_merged):
        raise RuntimeError("final merged cells differ from the resized Client Reports template layout")

    for row in range(1, final.max_row + 1):
        template_row = adjusted_template_row(row, data_start, final_total, template_total)
        if template_row > template.max_row:
            raise RuntimeError(f"final workbook has unexpected content at row {row}")
        if row_dimension_signature(final.row_dimensions[row]) != row_dimension_signature(template.row_dimensions[template_row]):
            raise RuntimeError(f"final row {row} dimension differs from corresponding template row {template_row}")
        for column in range(1, 14):
            final_cell = final.cell(row, column)
            template_cell = template.cell(template_row, column)
            if final_cell._style != template_cell._style:
                raise RuntimeError(f"final cell style differs from template at {final_cell.coordinate}")

    if final.cell(final_total, 1).value != "TOTAL":
        raise RuntimeError("final TOTAL row is invalid")
    if any(final.cell(row, 12).value is None for row in range(data_start, final_total)):
        raise RuntimeError("final Spend values are missing")
    if any(not str(final.cell(row, 13).value).startswith("=IFERROR(") for row in range(data_start, final_total + 1)):
        raise RuntimeError("final D7 ROAS formula pattern is invalid")

    cached = load_workbook(final_path, data_only=True).active
    formula_columns = range(4, 14)
    missing_results = [
        cached.cell(row, column).coordinate
        for row in range(data_start, final_total + 1)
        for column in formula_columns
        if str(final.cell(row, column).value).startswith("=") and cached.cell(row, column).value is None
    ]
    if missing_results:
        raise RuntimeError(f"formula results are not cached: {missing_results}")

    return {
        "status": "passed",
        "final": str(final_path),
        "template": str(template_path),
        "sheet": final.title,
        "header_row": header_row,
        "data_rows": rows,
        "total_row": final_total,
        "template_row_delta": row_delta,
        "presentation": "passed",
        "formula_cache": formula_cache_audit(final_path),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--final", required=True, type=Path)
    parser.add_argument("--template", required=True, type=Path)
    parser.add_argument("--expected-rows", type=int)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    audit = validate(args.final, args.template, args.expected_rows)
    text = json.dumps(audit, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text + "\n")
    print(text)


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, ValueError, zipfile.BadZipFile) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
