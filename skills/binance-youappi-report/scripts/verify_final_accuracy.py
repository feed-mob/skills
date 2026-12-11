#!/usr/bin/env python3
"""Independently verify a final ROAS workbook against its raw sources.

This checker never imports the report generator. It re-reads the raw AppsFlyer
cohort CSVs, the raw FeedMob Admin All Spends CSV, and the finished workbook,
then recomputes Users, D1-D7 revenue, Spend, and D7 ROAS per country and
compares them cell by cell. It exists to catch an aggregation bug that the
generator's own conservation check would reproduce.
"""

import argparse
import csv
import hashlib
import json
import sys
from decimal import Decimal
from pathlib import Path

from openpyxl import load_workbook

from country_utils import extract_country

EXPECTED_HEADER = [
    "Media Source", "Campaign", "Country", "Users",
    "D1 Rev ($)", "D2 Rev ($)", "D3 Rev ($)", "D4 Rev ($)", "D5 Rev ($)",
    "D6 Rev ($)", "D7 Rev ($)", "Spend ($)", "D7 ROAS",
]
TOLERANCE = Decimal("0.01")
ROAS_TOLERANCE = Decimal("0.000001")


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def decimal(value):
    return Decimal(str(value).strip().replace(",", "").replace("$", ""))


def read_appsflyer(path):
    """Aggregate one AppsFlyer platform export by country."""
    totals = {}
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        fields = reader.fieldnames or []
        for day in range(1, 8):
            if not any(field.lower().startswith(f"revenue - sum - day {day}") for field in fields):
                raise ValueError(f"{path}: missing the day {day} revenue column")
        for row in reader:
            country = extract_country(row["Campaign"])
            entry = totals.setdefault(country, {"users": 0, "revenue": [Decimal("0")] * 7})
            entry["users"] += int(decimal(row["Users"]))
            for day in range(1, 8):
                column = next(
                    field for field in row
                    if field.lower().startswith(f"revenue - sum - day {day}")
                )
                entry["revenue"][day - 1] += decimal(row[column])
    return totals


def read_all_spends(path):
    """Aggregate Net Spend per country from the raw Admin All Spends CSV."""
    totals = {}
    with path.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            country = extract_country(row["Campaign"])
            totals[country] = totals.get(country, Decimal("0")) + decimal(row["Net Spend"])
    return totals


def read_workbook(path):
    """Return the header, data rows, and total row of a final workbook."""
    sheet = load_workbook(path, data_only=True).active
    header = [cell.value for cell in sheet[3]]
    rows = []
    total_row = None
    for index, values in enumerate(sheet.iter_rows(min_row=4, values_only=True), start=4):
        if values[0] == "TOTAL":
            total_row = (index, values)
            break
        if values[0] is None:
            continue
        rows.append((index, values))
    if total_row is None:
        raise ValueError(f"{path}: no TOTAL row")
    return header, rows, total_row


class Checks:
    def __init__(self):
        self.items = []

    def add(self, name, ok, detail=""):
        self.items.append({"check": name, "status": "passed" if ok else "failed", "detail": str(detail)})
        return ok

    @property
    def failures(self):
        return [item for item in self.items if item["status"] == "failed"]


