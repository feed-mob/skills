#!/usr/bin/env python3
"""Compare an AppsFlyer-generated final XLSX with a Client Reports XLSX."""

import argparse
import json
import sys
from pathlib import Path
from openpyxl import load_workbook


def header_map(sheet):
    for row in sheet.iter_rows(min_row=1, max_row=min(sheet.max_row, 10)):
        values = [str(cell.value or "").strip() for cell in row]
        if "Campaign" in values and "Users" in values:
            return row[0].row, {value.replace("*", ""): index + 1 for index, value in enumerate(values)}
    raise ValueError("could not locate report header row")


def read_report(path):
    sheet = load_workbook(path, data_only=True).active
    header_row, columns = header_map(sheet)
    required = ["Campaign", "Country", "Users"] + [f"D{day} Rev ($)" for day in range(1, 8)]
    missing = [name for name in required if name not in columns]
    if missing:
        raise ValueError(f"{path}: missing columns {missing}")
    data = {}
    for row in range(header_row + 1, sheet.max_row + 1):
        campaign = sheet.cell(row, columns["Campaign"]).value
        if not campaign or campaign == "TOTAL":
            continue
        data[str(campaign)] = {
            "Country": sheet.cell(row, columns["Country"]).value,
            "Users": float(sheet.cell(row, columns["Users"]).value or 0),
            **{f"D{day}": float(sheet.cell(row, columns[f"D{day} Rev ($)"]).value or 0) for day in range(1, 8)},
        }
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--generated", required=True, type=Path)
    parser.add_argument("--client-report", required=True, type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--tolerance", type=float, default=0.01)
    args = parser.parse_args()
    generated = read_report(args.generated)
    client = read_report(args.client_report)
    campaigns = sorted(set(generated) | set(client))
    differences = []
    totals = {"generated": {"Users": 0, **{f"D{d}": 0 for d in range(1, 8)}}, "client_report": {"Users": 0, **{f"D{d}": 0 for d in range(1, 8)}}}
    for campaign in campaigns:
        left, right = generated.get(campaign), client.get(campaign)
        if left:
            for metric in totals["generated"]:
                totals["generated"][metric] += left[metric]
        if right:
            for metric in totals["client_report"]:
                totals["client_report"][metric] += right[metric]
        if not left or not right:
            differences.append({"campaign": campaign, "status": "missing", "generated": bool(left), "client_report": bool(right)})
            continue
        metric_diffs = {metric: round(left[metric] - right[metric], 2) for metric in totals["generated"] if abs(left[metric] - right[metric]) > args.tolerance}
        if left["Country"] != right["Country"] or metric_diffs:
            differences.append({"campaign": campaign, "status": "different", "country": {"generated": left["Country"], "client_report": right["Country"]}, "metrics": metric_diffs})
    for side in totals:
        totals[side] = {key: round(value, 2) for key, value in totals[side].items()}
    total_differences = {metric: round(totals["generated"][metric] - totals["client_report"][metric], 2) for metric in totals["generated"]}
    audit = {"status": "matched" if not differences else "different", "generated": str(args.generated), "client_report": str(args.client_report), "totals": totals, "total_differences": total_differences, "campaign_differences": differences}
    rendered = json.dumps(audit, indent=2)
    print(rendered)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered + "\n")

if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
