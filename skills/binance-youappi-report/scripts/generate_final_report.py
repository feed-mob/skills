#!/usr/bin/env python3
"""Generate a final Binance<>Youappi XLSX from iOS and Android cohort CSVs."""

import argparse
import csv
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from copy import copy
from decimal import Decimal
from pathlib import Path

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter, range_boundaries

from country_utils import country_sort_key, extract_country, ordered_countries, validate_country_decisions

MERGER = Path(__file__).with_name("merge_cohort_reports.py")
SOURCE_HEADERS = ["Media Source", "Campaign", "Country", "Users"] + [f"D{day} Rev ($)*" for day in range(1, 8)]
OUTPUT_HEADERS = ["Media Source", "Campaign", "Country", "Users"] + [f"D{day} Rev ($)" for day in range(1, 8)] + ["Spend ($)", "D7 ROAS"]
PARTIAL_OUTPUT_HEADERS = ["Media Source", "Campaign", "Country", "Users"] + [f"D{day} Rev ($)*" for day in range(1, 8)] + ["Spend ($)", "D7 ROAS"]
TEMPLATE_HEADER_VARIANTS = (OUTPUT_HEADERS, PARTIAL_OUTPUT_HEADERS)


def find_header_row(sheet):
    return next(
        (row for row in range(1, min(sheet.max_row, 20) + 1)
         if [sheet.cell(row, column).value for column in range(1, 14)] in TEMPLATE_HEADER_VARIANTS),
        None,
    )


def read_rows(path):
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    if not rows:
        raise ValueError("merged report has no rows")
    if list(rows[0]) != SOURCE_HEADERS:
        raise ValueError(f"unexpected merged headers: {list(rows[0])}")
    return rows


def number(value):
    parsed = float(value)
    return int(parsed) if parsed.is_integer() else parsed


def load_all_spends_audit_value(audit):
    if audit.get("status") != "passed" or audit.get("source_kind") != "feedmob_admin_all_spends":
        raise ValueError("Spend audit must be a passing FeedMob Admin All Spends audit")
    return audit


def load_all_spends_audit(path):
    return load_all_spends_audit_value(json.loads(path.read_text()))


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_reconciliation_audit(path):
    audit = json.loads(path.read_text())
    if audit.get("status") not in ("passed", "mismatch"):
        raise ValueError("Spend reconciliation audit must report passed or mismatch")
    if audit.get("feedmob_source") != "feedmob_admin_all_spends":
        raise ValueError("Spend reconciliation must use FeedMob Admin All Spends")
    return audit


def load_spend_selection(path, reconciliation_path, audit):
    if audit["status"] == "passed":
        if path:
            raise ValueError("Spend source selection is not allowed when reconciliation passed")
        return None
    if not path:
        raise ValueError("refreshed Spend reconciliation mismatched; explicit user source selection is required")
    selection = json.loads(path.read_text())
    if selection.get("status") != "selected" or selection.get("confirmed_by") != "user":
        raise ValueError("Spend source selection must record explicit user confirmation")
    if selection.get("selected_source") not in ("feedmob", "appsflyer"):
        raise ValueError("Spend source selection must be feedmob or appsflyer")
    if selection.get("net_spend_audit_sha256") != sha256(reconciliation_path):
        raise ValueError("Spend source selection does not match the supplied reconciliation audit")
    return selection


def feedmob_spend_by_country(audit):
    spends = {}
    items = audit.get("by_click_url", [])
    if isinstance(items, dict):
        items = [{"click_url_id": identifier, **item} for identifier, item in items.items()]
    for item in items:
        campaign = str(item.get("campaign", ""))
        country = extract_country(campaign)
        spends[country] = spends.get(country, Decimal("0")) + Decimal(str(item["feedmob_net_spend"]))
    if not spends:
        raise ValueError("Net Spend audit has no country-bearing FeedMob rows")
    return spends


def appsflyer_spend_by_country(paths):
    spends = {}
    for path in paths:
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            if "Campaign" not in (reader.fieldnames or []) or "Cost" not in (reader.fieldnames or []):
                raise ValueError(f"{path}: AppsFlyer spend selection requires Campaign and Cost columns")
            for row_number, row in enumerate(reader, start=2):
                campaign = (row.get("Campaign") or "").strip()
                raw_cost = (row.get("Cost") or "").strip().replace(",", "").replace("$", "")
                if not campaign or not raw_cost:
                    raise ValueError(f"{path}:{row_number}: blank Campaign or Cost")
                country = extract_country(campaign)
                spends[country] = spends.get(country, Decimal("0")) + Decimal(raw_cost)
    if not spends:
        raise ValueError("AppsFlyer exports have no country-bearing Cost rows")
    return spends


def find_total_row(sheet, data_start):
    return next(
        (row for row in range(data_start, sheet.max_row + 1) if sheet.cell(row, 1).value == "TOTAL"),
        None,
    )