def verify_period(checks, appsflyer, all_spends, final):
    merged = {}
    for path in appsflyer:
        for country, entry in read_appsflyer(path).items():
            combined = merged.setdefault(country, {"users": 0, "revenue": [Decimal("0")] * 7})
            combined["users"] += entry["users"]
            for day in range(7):
                combined["revenue"][day] += entry["revenue"][day]
    spend = read_all_spends(all_spends)
    header, rows, (total_index, total_row) = read_workbook(final)

    checks.add("appsflyer country set equals all spends country set",
               set(merged) == set(spend),
               f"only in one source: {sorted(set(merged) ^ set(spend))}")
    checks.add("workbook country set equals appsflyer country set",
               {values[2] for _, values in rows} == set(merged),
               f"only in one source: {sorted({values[2] for _, values in rows} ^ set(merged))}")
    checks.add("one workbook row per country",
               len(rows) == len({values[2] for _, values in rows}),
               f"rows={len(rows)}")

    normalized = [str(value).replace("*", "") if value is not None else "" for value in header]
    checks.add("13-column header intact", normalized == EXPECTED_HEADER, str(header))

    for index, values in rows:
        country = values[2]
        source = merged.get(country)
        if source is None:
            checks.add(f"row {index} {country} has appsflyer source data", False)
            continue
        checks.add(f"row {index} {country} media source",
                   values[0] == "youappi_int", f"workbook={values[0]!r}")
        checks.add(f"row {index} {country} users",
                   values[3] == source["users"], f"workbook={values[3]} appsflyer={source['users']}")
        for day in range(1, 8):
            cell = decimal(values[3 + day])
            expected = source["revenue"][day - 1]
            checks.add(f"row {index} {country} D{day} revenue",
                       abs(cell - expected) <= TOLERANCE, f"workbook={cell} appsflyer={expected}")
        cell = decimal(values[11])
        expected = spend[country]
        checks.add(f"row {index} {country} spend",
                   abs(cell - expected) <= TOLERANCE, f"workbook={cell} all_spends={expected}")
        roas = decimal(values[12])
        expected_roas = (decimal(values[10]) / cell) if cell else Decimal("0")
        checks.add(f"row {index} {country} D7 ROAS",
                   abs(roas - expected_roas) <= ROAS_TOLERANCE,
                   f"workbook={roas} recomputed={expected_roas}")

    for column, name in ((3, "users"), (11, "spend")):
        expected = sum(decimal(values[column]) for _, values in rows)
        actual = decimal(total_row[column])
        checks.add(f"total row {name}",
                   abs(actual - expected) <= TOLERANCE, f"workbook={actual} rows_sum={expected}")
    for day in range(1, 8):
        expected = sum(decimal(values[3 + day]) for _, values in rows)
        actual = decimal(total_row[3 + day])
        checks.add(f"total row D{day} revenue",
                   abs(actual - expected) <= TOLERANCE, f"workbook={actual} rows_sum={expected}")
    expected_spend = sum(spend.values())
    checks.add("total row spend equals all spends net spend total",
               abs(decimal(total_row[11]) - expected_spend) <= TOLERANCE,
               f"workbook={total_row[11]} all_spends={expected_spend}")
    expected_roas = decimal(total_row[10]) / decimal(total_row[11])
    checks.add("total row D7 ROAS",
               abs(decimal(total_row[12]) - expected_roas) <= ROAS_TOLERANCE,
               f"workbook={total_row[12]} recomputed={expected_roas}")


def parse_period(value):
    parts = value.split("|")
    if len(parts) != 6:
        raise argparse.ArgumentTypeError(
            "period must be START|END|FINAL|IOS|ANDROID|ALL_SPENDS"
        )
    return parts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--period", action="append", required=True, type=parse_period)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()

    periods = []
    failures = []
    for start, end, final, ios, android, all_spends in args.period:
        checks = Checks()
        try:
            verify_period(checks, [Path(ios), Path(android)], Path(all_spends), Path(final))
        except (OSError, ValueError, KeyError) as exc:
            checks.add(f"period {start} to {end} could be verified", False, exc)
        failures.extend(checks.failures)
        periods.append({
            "period": {"start": start, "end": end},
            "final": final,
            "final_sha256": sha256(Path(final)) if Path(final).is_file() else None,
            "sources": {"ios": ios, "android": android, "all_spends": all_spends},
            "checks_total": len(checks.items),
            "checks_failed": len(checks.failures),
            "status": "passed" if not checks.failures else "failed",
            "checks": checks.items,
        })

    audit = {
        "status": "passed" if not failures else "failed",
        "version": 1,
        "method": "independent recompute from raw AppsFlyer and All Spends CSVs",
        "periods": periods,
        "checks_total": sum(item["checks_total"] for item in periods),
        "checks_failed": len(failures),
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(audit, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({
        "status": audit["status"],
        "output": str(args.output),
        "checks_total": audit["checks_total"],
        "checks_failed": audit["checks_failed"],
    }, indent=2))
    if failures:
        for item in failures[:20]:
            print(f"FAILED: {item['check']} :: {item['detail']}", file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