def resize_template_rows(sheet, data_start, desired_count):
    original_total = find_total_row(sheet, data_start)
    if original_total is None:
        raise ValueError("Client Reports template does not contain a TOTAL row")
    current_count = original_total - data_start
    delta = desired_count - current_count
    original_ranges = [str(item) for item in sheet.merged_cells.ranges]
    for item in original_ranges:
        sheet.unmerge_cells(item)
    if delta > 0:
        sheet.insert_rows(original_total, amount=delta)
        source_row = original_total - 1
        for row in range(original_total, original_total + delta):
            sheet.row_dimensions[row].height = sheet.row_dimensions[source_row].height
            for column in range(1, 14):
                source = sheet.cell(source_row, column)
                target = sheet.cell(row, column)
                target._style = copy(source._style)
                if source.has_style:
                    target.number_format = source.number_format
    elif delta < 0:
        sheet.delete_rows(data_start + desired_count, amount=-delta)
    for item in original_ranges:
        min_col, min_row, max_col, max_row = range_boundaries(item)
        if min_row >= original_total:
            min_row += delta
            max_row += delta
        sheet.merge_cells(start_row=min_row, start_column=min_col, end_row=max_row, end_column=max_col)
    return original_total + delta


def build_workbook(rows, template, spends, output):
    workbook = load_workbook(template)
    sheet = workbook.active
    header_row = find_header_row(sheet)
    if header_row is None:
        raise ValueError("Client Reports template does not contain the expected 13-column header")
    data_start = header_row + 1
    appsflyer_countries = {row["Country"] for row in rows}
    spend_countries = set(spends)
    if appsflyer_countries != spend_countries:
        raise ValueError(
            "country coverage mismatch between AppsFlyer and FeedMob All Spends: "
            f"AppsFlyer={ordered_countries(appsflyer_countries)}, "
            f"All Spends={ordered_countries(spend_countries)}"
        )
    country_counts = {country: sum(row["Country"] == country for row in rows) for country in appsflyer_countries}
    repeated = {country: count for country, count in country_counts.items() if count != 1}
    if repeated:
        raise ValueError(f"expected exactly one final AppsFlyer row per country before allocating country spend: {repeated}")
    total_row = resize_template_rows(sheet, data_start, len(rows))

    for index, row in enumerate(rows, start=data_start):
        country = row["Country"]
        values = [
            row["Media Source"], row["Campaign"], country, number(row["Users"]),
            *[number(row[f"D{day} Rev ($)*"]) for day in range(1, 8)],
            float(spends[country]), f"=IFERROR(K{index}/L{index},0)",
        ]
        for column, value in enumerate(values, start=1):
            sheet.cell(index, column).value = value

    sheet.cell(total_row, 1).value = "TOTAL"
    for column in range(2, 4):
        sheet.cell(total_row, column).value = None
    for column in range(4, 13):
        letter = sheet.cell(total_row, column).column_letter
        sheet.cell(total_row, column).value = f"=SUM({letter}{data_start}:{letter}{total_row - 1})"
    sheet.cell(total_row, 13).value = f"=IFERROR(K{total_row}/L{total_row},0)"

    # Preserve template content below the total row, including the merged
    # partial-data disclosure used by weekly partial reports.
    output.parent.mkdir(parents=True, exist_ok=True)
    workbook.save(output)


def validate_workbook(output, template, rows):
    workbook = load_workbook(output, data_only=False)
    sheet = workbook.active
    template_sheet = load_workbook(template, data_only=False).active
    header_row = find_header_row(sheet)
    if header_row is None:
        raise RuntimeError("XLSX header validation failed")
    data_start = header_row + 1
    total_row = data_start + len(rows)
    countries = [sheet.cell(row=index, column=3).value for index in range(data_start, total_row)]
    expected_countries = sorted((row["Country"] for row in rows), key=country_sort_key)
    if countries != expected_countries:
        raise RuntimeError(f"XLSX country order mismatch: {countries}; expected {expected_countries}")
    users = sum(sheet.cell(row=index, column=4).value for index in range(data_start, total_row))
    revenues = {
        f"D{day}": round(sum(float(sheet.cell(row=index, column=4 + day).value) for index in range(data_start, total_row)), 10)
        for day in range(1, 8)
    }
    if sheet.title != template_sheet.title:
        raise RuntimeError("XLSX sheet name differs from Client Reports template")
    template_total_row = find_total_row(template_sheet, data_start)
    if template_total_row is None:
        raise RuntimeError("Client Reports template TOTAL row is missing")
    row_delta = total_row - template_total_row
    expected_merged = []
    for item in template_sheet.merged_cells.ranges:
        min_col, min_row, max_col, max_row = range_boundaries(str(item))
        if min_row >= template_total_row:
            min_row += row_delta
            max_row += row_delta
        expected_merged.append((min_col, min_row, max_col, max_row))
    actual_merged = [range_boundaries(str(item)) for item in sheet.merged_cells.ranges]
    if sorted(actual_merged) != sorted(expected_merged):
        raise RuntimeError("XLSX merged cells do not preserve the template layout after row resizing")
    for column in range(1, 14):
        letter = get_column_letter(column)
        if sheet.column_dimensions[letter].width != template_sheet.column_dimensions[letter].width:
            raise RuntimeError(f"XLSX column {letter} width differs from Client Reports template")
    for row in range(1, total_row + 1):
        if row < data_start:
            template_row = row
        elif row < total_row:
            template_row = min(row, template_total_row - 1)
        else:
            template_row = template_total_row
        if sheet.row_dimensions[row].height != template_sheet.row_dimensions[template_row].height:
            raise RuntimeError(f"XLSX row {row} height differs from the corresponding Client Reports template row")
        for column in range(1, 14):
            if sheet.cell(row, column)._style != template_sheet.cell(template_row, column)._style:
                raise RuntimeError(f"XLSX style differs from Client Reports template at {sheet.cell(row, column).coordinate}")
    if sheet.cell(total_row, 1).value != "TOTAL":
        raise RuntimeError("XLSX total row is missing")
    if any(sheet.cell(row, 12).value is None for row in range(data_start, total_row)):
        raise RuntimeError("XLSX Spend values are missing")
    if any(not str(sheet.cell(row, 13).value).startswith("=IFERROR(") for row in range(data_start, total_row + 1)):
        raise RuntimeError("XLSX D7 ROAS formulas are missing")
    return {"users_total": users, "revenue_totals": revenues, "rows": len(rows), "sheet": sheet.title, "header_row": header_row}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ios", required=True, type=Path)
    parser.add_argument("--android", required=True, type=Path)
    parser.add_argument("--template", required=True, type=Path, help="Validated and country-repaired Client Reports workbook")
    parser.add_argument("--all-spends-audit", required=True, type=Path, help="validate_all_spends.py audit JSON")
    parser.add_argument("--reconciliation-audit", required=True, type=Path, help="reconcile_spend.py audit JSON")
    parser.add_argument("--spend-selection", type=Path, help="User-confirmed source selection required after mismatch")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()

    decisions_value = os.environ.get("BINANCE_COUNTRY_DECISIONS")
    if not decisions_value:
        raise ValueError("BINANCE_COUNTRY_DECISIONS is required for report generation")
    decisions_path = Path(decisions_value)
    validate_country_decisions(json.loads(decisions_path.read_text(encoding="utf-8")))
    decisions_sha256 = sha256(decisions_path)

    all_spends_audit = load_all_spends_audit(args.all_spends_audit)
    reconciliation_audit = load_reconciliation_audit(args.reconciliation_audit)
    selection = load_spend_selection(args.spend_selection, args.reconciliation_audit, reconciliation_audit)
    spend_source = selection["selected_source"] if selection else "feedmob"
    spends = (
        feedmob_spend_by_country(all_spends_audit)
        if spend_source == "feedmob"
        else appsflyer_spend_by_country((args.ios, args.android))
    )

    with tempfile.TemporaryDirectory() as directory:
        merged = Path(directory) / "merged.csv"
        result = subprocess.run(
            [sys.executable, str(MERGER), "--ios", str(args.ios), "--android", str(args.android), "--output", str(merged)],
            text=True, capture_output=True,
        )
        if result.returncode:
            raise RuntimeError((result.stderr or result.stdout).strip())
        merge_audit = json.loads(result.stdout)
        if merge_audit.get("status") != "passed":
            raise RuntimeError(f"merge conservation did not pass: {merge_audit}")
        rows = read_rows(merged)
        build_workbook(rows, args.template, spends, args.output)
        workbook_audit = validate_workbook(args.output, args.template, rows)

    if str(workbook_audit["users_total"]) != str(merge_audit["users_total"]):
        raise RuntimeError("XLSX Users total differs from merge audit")
    output_revenue = {key: str(value).rstrip("0").rstrip(".") for key, value in workbook_audit["revenue_totals"].items()}
    if output_revenue != merge_audit["revenue_totals"]:
        raise RuntimeError(f"XLSX Revenue totals differ: {output_revenue} vs {merge_audit['revenue_totals']}")
    if sha256(decisions_path) != decisions_sha256:
        raise RuntimeError("country decision record changed during generation")
    print(json.dumps({
        "status": "passed",
        "message": "QA passed: source iOS+Android Users and D1-D7 Revenue totals are conserved in the final workbook.",
        "output": str(args.output),
        "spend_source": spend_source,
        "feedmob_source": "feedmob_admin_all_spends",
        "spend_total": str(sum(spends.values(), Decimal("0"))),
        "spend_audit_status": all_spends_audit["status"],
        "reconciliation_status": reconciliation_audit["status"],
        "spend_selection": selection,
        "country_decisions_sha256": decisions_sha256,
        **workbook_audit,
    }, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
